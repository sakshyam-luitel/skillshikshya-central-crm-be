"""Open browsers hear about task changes in every workspace (apps.live.events).

Tasks have no workspace, so these go to every workspace's browsers. Each
browser fetches its list again with its own rights.

A deleted file row (alone, or with its task) takes its file with it.
"""
from django.db.models.signals import m2m_changed, post_delete, post_save

from apps.live.events import note_change
from apps.tasks import files
from apps.tasks.models import (
    Task, TaskAssignee, TaskAttachment, TaskBucket, TaskChecklistItem, TaskComment, TaskLabel,
)

PARTS = (TaskAssignee, TaskChecklistItem, TaskComment, TaskAttachment)
CONFIG = (TaskBucket, TaskLabel)


def _task_saved(sender, instance, created, raw=False, **kwargs):
    if not raw:
        note_change('task', instance.pk, lead_id=instance.lead_id, action='created' if created else 'updated')


def _task_deleted(sender, instance, **kwargs):
    note_change('task', instance.pk, lead_id=instance.lead_id, action='deleted')


def _part_changed(sender, instance, raw=False, **kwargs):
    # Only the task's id: when a task is deleted its parts go first.
    if not raw:
        note_change('task', instance.task_id)


def _people_changed(sender, instance, action, reverse, pk_set=None, **kwargs):
    if not action.startswith('post_'):
        return
    if reverse:
        for pk in pk_set or ():
            note_change('task', pk)
    else:
        note_change('task', instance.pk)


def _attachment_deleted(sender, instance, **kwargs):
    files.remove_after_commit(instance.file)


def _config_saved(sender, instance, created, raw=False, **kwargs):
    if not raw:
        note_change('task_config', instance.pk, action='created' if created else 'updated')


def _config_deleted(sender, instance, **kwargs):
    note_change('task_config', instance.pk, action='deleted')


post_save.connect(_task_saved, sender=Task, dispatch_uid='tasks_live_saved')
post_delete.connect(_task_deleted, sender=Task, dispatch_uid='tasks_live_deleted')
for model in PARTS:
    post_save.connect(_part_changed, sender=model, dispatch_uid=f'tasks_live_saved_{model.__name__}')
    post_delete.connect(_part_changed, sender=model, dispatch_uid=f'tasks_live_deleted_{model.__name__}')
for through in (Task.labels.through, Task.watchers.through):
    m2m_changed.connect(_people_changed, sender=through, dispatch_uid=f'tasks_live_m2m_{through.__name__}')
for model in CONFIG:
    post_save.connect(_config_saved, sender=model, dispatch_uid=f'tasks_live_config_saved_{model.__name__}')
    post_delete.connect(_config_deleted, sender=model, dispatch_uid=f'tasks_live_config_deleted_{model.__name__}')
post_delete.connect(_attachment_deleted, sender=TaskAttachment, dispatch_uid='tasks_file_deleted')
