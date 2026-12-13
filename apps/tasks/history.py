"""A task's history: one TaskEvent per change, with readable before/after text."""
from django.utils import timezone

from apps.lead.followup_time import NEPAL
from apps.tasks.models import Task, TaskEvent

Kind = TaskEvent.Kind


def day_text(day):
    """15 Dec 2026."""
    return f'{day.day} {day.strftime("%b %Y")}' if day else ''


def time_text(t):
    """3:00 PM."""
    return t.strftime('%I:%M %p').lstrip('0') if t else ''


def moment_text(when):
    """15 Dec 2026 3:00 PM, Nepal time."""
    if not when:
        return ''
    local = timezone.localtime(when, NEPAL)
    return f'{day_text(local.date())} {time_text(local.time())}'


def due_text(task):
    if not task.due_date:
        return ''
    return f'{day_text(task.due_date)} {time_text(task.due_time)}'.strip()


def excerpt(text, size=100):
    text = ' '.join((text or '').split())
    return text if len(text) <= size else text[: size - 1].rstrip() + '…'


def user_name(user):
    return (user.name or user.email) if user else ''


def label_of(choices, value):
    return dict(choices).get(value, value or '')


def status_text(value):
    return label_of(Task.Status.choices, value)


def record(task, kind, actor=None, *, field='', before='', after='', note=''):
    return TaskEvent.objects.create(
        task=task, actor=actor, kind=kind, field=field,
        before=before or '', after=after or '', note=note or '',
    )


def snapshot(task):
    """The plain fields of a task, as readable text, to compare after a change."""
    return {
        'title': task.title,
        'description': task.description,
        'status': task.status,
        'priority': label_of(Task.Priority.choices, task.priority),
        'due': due_text(task),
        'start': day_text(task.start_date),
        'reminder': moment_text(task.remind_at),
        'repeat': label_of(Task.Repeat.choices, task.repeat),
        'bucket': task.bucket.name if task.bucket_id else '',
        'lead': task.lead.display_name if task.lead_id else '',
        'progress': f'{task.progress}%',
    }


FIELD_EVENTS = [
    ('title', Kind.TITLE, 'Title'),
    ('description', Kind.DESCRIPTION, 'Description'),
    ('priority', Kind.PRIORITY, 'Priority'),
    ('due', Kind.DUE, 'Deadline'),
    ('start', Kind.START, 'Start'),
    ('reminder', Kind.REMINDER, 'Reminder'),
    ('repeat', Kind.REPEAT, 'Repeat'),
    ('bucket', Kind.BUCKET, 'Bucket'),
    ('lead', Kind.LEAD, 'Lead'),
    ('progress', Kind.PROGRESS, 'Progress'),
]


def record_changes(task, before, actor):
    """One event per plain field that changed since `before` (a snapshot). The status is the caller's."""
    after = snapshot(task)
    for key, kind, field in FIELD_EVENTS:
        if before[key] != after[key]:
            record(task, kind, actor, field=field, before=before[key], after=after[key])


def record_status(task, old, actor):
    """completed, reopened or status."""
    new = task.status
    if old == new:
        return
    if new == Task.Status.DONE:
        kind = Kind.COMPLETED
    elif old == Task.Status.DONE:
        kind = Kind.REOPENED
    else:
        kind = Kind.STATUS
    record(task, kind, actor, field='Status', before=status_text(old), after=status_text(new))


def record_people(task, kind_added, kind_removed, field, added, removed, actor):
    from apps.account.models import User

    names = dict(User.objects.filter(pk__in=set(added) | set(removed)).values_list('pk', 'name'))
    for pk in sorted(added, key=lambda p: names.get(p, '')):
        record(task, kind_added, actor, field=field, after=names.get(pk, ''))
    for pk in sorted(removed, key=lambda p: names.get(p, '')):
        record(task, kind_removed, actor, field=field, before=names.get(pk, ''))


def record_labels(task, added, removed, actor):
    from apps.tasks.models import TaskLabel

    names = dict(TaskLabel.objects.filter(pk__in=set(added) | set(removed)).values_list('pk', 'name'))
    for pk in added:
        record(task, Kind.LABEL_ADDED, actor, field='Label', after=names.get(pk, ''))
    for pk in removed:
        record(task, Kind.LABEL_REMOVED, actor, field='Label', before=names.get(pk, ''))
