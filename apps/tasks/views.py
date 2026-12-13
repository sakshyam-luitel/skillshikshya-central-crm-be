"""The Bucket list API: tasks (shared by every workspace), their checklist,
comments, files and history, buckets, labels, and each person's settings.
See apps.tasks.rights for who sees and changes what."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Prefetch, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.account.models import User
from apps.global_config.pagination import CustomPagination
from apps.global_config.permissions import OPEN, ReadRights
from apps.tasks import history, notify, rights, services
from apps.tasks.models import (
    Task, TaskAssignee, TaskAttachment, TaskBucket, TaskChecklistItem, TaskComment, TaskEvent, TaskLabel,
    TaskPrefs,
)
from apps.tasks.serializers import (
    AttachmentSerializer, BucketSerializer, ChecklistItemSerializer, CommentSerializer, EventSerializer,
    LabelSerializer, PrefsSerializer, TaskSerializer,
)

Kind = TaskEvent.Kind
WRITE_METHODS = ['get', 'post', 'patch', 'delete', 'head', 'options']
MAX_FILE = 15 * 1024 * 1024
ALLOWED_FILES = {
    'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'application/pdf', 'text/csv', 'text/plain',
    'application/msword', 'application/vnd.ms-excel', 'application/vnd.ms-powerpoint',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'application/zip',
}
PRIORITY_RANK = Case(
    When(priority='urgent', then=Value(0)), When(priority='high', then=Value(1)),
    When(priority='normal', then=Value(2)), default=Value(3), output_field=IntegerField(),
)
OPEN_RANK = Case(When(status__in=Task.OPEN, then=Value(0)), default=Value(1), output_field=IntegerField())
OPEN_Q = Q(status__in=Task.OPEN)


def _count(model, **extra):
    rows = model.objects.filter(task=OuterRef('pk'), **extra).order_by().values('task').annotate(n=Count('id'))
    return Coalesce(Subquery(rows.values('n')[:1]), 0)


def with_details(queryset):
    """What a task row shows, in a few queries."""
    return queryset.select_related(
        'bucket', 'created_by', 'completed_by', 'lead__workspace',
    ).prefetch_related(
        'labels', 'watchers',
        Prefetch('assignments', queryset=TaskAssignee.objects.select_related('user')),
    ).annotate(
        n_checklist=_count(TaskChecklistItem),
        n_checklist_done=_count(TaskChecklistItem, is_done=True),
        n_comments=_count(TaskComment),
        n_attachments=_count(TaskAttachment),
    )


# --------------------------------------------------------------- the views

def mine_q(user):
    """Given to me, or made by me and given to nobody (a personal task)."""
    assigned = TaskAssignee.objects.filter(task=OuterRef('pk'), user=user)
    anyone = TaskAssignee.objects.filter(task=OuterRef('pk'))
    return Q(Exists(assigned)) | (Q(created_by=user) & ~Q(Exists(anyone)))


def created_q(user):
    others = TaskAssignee.objects.filter(task=OuterRef('pk')).exclude(user=user)
    return Q(created_by=user) & Q(Exists(others))


def watching_q(user):
    return Q(Exists(Task.watchers.through.objects.filter(task_id=OuterRef('pk'), user_id=user.pk)))


VIEWS = {'mine': mine_q, 'created': created_q, 'watching': watching_q}


def due_bounds():
    """(today, the time now) in Nepal."""
    now = services.nepal_now()
    return now.date(), now.time()


def overdue_q(today, now_time):
    return OPEN_Q & (Q(due_date__lt=today) | Q(due_date=today, due_time__isnull=False, due_time__lte=now_time))


def due_q(bucket, today, now_time):
    late = overdue_q(today, now_time)
    if bucket == 'overdue':
        return late
    if bucket == 'today':
        return Q(due_date=today) & ~late
    if bucket == 'tomorrow':
        return Q(due_date=today + timedelta(days=1))
    if bucket == 'week':
        return Q(due_date__gt=today, due_date__lte=today + timedelta(days=7))
    if bucket == 'later':
        return Q(due_date__gt=today + timedelta(days=7))
    if bucket == 'none':
        return Q(due_date__isnull=True)
    raise ValidationError({'due': ['Pick overdue, today, tomorrow, week, later or none.']})


def _int(value, name):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValidationError({name: ['Pick a valid id.']})


def _bool(value):
    return str(value).lower() in ('true', '1', 'yes')


def filter_tasks(request, queryset, skip=()):
    """The list's filters (see the contract), except those in `skip`."""
    p = request.query_params
    user = request.user
    view = p.get('view') or 'mine'
    if view in VIEWS:
        queryset = queryset.filter(VIEWS[view](user))
    elif view != 'all':
        raise ValidationError({'view': ['Pick mine, created, watching or all.']})
    if 'status' not in skip:
        if p.get('status'):
            queryset = queryset.filter(status=p['status'])
        if p.get('status__in'):
            queryset = queryset.filter(status__in=[s for s in p['status__in'].split(',') if s])
        if p.get('open') not in (None, ''):
            queryset = queryset.filter(OPEN_Q) if _bool(p['open']) else queryset.exclude(OPEN_Q)
    if 'priority' not in skip and p.get('priority__in'):
        queryset = queryset.filter(priority__in=[s for s in p['priority__in'].split(',') if s])
    if p.get('bucket'):
        queryset = queryset.filter(bucket_id=_int(p['bucket'], 'bucket'))
    if p.get('label'):
        queryset = queryset.filter(labels=_int(p['label'], 'label'))
    if p.get('assignee'):
        queryset = queryset.filter(
            Exists(TaskAssignee.objects.filter(task=OuterRef('pk'), user_id=_int(p['assignee'], 'assignee'))),
        )
    if p.get('created_by'):
        queryset = queryset.filter(created_by_id=_int(p['created_by'], 'created_by'))
    if p.get('lead'):
        queryset = queryset.filter(lead_id=_int(p['lead'], 'lead'))
    today, now_time = due_bounds()
    if 'due' not in skip and p.get('due'):
        queryset = queryset.filter(due_q(p['due'], today, now_time))
    if p.get('due_from'):
        queryset = queryset.filter(due_date__gte=_date(p['due_from'], 'due_from'))
    if p.get('due_to'):
        queryset = queryset.filter(due_date__lte=_date(p['due_to'], 'due_to'))
    search = (p.get('search') or '').strip()
    if search:
        in_checklist = TaskChecklistItem.objects.filter(task=OuterRef('pk'), text__icontains=search)
        queryset = queryset.filter(
            Q(title__icontains=search) | Q(description__icontains=search) | Q(Exists(in_checklist)),
        )
    return queryset.distinct() if p.get('label') else queryset


def _date(value, name):
    from datetime import date

    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: ['Use YYYY-MM-DD.']})


ORDERINGS = {
    '-created_at': ['-created_at', '-id'],
    '-updated_at': ['-updated_at', '-id'],
    'due_date': [F('due_date').asc(nulls_last=True), F('due_time').asc(nulls_last=True), '-id'],
    'priority': ['priority_rank', F('due_date').asc(nulls_last=True), '-id'],
}


def order_tasks(queryset, ordering):
    queryset = queryset.annotate(priority_rank=PRIORITY_RANK, open_rank=OPEN_RANK)
    if ordering in ORDERINGS:
        return queryset.order_by(*ORDERINGS[ordering])
    return queryset.order_by(
        'open_rank', F('due_date').asc(nulls_last=True), F('due_time').asc(nulls_last=True),
        'priority_rank', '-created_at', '-id',
    )


def task_or_404(request, pk):
    """A task the user can see, else 404."""
    return get_object_or_404(rights.visible_tasks(request.user), pk=pk)


class TaskViewSet(ReadRights, viewsets.ModelViewSet):
    read_perm = OPEN
    serializer_class = TaskSerializer
    pagination_class = CustomPagination
    permission_classes = [IsAuthenticated]
    http_method_names = WRITE_METHODS
    queryset = Task.objects.all()

    def get_queryset(self):
        return with_details(rights.visible_tasks(self.request.user))

    def list(self, request, *args, **kwargs):
        tasks = order_tasks(filter_tasks(request, self.get_queryset()), request.query_params.get('ordering'))
        page = self.paginate_queryset(tasks)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    def retrieve(self, request, *args, **kwargs):
        task = self.get_object()
        # Opening a task given to you marks it seen.
        TaskAssignee.objects.filter(task=task, user=request.user, seen_at__isnull=True).update(seen_at=timezone.now())
        return Response(self.get_serializer(self._fresh(task)).data)

    def _fresh(self, task):
        return with_details(Task.objects.filter(pk=task.pk)).get()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        checklist = data.pop('checklist', [])
        task = services.create_task(data, request.user, checklist=checklist)
        return Response(self.get_serializer(self._fresh(task)).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        task = self.get_object()
        serializer = self.get_serializer(task, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data.pop('checklist', None)
        changed, watchers_before, watchers_after = self._changes(task, data)
        refused = rights.check_fields(task, request.user, changed, watchers_before, watchers_after)
        if refused:
            raise PermissionDenied(refused)
        nxt = services.update_task(task, data, request.user) if changed else None
        context = {**self.get_serializer_context(), 'next_task': nxt}
        return Response(TaskSerializer(self._fresh(task), context=context).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    @staticmethod
    def _changes(task, data):
        changed = set()
        watchers_before = watchers_after = None
        for field, value in data.items():
            if field in ('labels', 'assignees', 'watchers'):
                ids = {getattr(x, 'pk', x) for x in value}
                if field == 'assignees':
                    current = set(task.assignments.values_list('user_id', flat=True))
                else:
                    current = set(getattr(task, field).values_list('pk', flat=True))
                if ids != current:
                    changed.add(field)
                if field == 'watchers':
                    watchers_before, watchers_after = current, ids
            elif getattr(task, field) != value:
                changed.add(field)
        return changed, watchers_before, watchers_after

    def destroy(self, request, *args, **kwargs):
        task = self.get_object()
        if not rights.can_edit(task, request.user):
            raise PermissionDenied('Only the person who made the task can delete it.')
        task.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def seen(self, request, pk=None):
        task = self.get_object()
        TaskAssignee.objects.filter(task=task, user=request.user, seen_at__isnull=True).update(seen_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def duplicate(self, request, pk=None):
        copy = services.duplicate(self.get_object(), request.user)
        return Response(self.get_serializer(self._fresh(copy)).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        task = self.get_object()
        events = task.events.select_related('actor').order_by('-created_at', '-id')[:500]
        return Response(EventSerializer(events, many=True).data)

    @action(detail=False, methods=['get'])
    def counts(self, request):
        base = rights.visible_tasks(request.user)
        today, now_time = due_bounds()
        total = filter_tasks(request, base).count()
        by_status = dict.fromkeys(Task.Status.values, 0)
        for row in filter_tasks(request, base, skip={'status'}).order_by().values('status').annotate(n=Count('id', distinct=True)):
            by_status[row['status']] = row['n']
        by_priority = dict.fromkeys(Task.Priority.values, 0)
        for row in filter_tasks(request, base, skip={'priority'}).order_by().values('priority').annotate(n=Count('id', distinct=True)):
            by_priority[row['priority']] = row['n']
        undated = filter_tasks(request, base, skip={'due'})
        by_due = undated.aggregate(**{
            bucket: Count('id', filter=due_q(bucket, today, now_time), distinct=True)
            for bucket in ('overdue', 'today', 'tomorrow', 'week', 'later', 'none')
        })
        return Response({'total': total, 'by_status': by_status, 'by_priority': by_priority, 'by_due': by_due})

    @action(detail=False, methods=['get'])
    def badge(self, request):
        user = request.user
        today, now_time = due_bounds()
        mine = Task.objects.filter(mine_q(user)).filter(OPEN_Q)
        unseen = TaskAssignee.objects.filter(task=OuterRef('pk'), user=user, seen_at__isnull=True)
        return Response(mine.aggregate(
            open=Count('id'),
            overdue=Count('id', filter=overdue_q(today, now_time)),
            today=Count('id', filter=due_q('today', today, now_time)),
            new=Count('id', filter=Q(Exists(unseen))),
        ))

    @action(detail=False, methods=['get'])
    def people(self, request):
        rows = User.objects.filter(is_active=True).order_by('name', 'id').values('id', 'name')
        return Response(list(rows))

    @action(detail=False, methods=['get', 'patch'])
    def prefs(self, request):
        prefs, _ = TaskPrefs.objects.get_or_create(user=request.user)
        if request.method == 'PATCH':
            serializer = PrefsSerializer(prefs, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
        return Response(PrefsSerializer(prefs).data)


# ------------------------------------------------------------ inside a task

class _InTask(ReadRights):
    read_perm = OPEN
    permission_classes = [IsAuthenticated]
    pagination_class = None
    http_method_names = WRITE_METHODS

    def task(self):
        if not hasattr(self, '_task'):
            self._task = task_or_404(self.request, self.kwargs['task_pk'])
        return self._task

    def need_update(self):
        if not rights.can_update(self.task(), self.request.user):
            raise PermissionDenied('Only the people on the task can change its checklist.')


class ChecklistViewSet(_InTask, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.UpdateModelMixin,
                       mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = ChecklistItemSerializer

    def get_queryset(self):
        return self.task().checklist.select_related('done_by')

    @transaction.atomic
    def perform_create(self, serializer):
        self.need_update()
        task = self.task()
        last = task.checklist.order_by('-position').values_list('position', flat=True).first()
        item = serializer.save(task=task, position=(last + 1) if last is not None else 0)
        history.record(task, Kind.CHECKLIST_ADDED, self.request.user, field='Checklist', after=item.text)
        services.sync_progress(task, self.request.user)
        services.touch(task)

    @transaction.atomic
    def perform_update(self, serializer):
        self.need_update()
        task, user = self.task(), self.request.user
        old_text, old_done = serializer.instance.text, serializer.instance.is_done
        item = serializer.save()
        if item.is_done != old_done:
            item.done_by, item.done_at = (user, timezone.now()) if item.is_done else (None, None)
            item.save(update_fields=['done_by', 'done_at'])
            history.record(
                task, Kind.CHECKLIST_DONE if item.is_done else Kind.CHECKLIST_UNDONE, user,
                field='Checklist', after=item.text,
            )
        if item.text != old_text:
            history.record(task, Kind.CHECKLIST_EDITED, user, field='Checklist', before=old_text, after=item.text)
        services.sync_progress(task, user)
        services.touch(task)

    def update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def perform_destroy(self, item):
        self.need_update()
        task = self.task()
        history.record(task, Kind.CHECKLIST_REMOVED, self.request.user, field='Checklist', before=item.text)
        item.delete()
        services.sync_progress(task, self.request.user)
        services.touch(task)

    @action(detail=False, methods=['post'])
    def reorder(self, request, task_pk=None):
        self.need_update()
        ids = request.data.get('ids')
        items = {i.pk: i for i in self.task().checklist.all()}
        if not isinstance(ids, list) or {_int(i, 'ids') for i in ids} != set(items):
            raise ValidationError({'ids': ["Send every item of the checklist, in its new order."]})
        with transaction.atomic():
            for position, pk in enumerate(ids):
                TaskChecklistItem.objects.filter(pk=int(pk)).update(position=position)
        services.touch(self.task())
        return Response(ChecklistItemSerializer(self.get_queryset(), many=True).data)


class CommentViewSet(_InTask, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.UpdateModelMixin,
                     mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = CommentSerializer

    def get_queryset(self):
        return self.task().comments.select_related('author').prefetch_related('mentions')

    @transaction.atomic
    def perform_create(self, serializer):
        task, user = self.task(), self.request.user
        comment = serializer.save(task=task, author=user)
        mentioned = {u.pk for u in comment.mentions.all()} - {user.pk}
        # Someone mentioned who is not on the task watches it, so they can open it.
        newcomers = mentioned - notify.everyone_on(task)
        if newcomers:
            task.watchers.add(*newcomers)
            history.record_people(task, Kind.WATCHER_ADDED, Kind.WATCHER_REMOVED, 'Watcher', newcomers, [], user)
        history.record(task, Kind.COMMENT, user, field='Comment', after=history.excerpt(comment.body, 200))
        notify.mentioned(task, mentioned, comment, user)
        notify.commented(task, comment, user, skip_ids=mentioned)
        services.touch(task)

    def update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def perform_update(self, serializer):
        comment = serializer.instance
        if comment.author_id != self.request.user.pk:
            raise PermissionDenied('Only who wrote the comment can change it.')
        before = comment.body
        comment = serializer.save(edited_at=timezone.now())
        history.record(
            self.task(), Kind.COMMENT_EDITED, self.request.user, field='Comment',
            before=history.excerpt(before, 200), after=history.excerpt(comment.body, 200),
        )
        services.touch(self.task())

    @transaction.atomic
    def perform_destroy(self, comment):
        user = self.request.user
        if comment.author_id != user.pk and not rights.can_edit(self.task(), user):
            raise PermissionDenied('Only who wrote the comment can delete it.')
        history.record(self.task(), Kind.COMMENT_DELETED, user, field='Comment', before=history.excerpt(comment.body, 200))
        comment.delete()
        services.touch(self.task())


class AttachmentViewSet(_InTask, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin,
                        viewsets.GenericViewSet):
    serializer_class = AttachmentSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        return self.task().attachments.select_related('uploaded_by')

    def create(self, request, *args, **kwargs):
        from apps.global_config.utilities.r2_storage import upload_file_to_r2

        task = self.task()
        file = request.FILES.get('file')
        if not file:
            raise ValidationError({'file': ['Pick a file.']})
        if file.size > MAX_FILE:
            raise ValidationError({'file': ['The file is larger than 15 MB.']})
        if file.content_type not in ALLOWED_FILES:
            raise ValidationError({'file': ['This kind of file cannot be added.']})
        now = timezone.now()
        stored = upload_file_to_r2(file, folder=f'tasks/{now:%Y}/{now:%m}')
        with transaction.atomic():
            attachment = TaskAttachment.objects.create(
                task=task, file=stored['url'], name=file.name[:255], size=file.size,
                content_type=file.content_type or '', uploaded_by=request.user,
            )
            history.record(task, Kind.ATTACHMENT_ADDED, request.user, field='File', after=attachment.name)
            services.touch(task)
        return Response(self.get_serializer(attachment).data, status=status.HTTP_201_CREATED)

    @transaction.atomic
    def perform_destroy(self, attachment):
        user = self.request.user
        if attachment.uploaded_by_id != user.pk and not rights.can_edit(self.task(), user):
            raise PermissionDenied('Only who added the file can remove it.')
        history.record(self.task(), Kind.ATTACHMENT_REMOVED, user, field='File', before=attachment.name)
        attachment.delete()
        services.touch(self.task())


# ------------------------------------------------------ buckets and labels

class _Named(ReadRights, viewsets.ModelViewSet):
    read_perm = OPEN
    permission_classes = [IsAuthenticated]
    pagination_class = None
    http_method_names = WRITE_METHODS

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def _check(self, obj):
        user = self.request.user
        if obj.created_by_id != user.pk and not rights.is_manager(user):
            raise PermissionDenied('Only who made it can change it.')

    def perform_update(self, serializer):
        self._check(serializer.instance)
        serializer.save()

    def perform_destroy(self, obj):
        self._check(obj)
        obj.delete()

    def update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return super().update(request, *args, **kwargs)


class BucketViewSet(_Named):
    serializer_class = BucketSerializer
    queryset = TaskBucket.objects.all()

    def get_queryset(self):
        buckets = TaskBucket.objects.all()
        if self.action == 'list' and not _bool(self.request.query_params.get('archived', '')):
            buckets = buckets.filter(is_archived=False)
        return buckets

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request.user.is_authenticated:
            rows = (
                rights.visible_tasks(self.request.user).filter(bucket__isnull=False).order_by()
                .annotate(state=Case(When(OPEN_Q, then=Value('open')), When(status=Task.Status.DONE, then=Value('done')), default=Value('other')))
                .values('bucket', 'state').annotate(n=Count('id'))
            )
            context['counts'] = {(r['bucket'], r['state']): r['n'] for r in rows}
        return context


class LabelViewSet(_Named):
    serializer_class = LabelSerializer
    queryset = TaskLabel.objects.all()
