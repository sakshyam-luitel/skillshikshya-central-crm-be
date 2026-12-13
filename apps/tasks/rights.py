"""Who sees and who changes a task.

- Sees it: the creator, an assignee, a watcher, or anyone with
  tasks.view_all_tasks (or change_all_tasks). Staff hold every right.
- Changes everything (and deletes it): the creator, or change_all_tasks.
- An assignee changes the status, progress, reminder and checklist, and
  adds watchers. A watcher can only take themselves off.
- Anyone who sees a task can comment on it and add files.
"""
from django.db.models import Exists, OuterRef, Q

from apps.tasks.models import Task, TaskAssignee

# What an assignee may change besides the checklist, comments and files.
ASSIGNEE_FIELDS = {'status', 'progress', 'remind_at', 'watchers'}
NOT_YOURS = 'Only the person who made the task can change that.'


def is_manager(user):
    """Changes and deletes every task."""
    return bool(user.is_staff or user.is_superuser or user.has_perm('tasks.change_all_tasks'))


def sees_all(user):
    return bool(is_manager(user) or user.has_perm('tasks.view_all_tasks'))


def involved_q(user):
    """Tasks this user made, was given or watches."""
    assigned = TaskAssignee.objects.filter(task=OuterRef('pk'), user=user)
    watching = Task.watchers.through.objects.filter(task_id=OuterRef('pk'), user_id=user.pk)
    return Q(created_by=user) | Q(Exists(assigned)) | Q(Exists(watching))


def visible_tasks(user, queryset=None):
    queryset = Task.objects.all() if queryset is None else queryset
    if sees_all(user):
        return queryset
    return queryset.filter(involved_q(user))


def assignee_ids(task):
    cached = getattr(task, '_prefetched_objects_cache', {}).get('assignments')
    if cached is not None:
        return {a.user_id for a in cached}
    return set(task.assignments.values_list('user_id', flat=True))


def watcher_ids(task):
    cached = getattr(task, '_prefetched_objects_cache', {}).get('watchers')
    if cached is not None:
        return {u.pk for u in cached}
    return set(task.watchers.values_list('id', flat=True))


def role(task, user):
    """creator, assignee, watcher or manager (sees every task); None when they can't see it."""
    if task.created_by_id == user.pk:
        return 'creator'
    if user.pk in assignee_ids(task):
        return 'assignee'
    if user.pk in watcher_ids(task):
        return 'watcher'
    if sees_all(user):
        return 'manager'
    return None


def can_edit(task, user):
    """Change any field, the people on it, and delete it."""
    return task.created_by_id == user.pk or is_manager(user)


def can_update(task, user):
    """Change the status, progress and checklist."""
    return can_edit(task, user) or user.pk in assignee_ids(task)


def can_see(task, user):
    return role(task, user) is not None


def check_fields(task, user, changed, watchers_before=None, watchers_after=None):
    """None when the user may make these changes, else the message to refuse with.

    `changed` is the set of fields whose value changes.
    """
    if not changed or can_edit(task, user):
        return None
    me = user.pk
    if me in assignee_ids(task):
        extra = changed - ASSIGNEE_FIELDS
        if extra:
            return NOT_YOURS
        if 'watchers' in changed:
            removed = set(watchers_before or ()) - set(watchers_after or ())
            if removed - {me}:
                return 'You can add watchers, or take yourself off.'
        return None
    if me in watcher_ids(task):
        if changed != {'watchers'}:
            return NOT_YOURS
        added = set(watchers_after or ()) - set(watchers_before or ())
        removed = set(watchers_before or ()) - set(watchers_after or ())
        if added or removed - {me}:
            return 'You can only take yourself off the watchers.'
        return None
    return NOT_YOURS


def attachment_visible(user, addresses):
    """True when the user can see a task that holds one of these file addresses (apps.global_config.views)."""
    from apps.tasks.models import TaskAttachment

    files = TaskAttachment.objects.filter(file__in=addresses)
    if not files.exists():
        return False
    return visible_tasks(user).filter(pk__in=files.values('task_id')).exists()
