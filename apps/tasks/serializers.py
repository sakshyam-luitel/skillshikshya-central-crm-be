from django.db.models.functions import Lower
from django.utils import timezone
from django.urls import reverse
from rest_framework import serializers

from apps.account.models import User
from apps.tasks import rights, services
from apps.tasks.models import (
    Task, TaskAttachment, TaskBucket, TaskChecklistItem, TaskComment, TaskEvent, TaskLabel, TaskPrefs,
)


def _name(user):
    return (user.name or user.email) if user else None


def _lead_queryset():
    from apps.lead.models import Lead

    return Lead._base_manager.filter(is_deleted=False)


class TaskSerializer(serializers.ModelSerializer):
    labels = serializers.PrimaryKeyRelatedField(many=True, queryset=TaskLabel.objects.all(), required=False)
    assignees = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.filter(is_active=True), required=False,
    )
    watchers = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.filter(is_active=True), required=False,
    )
    lead = serializers.PrimaryKeyRelatedField(queryset=_lead_queryset(), required=False, allow_null=True)
    bucket = serializers.PrimaryKeyRelatedField(
        queryset=TaskBucket.objects.all(), required=False, allow_null=True,
    )
    checklist = serializers.ListField(
        child=serializers.CharField(max_length=255, allow_blank=True), write_only=True, required=False,
    )

    class Meta:
        model = Task
        fields = [
            'id', 'title', 'description', 'status', 'priority', 'progress',
            'start_date', 'due_date', 'due_time', 'remind_at', 'repeat', 'repeated_from',
            'bucket', 'labels', 'assignees', 'watchers', 'lead', 'checklist',
            'created_by', 'created_at', 'updated_at', 'completed_at',
        ]
        read_only_fields = ['repeated_from', 'created_by', 'created_at', 'updated_at', 'completed_at']

    # ---------------------------------------------------------- validation

    def validate_lead(self, lead):
        if lead is None:
            return lead
        from apps.workspace.access import open_workspace_ids

        user = self.context['request'].user
        if lead.workspace_id not in open_workspace_ids(user):
            raise serializers.ValidationError("You can't open this lead's workspace.")
        return lead

    def validate_progress(self, value):
        if value > 100:
            raise serializers.ValidationError('Pick 0 to 100.')
        return value

    def validate(self, attrs):
        task = self.instance
        due_date = attrs['due_date'] if 'due_date' in attrs else getattr(task, 'due_date', None)
        due_time = attrs['due_time'] if 'due_time' in attrs else getattr(task, 'due_time', None)
        if due_time and not due_date:
            raise serializers.ValidationError({'due_time': 'Pick the date first.'})
        remind_at = attrs.get('remind_at')
        if remind_at and remind_at != getattr(task, 'remind_at', None) and remind_at <= timezone.now():
            raise serializers.ValidationError({'remind_at': 'Pick a time ahead.'})
        if task is not None and 'progress' in attrs and attrs['progress'] != task.progress:
            if task.checklist.exists():
                raise serializers.ValidationError({'progress': 'Progress follows the checklist.'})
        if task is None and 'progress' in attrs and attrs.get('checklist'):
            attrs.pop('progress')
        return attrs

    # ------------------------------------------------------------- output

    def to_representation(self, task):
        data = super().to_representation(task)
        user = self.context['request'].user
        assignments = list(task.assignments.all())
        watchers = list(task.watchers.all())
        data.update({
            'labels': [{'id': x.pk, 'name': x.name, 'color': x.color} for x in task.labels.all()],
            'assignees': [
                {'id': a.user_id, 'name': _name(a.user), 'seen': a.seen_at is not None} for a in assignments
            ],
            'watchers': [{'id': u.pk, 'name': _name(u)} for u in watchers],
            'is_overdue': services.is_overdue(task),
            'bucket_name': task.bucket.name if task.bucket_id else None,
            'bucket_color': task.bucket.color if task.bucket_id else None,
            'created_by_name': _name(task.created_by),
            'completed_by_name': _name(task.completed_by),
            'lead_name': task.lead.display_name if task.lead_id else None,
            'lead_workspace': task.lead.workspace.slug if task.lead_id else None,
            'lead_workspace_name': task.lead.workspace.name if task.lead_id else None,
            'checklist_total': getattr(task, 'n_checklist', None),
            'checklist_done': getattr(task, 'n_checklist_done', None),
            'comments_count': getattr(task, 'n_comments', None),
            'attachments_count': getattr(task, 'n_attachments', None),
            'my_role': rights.role(task, user),
            'can_edit': rights.can_edit(task, user),
            'can_update': rights.can_update(task, user),
            'is_new': any(a.user_id == user.pk and a.seen_at is None for a in assignments),
        })
        if data['checklist_total'] is None:
            items = list(task.checklist.values_list('is_done', flat=True))
            data['checklist_total'], data['checklist_done'] = len(items), sum(1 for d in items if d)
        if data['comments_count'] is None:
            data['comments_count'] = task.comments.count()
        if data['attachments_count'] is None:
            data['attachments_count'] = task.attachments.count()
        next_task = self.context.get('next_task')
        if next_task is not None:
            data['next_task'] = next_task.pk
        return data


class ChecklistItemSerializer(serializers.ModelSerializer):
    done_by_name = serializers.SerializerMethodField()

    class Meta:
        model = TaskChecklistItem
        fields = ['id', 'text', 'is_done', 'done_by_name', 'done_at', 'position']
        read_only_fields = ['done_by_name', 'done_at', 'position']

    def get_done_by_name(self, item):
        return _name(item.done_by)

    def validate_text(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Write the item.')
        return value


class CommentSerializer(serializers.ModelSerializer):
    mentions = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.filter(is_active=True), required=False,
    )
    author_name = serializers.SerializerMethodField()

    class Meta:
        model = TaskComment
        fields = ['id', 'body', 'author', 'author_name', 'mentions', 'created_at', 'edited_at']
        read_only_fields = ['author', 'author_name', 'created_at', 'edited_at']

    def get_author_name(self, comment):
        return _name(comment.author)

    def validate_body(self, value):
        if not value.strip():
            raise serializers.ValidationError('Write the comment.')
        return value.strip()

    def to_representation(self, comment):
        data = super().to_representation(comment)
        data['mentions'] = [{'id': u.pk, 'name': _name(u)} for u in comment.mentions.all()]
        return data


class AttachmentSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()
    uploaded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = TaskAttachment
        fields = ['id', 'name', 'size', 'content_type', 'url', 'uploaded_by', 'uploaded_by_name', 'created_at']
        read_only_fields = fields

    def get_url(self, attachment):
        path = reverse('task-attachment-download', kwargs={'task_pk': attachment.task_id, 'pk': attachment.pk})
        request = self.context.get('request')
        return request.build_absolute_uri(path) if request is not None else path

    def get_uploaded_by_name(self, attachment):
        return _name(attachment.uploaded_by)


class EventSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = TaskEvent
        fields = ['id', 'kind', 'field', 'before', 'after', 'note', 'actor_name', 'created_at']

    def get_actor_name(self, event):
        return _name(event.actor)


class _NamedSerializer(serializers.ModelSerializer):
    """A bucket or label: names are unique (case ignored); only its maker or a manager changes it."""

    can_edit = serializers.SerializerMethodField()

    def get_can_edit(self, obj):
        user = self.context['request'].user
        return obj.created_by_id == user.pk or rights.is_manager(user)

    def validate_name(self, value):
        value = ' '.join(value.split())
        if not value:
            raise serializers.ValidationError('Enter the name.')
        clash = self.Meta.model.objects.annotate(lname=Lower('name')).filter(lname=value.lower())
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError(self.clash_message)
        return value


class BucketSerializer(_NamedSerializer):
    clash_message = 'A bucket with this name exists.'
    open_count = serializers.SerializerMethodField()
    done_count = serializers.SerializerMethodField()

    class Meta:
        model = TaskBucket
        fields = ['id', 'name', 'color', 'is_archived', 'position', 'open_count', 'done_count', 'can_edit']

    def _counts(self):
        return self.context.get('counts', {})

    def get_open_count(self, bucket):
        return self._counts().get((bucket.pk, 'open'), 0)

    def get_done_count(self, bucket):
        return self._counts().get((bucket.pk, 'done'), 0)


class LabelSerializer(_NamedSerializer):
    clash_message = 'A label with this name exists.'

    class Meta:
        model = TaskLabel
        fields = ['id', 'name', 'color', 'can_edit']


class PrefsSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskPrefs
        fields = ['email_on_assign', 'email_on_due', 'daily_summary']
