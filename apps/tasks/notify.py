"""Bell notifications (and some emails) about tasks.

A task notification has no workspace: it shows in the bell of every
workspace (lead.Notification with workspace NULL). The person who made the
change is never told about it. Emails follow each person's TaskPrefs.
"""
import logging

from django.conf import settings
from django.db import transaction

from apps.tasks import history
from apps.tasks.models import Task, TaskPrefs

log = logging.getLogger(__name__)


def task_link(task):
    return f'/tasks?task={task.pk}'


def prefs_of(user):
    prefs = getattr(user, '_task_prefs_cache', None)
    if prefs is None:
        prefs = TaskPrefs.objects.filter(user=user).first() or TaskPrefs(user=user)
        user._task_prefs_cache = prefs
    return prefs


def _users(ids):
    from apps.account.models import User

    return list(User.objects.filter(pk__in=set(ids), is_active=True))


def _notify(recipients, kind, title, message, link, actor=None):
    """One notification each, never to the actor. Returns who was told."""
    from apps.lead.models import Notification

    told = []
    for user in recipients:
        if actor is not None and user.pk == actor.pk:
            continue
        Notification.objects.create(
            workspace=None, recipient=user, kind=kind, title=title[:255], message=message, link=link,
        )
        told.append(user)
    return told


def _actor(actor):
    return history.user_name(actor) or 'Someone'


def _due_part(task):
    due = history.due_text(task)
    return f' · due {due}' if due else ''


def creator_and_watchers(task):
    ids = set(task.watchers.values_list('id', flat=True))
    if task.created_by_id:
        ids.add(task.created_by_id)
    return ids


def everyone_on(task):
    ids = creator_and_watchers(task)
    ids |= set(task.assignments.values_list('user_id', flat=True))
    return ids


# --------------------------------------------------------------------- events

def assigned(task, user_ids, actor):
    told = _notify(
        _users(user_ids), 'task_assigned', f'{_actor(actor)} gave you a task',
        f'{task.title}{_due_part(task)}', task_link(task), actor,
    )
    for user in told:
        if user.email and prefs_of(user).email_on_assign:
            queue_email(task, user, 'assigned', actor)


def mentioned(task, user_ids, comment, actor):
    return _notify(
        _users(user_ids), 'task_mentioned', f'{_actor(actor)} mentioned you',
        f'{task.title}: {history.excerpt(comment.body)}', task_link(task), actor,
    )


def commented(task, comment, actor, skip_ids=()):
    ids = everyone_on(task) - set(skip_ids)
    return _notify(
        _users(ids), 'task_comment', 'New comment on a task',
        f'{_actor(actor)}: {history.excerpt(comment.body)}', task_link(task), actor,
    )


def status_changed(task, old, actor):
    new = task.status
    if old == new:
        return
    if new == Task.Status.DONE:
        _notify(
            _users(creator_and_watchers(task)), 'task_done', f'{_actor(actor)} finished a task',
            task.title, task_link(task), actor,
        )
    elif old == Task.Status.DONE:
        _notify(
            _users(everyone_on(task)), 'task_reopened', f'{_actor(actor)} reopened a task',
            task.title, task_link(task), actor,
        )
    elif actor is None or actor.pk != task.created_by_id:
        _notify(
            _users(creator_and_watchers(task)), 'task_status',
            f'{_actor(actor)} moved a task to {history.status_text(new)}', task.title, task_link(task), actor,
        )


def due_changed(task, actor):
    due = history.due_text(task) or 'no deadline'
    _notify(
        _users(task.assignments.values_list('user_id', flat=True)), 'task_due_changed', 'Deadline changed',
        f'{task.title}: {due}', task_link(task), actor,
    )


def reminder(task):
    ids = set(task.assignments.values_list('user_id', flat=True)) or {task.created_by_id}
    told = _notify(_users(ids - {None}), 'task_reminder', 'Reminder', task.title, task_link(task))
    for user in told:
        if user.email and prefs_of(user).email_on_due:
            send_email(task, user, 'reminder')


def overdue(task):
    ids = set(task.assignments.values_list('user_id', flat=True))
    if task.created_by_id:
        ids.add(task.created_by_id)
    told = _notify(_users(ids), 'task_overdue', 'Task overdue', task.title, task_link(task))
    for user in told:
        if user.email and prefs_of(user).email_on_due:
            send_email(task, user, 'overdue')


def summary(user, due_today, overdue_count):
    parts = []
    if due_today:
        parts.append(f'{due_today} due today')
    if overdue_count:
        parts.append(f'{overdue_count} overdue')
    if not parts:
        return []
    return _notify([user], 'task_summary', 'Your tasks today', ' · '.join(parts), '/tasks')


# --------------------------------------------------------------------- emails

EMAIL_SUBJECTS = {
    'assigned': 'New task: {title}',
    'reminder': 'Reminder: {title}',
    'overdue': 'Task overdue: {title}',
}
EMAIL_INTROS = {
    'assigned': '{actor} gave you a task.',
    'reminder': 'A reminder for your task.',
    'overdue': 'This task is past its deadline.',
}


def queue_email(task, user, kind, actor=None):
    """Send it from Celery once the change is saved."""
    from apps.tasks.tasks import send_task_email_task

    actor_name = history.user_name(actor)
    task_id, user_id = task.pk, user.pk
    transaction.on_commit(lambda: send_task_email_task.delay(task_id, user_id, kind, actor_name))


def send_email(task, user, kind, actor_name=''):
    """The email for one task notice, with the company email design. Never raises."""
    from django.core.mail import send_mail

    from apps.global_config.mailer import render_email
    from apps.workspace.context import default_workspace_id, use_workspace

    try:
        frontend = (getattr(settings, 'FRONTEND_URL', '') or '').rstrip('/')
        rows = [
            ('Task', task.title),
            ('Priority', history.label_of(Task.Priority.choices, task.priority)),
            ('Deadline', history.due_text(task) or '—'),
            ('Given by', history.user_name(task.created_by) or '—'),
        ]
        if task.lead_id:
            rows.append(('Lead', task.lead.display_name))
        with use_workspace(default_workspace_id()):
            html, text = render_email('tasks/emails/task_email.html', {
                'user_name': user.name,
                'title': history.label_of(
                    [('assigned', 'New task'), ('reminder', 'Task reminder'), ('overdue', 'Task overdue')], kind,
                ),
                'intro': EMAIL_INTROS[kind].format(actor=actor_name or 'Someone'),
                'task_title': task.title,
                'rows': rows,
                'task_url': f'{frontend}/tasks?task={task.pk}',
            })
            send_mail(
                EMAIL_SUBJECTS[kind].format(title=task.title)[:200],
                text, settings.DEFAULT_FROM_EMAIL, [user.email], html_message=html, fail_silently=False,
            )
    except Exception:  # noqa: BLE001 - an email that fails never stops the job
        log.exception('Task email %s for task %s to user %s not sent', kind, task.pk, user.pk)
