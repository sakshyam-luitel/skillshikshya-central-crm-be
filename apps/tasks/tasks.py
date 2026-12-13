"""Celery jobs of the Bucket list: emails, reminders, overdue notices and the morning summary."""
import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

log = logging.getLogger(__name__)


@shared_task(ignore_result=True)
def send_task_email_task(task_id, user_id, kind, actor_name=''):
    """One task email (queued once the change is saved)."""
    from apps.account.models import User
    from apps.tasks import notify
    from apps.tasks.models import Task

    task = Task.objects.select_related('created_by', 'lead').filter(pk=task_id).first()
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if task is None or user is None or not user.email:
        return
    notify.send_email(task, user, kind, actor_name)


def overdue_tasks(now=None):
    """Open tasks past their deadline with no notice yet: a timed task once its
    time has passed, a date-only task from the next Nepal day."""
    from apps.lead.followup_time import NEPAL
    from apps.tasks.models import Task

    local = timezone.localtime(now or timezone.now(), NEPAL)
    today, now_time = local.date(), local.time()
    return Task.objects.filter(
        status__in=Task.OPEN, due_date__isnull=False, overdue_notified_at__isnull=True,
    ).filter(
        Q(due_date__lt=today) | Q(due_date=today, due_time__isnull=False, due_time__lte=now_time),
    )


@shared_task(ignore_result=True)
def send_task_reminders_task():
    """Every 5 minutes (beat): each reminder once, and each overdue notice once."""
    from apps.tasks import notify
    from apps.tasks.models import Task

    now = timezone.now()
    sent = {'reminders': 0, 'overdue': 0}
    due = Task.objects.filter(status__in=Task.OPEN, remind_at__lte=now, reminded_at__isnull=True)
    for task in due.select_related('created_by', 'lead'):
        # Claim it first: a second run at the same time sends nothing.
        if not Task.objects.filter(pk=task.pk, reminded_at__isnull=True).update(reminded_at=now):
            continue
        try:
            notify.reminder(task)
            sent['reminders'] += 1
        except Exception:  # noqa: BLE001 - one task never stops the others
            log.exception('Reminder for task %s not sent', task.pk)
    for task in overdue_tasks(now).select_related('created_by', 'lead'):
        if not Task.objects.filter(pk=task.pk, overdue_notified_at__isnull=True).update(overdue_notified_at=now):
            continue
        try:
            notify.overdue(task)
            sent['overdue'] += 1
        except Exception:  # noqa: BLE001
            log.exception('Overdue notice for task %s not sent', task.pk)
    return sent


@shared_task(ignore_result=True)
def send_task_summary_task():
    """Daily at 09:00 Nepal (beat): "n due today · m overdue" in the bell of each
    person with open tasks of their own due today or late, unless they turned it off."""
    from apps.account.models import User
    from apps.lead.models import Notification
    from apps.tasks import notify
    from apps.tasks.models import Task, TaskPrefs
    from apps.tasks.views import due_bounds, due_q, mine_q, overdue_q

    today, now_time = due_bounds()
    start_of_day = timezone.now() - timedelta(hours=20)
    off = TaskPrefs.objects.filter(user=OuterRef('pk'), daily_summary=False)
    told = 0
    for user in User.objects.filter(is_active=True).exclude(Exists(off)):
        counts = Task.objects.filter(mine_q(user), status__in=Task.OPEN).aggregate(
            today=Count('id', filter=due_q('today', today, now_time)),
            overdue=Count('id', filter=overdue_q(today, now_time)),
        )
        if not counts['today'] and not counts['overdue']:
            continue
        # Run twice in a morning: the summary is sent once.
        if Notification._base_manager.filter(
            recipient=user, kind='task_summary', created_at__gte=start_of_day,
        ).exists():
            continue
        if notify.summary(user, counts['today'], counts['overdue']):
            told += 1
    return told

