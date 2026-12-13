"""Making and changing tasks: the history, the notifications and the rules.

- Done: completed_at/by are set and progress is 100. A repeating task makes
  its next occurrence (repeat_next).
- Reopened (done -> another status): completed is cleared and the progress
  comes back (from the checklist, else the last progress set by hand).
- With checklist items the progress follows them (sync_progress).
"""
import calendar
from datetime import date, datetime, timedelta

from django.db import transaction
from django.utils import timezone

from apps.lead.followup_time import DAY_OFF, NEPAL
from apps.tasks import history, notify
from apps.tasks.models import Task, TaskAssignee, TaskChecklistItem, TaskEvent

Kind = TaskEvent.Kind
M2M = ('labels', 'assignees', 'watchers')


def nepal_now():
    return timezone.localtime(timezone.now(), NEPAL)


def nepal_today():
    return nepal_now().date()


def touch(task):
    Task.objects.filter(pk=task.pk).update(updated_at=timezone.now())


# ------------------------------------------------------------------ progress

def checklist_progress(task):
    """(total, done, percent) of the checklist; percent is None with no items."""
    items = list(task.checklist.values_list('is_done', flat=True))
    if not items:
        return 0, 0, None
    done = sum(1 for d in items if d)
    return len(items), done, round(done / len(items) * 100)


def sync_progress(task, actor=None):
    """Progress from the checklist (a done task stays at 100). Records the change."""
    if task.status == Task.Status.DONE:
        return
    _, _, percent = checklist_progress(task)
    if percent is None or percent == task.progress:
        return
    before = f'{task.progress}%'
    task.progress = percent
    Task.objects.filter(pk=task.pk).update(progress=percent, updated_at=timezone.now())
    history.record(task, Kind.PROGRESS, actor, field='Progress', before=before, after=f'{percent}%')


def _progress_before_done(task):
    """The progress a reopened task gets back: the checklist, else the last one set by hand."""
    _, _, percent = checklist_progress(task)
    if percent is not None:
        return percent
    last = task.events.filter(kind=Kind.PROGRESS).exclude(after='100%').order_by('-created_at', '-id').first()
    if last and last.after.endswith('%'):
        try:
            return max(0, min(100, int(last.after[:-1])))
        except ValueError:
            return 0
    return 0


# -------------------------------------------------------------------- people

def _set_assignees(task, ids, actor):
    """Make the assignees exactly `ids`. Returns (added, removed)."""
    current = set(task.assignments.values_list('user_id', flat=True))
    wanted = set(ids)
    added, removed = wanted - current, current - wanted
    if removed:
        task.assignments.filter(user_id__in=removed).delete()
    now = timezone.now()
    for pk in added:
        TaskAssignee.objects.create(
            task=task, user_id=pk, assigned_by=actor, assigned_at=now,
            # Taking a task yourself: you have seen it.
            seen_at=now if actor is not None and pk == actor.pk else None,
        )
    return added, removed


def _set_m2m(task, name, ids):
    manager = getattr(task, name)
    current = set(manager.values_list('pk', flat=True))
    wanted = set(ids)
    added, removed = wanted - current, current - wanted
    if removed:
        manager.remove(*removed)
    if added:
        manager.add(*added)
    return added, removed


# ------------------------------------------------------------------ creating

@transaction.atomic
def create_task(data, actor, *, checklist=(), notify_people=True, repeated_from=None):
    data = dict(data)
    labels = [getattr(x, 'pk', x) for x in data.pop('labels', [])]
    assignees = [getattr(x, 'pk', x) for x in data.pop('assignees', [])]
    watchers = [getattr(x, 'pk', x) for x in data.pop('watchers', [])]
    status = data.get('status', Task.Status.TODO)
    task = Task(created_by=actor, repeated_from=repeated_from, **data)
    if status == Task.Status.DONE:
        task.completed_at, task.completed_by, task.progress = timezone.now(), actor, 100
    task.save()
    task.labels.set(labels)
    task.watchers.set(watchers)
    _set_assignees(task, assignees, actor)
    for position, text in enumerate(t.strip() for t in checklist):
        if text:
            TaskChecklistItem.objects.create(task=task, text=text[:255], position=position)
    history.record(task, Kind.CREATED, actor, field='Task', after=task.title)
    history.record_people(task, Kind.ASSIGNED, Kind.UNASSIGNED, 'Assigned to', assignees, [], actor)
    if watchers:
        history.record_people(task, Kind.WATCHER_ADDED, Kind.WATCHER_REMOVED, 'Watcher', watchers, [], actor)
    if labels:
        history.record_labels(task, labels, [], actor)
    sync_progress(task, actor)
    if notify_people:
        notify.assigned(task, assignees, actor)
    return task


@transaction.atomic
def duplicate(task, actor):
    data = {
        'title': task.title, 'description': task.description, 'priority': task.priority,
        'start_date': task.start_date, 'due_date': task.due_date, 'due_time': task.due_time,
        'repeat': task.repeat, 'bucket': task.bucket, 'lead': task.lead,
        'labels': list(task.labels.values_list('pk', flat=True)),
        'assignees': list(task.assignments.values_list('user_id', flat=True)),
        'watchers': list(task.watchers.values_list('pk', flat=True)),
    }
    return create_task(data, actor, checklist=list(task.checklist.values_list('text', flat=True)))


# ------------------------------------------------------------------ changing

@transaction.atomic
def update_task(task, data, actor):
    """Apply validated changes. Returns the next occurrence when the task repeats on done."""
    data = dict(data)
    before = history.snapshot(task)
    old_status = task.status
    old_due = (task.due_date, task.due_time)
    old_remind = task.remind_at
    m2m = {name: [getattr(x, 'pk', x) for x in data.pop(name)] for name in M2M if name in data}

    for field, value in data.items():
        setattr(task, field, value)
    if (task.due_date, task.due_time) != old_due:
        task.overdue_notified_at = None
    if task.remind_at != old_remind:
        task.reminded_at = None
    if task.status != old_status:
        if task.status == Task.Status.DONE:
            task.completed_at, task.completed_by, task.progress = timezone.now(), actor, 100
        elif old_status == Task.Status.DONE:
            task.completed_at, task.completed_by = None, None
            task.progress = _progress_before_done(task)
    task.save()

    history.record_status(task, old_status, actor)
    if Task.Status.DONE in (old_status, task.status) and old_status != task.status:
        # Done sets 100% and reopening brings it back: the status event says it.
        before['progress'] = f'{task.progress}%'
    history.record_changes(task, before, actor)
    added_people = set()
    if 'assignees' in m2m:
        added_people, removed = _set_assignees(task, m2m['assignees'], actor)
        history.record_people(task, Kind.ASSIGNED, Kind.UNASSIGNED, 'Assigned to', added_people, removed, actor)
    if 'watchers' in m2m:
        added, removed = _set_m2m(task, 'watchers', m2m['watchers'])
        history.record_people(task, Kind.WATCHER_ADDED, Kind.WATCHER_REMOVED, 'Watcher', added, removed, actor)
    if 'labels' in m2m:
        added, removed = _set_m2m(task, 'labels', m2m['labels'])
        history.record_labels(task, added, removed, actor)
    if task.status != Task.Status.DONE:
        sync_progress(task, actor)

    notify.status_changed(task, old_status, actor)
    if added_people:
        notify.assigned(task, added_people, actor)
    if (task.due_date, task.due_time) != old_due:
        notify.due_changed(task, actor)

    if task.status == Task.Status.DONE and old_status != Task.Status.DONE and task.repeat != Task.Repeat.NONE:
        # Reopened and done again: its next occurrence is already made.
        if not task.repeats.exists():
            return repeat_next(task, actor)
    return None


# ------------------------------------------------------------------- repeats

def _add_month(day):
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def next_day(day, repeat):
    """The next occurrence's day. Working days skip Saturday, the office's day off."""
    if repeat == Task.Repeat.DAILY:
        return day + timedelta(days=1)
    if repeat == Task.Repeat.WEEKDAYS:
        nxt = day + timedelta(days=1)
        while nxt.weekday() == DAY_OFF:
            nxt += timedelta(days=1)
        return nxt
    if repeat == Task.Repeat.WEEKLY:
        return day + timedelta(days=7)
    if repeat == Task.Repeat.MONTHLY:
        return _add_month(day)
    return day


def repeat_next(task, actor):
    """The next occurrence of a repeating task that was just done."""
    base = task.due_date or nepal_today()
    new_due = next_day(base, task.repeat)
    shift = new_due - base
    remind_at = None
    if task.remind_at:
        remind_at = task.remind_at + shift
        if remind_at <= timezone.now():
            remind_at = None
    data = {
        'title': task.title, 'description': task.description, 'priority': task.priority,
        'start_date': task.start_date + shift if task.start_date else None,
        'due_date': new_due, 'due_time': task.due_time, 'remind_at': remind_at,
        'repeat': task.repeat, 'bucket': task.bucket, 'lead': task.lead,
        'labels': list(task.labels.values_list('pk', flat=True)),
        'assignees': list(task.assignments.values_list('user_id', flat=True)),
        'watchers': list(task.watchers.values_list('pk', flat=True)),
    }
    nxt = create_task(
        data, actor, checklist=list(task.checklist.values_list('text', flat=True)),
        notify_people=False, repeated_from=task,
    )
    if nxt.created_by_id != task.created_by_id:
        Task.objects.filter(pk=nxt.pk).update(created_by=task.created_by_id)
        nxt.created_by_id = task.created_by_id
    when = history.day_text(new_due)
    history.record(task, Kind.REPEATED, actor, field='Repeats', after=when, note=f'Next task #{nxt.pk}')
    history.record(nxt, Kind.REPEATED, actor, field='Repeats', after=when, note=f'Repeats task #{task.pk}')
    return nxt


def due_moment(task):
    """When the task is due, as a Nepal date-time: its time, else the end of its day."""
    if not task.due_date:
        return None
    if task.due_time:
        return datetime.combine(task.due_date, task.due_time, tzinfo=NEPAL)
    return datetime.combine(task.due_date + timedelta(days=1), datetime.min.time(), tzinfo=NEPAL)


def is_overdue(task, now=None):
    if task.status not in Task.OPEN:
        return False
    moment = due_moment(task)
    return moment is not None and moment <= (now or timezone.now())
