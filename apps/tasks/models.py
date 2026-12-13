"""The Bucket list: tasks people give each other, shared by every workspace.

A task has no workspace: it is the same in B2C, Master class and B2B. It
can point at a lead of any workspace. Who sees and changes a task is in
apps.tasks.rights; every change is kept as a TaskEvent (apps.tasks.history).
"""
from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

COLORS = [
    ('slate', 'Slate'), ('red', 'Red'), ('orange', 'Orange'), ('amber', 'Amber'), ('green', 'Green'),
    ('teal', 'Teal'), ('sky', 'Sky'), ('blue', 'Blue'), ('violet', 'Violet'), ('pink', 'Pink'),
]


class TaskBucket(models.Model):
    """A list of tasks, like "Ilam trip" or "Marketing"."""

    name = models.CharField(max_length=80)
    color = models.CharField(max_length=10, choices=COLORS, default='sky')
    is_archived = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'task_buckets'
        ordering = ['position', 'name', 'id']
        constraints = [models.UniqueConstraint(Lower('name'), name='task_bucket_name_unique')]

    def __str__(self):
        return self.name


class TaskLabel(models.Model):
    name = models.CharField(max_length=40)
    color = models.CharField(max_length=10, choices=COLORS, default='slate')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'task_labels'
        ordering = ['name', 'id']
        constraints = [models.UniqueConstraint(Lower('name'), name='task_label_name_unique')]

    def __str__(self):
        return self.name


class Task(models.Model):
    class Status(models.TextChoices):
        TODO = 'todo', 'To do'
        IN_PROGRESS = 'in_progress', 'In progress'
        WAITING = 'waiting', 'Waiting'
        DONE = 'done', 'Done'
        CANCELLED = 'cancelled', 'Cancelled'

    class Priority(models.TextChoices):
        URGENT = 'urgent', 'Urgent'
        HIGH = 'high', 'High'
        NORMAL = 'normal', 'Normal'
        LOW = 'low', 'Low'

    class Repeat(models.TextChoices):
        NONE = 'none', 'Does not repeat'
        DAILY = 'daily', 'Every day'
        WEEKDAYS = 'weekdays', 'Every working day'
        WEEKLY = 'weekly', 'Every week'
        MONTHLY = 'monthly', 'Every month'

    OPEN = (Status.TODO, Status.IN_PROGRESS, Status.WAITING)

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.TODO)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    progress = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    due_time = models.TimeField(null=True, blank=True)
    remind_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True, editable=False)
    overdue_notified_at = models.DateTimeField(null=True, blank=True, editable=False)
    repeat = models.CharField(max_length=10, choices=Repeat.choices, default=Repeat.NONE)
    repeated_from = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='repeats', editable=False,
    )
    bucket = models.ForeignKey(TaskBucket, on_delete=models.SET_NULL, null=True, blank=True, related_name='tasks')
    labels = models.ManyToManyField(TaskLabel, blank=True, related_name='tasks')
    assignees = models.ManyToManyField(
        settings.AUTH_USER_MODEL, through='TaskAssignee', through_fields=('task', 'user'),
        blank=True, related_name='assigned_tasks',
    )
    watchers = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name='watched_tasks')
    # A lead of any workspace (B2B: an organization).
    lead = models.ForeignKey('lead.Lead', on_delete=models.SET_NULL, null=True, blank=True, related_name='tasks')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='tasks_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
        editable=False,
    )

    class Meta:
        db_table = 'tasks'
        ordering = ['-created_at', '-id']
        permissions = [
            ('view_all_tasks', 'Can see every task'),
            ('change_all_tasks', 'Can change and delete every task'),
        ]
        indexes = [
            models.Index(fields=['status', 'due_date'], name='task_status_due_idx'),
            models.Index(fields=['remind_at'], name='task_remind_idx'),
        ]

    def __str__(self):
        return self.title

    @property
    def is_open(self):
        return self.status in self.OPEN


class TaskAssignee(models.Model):
    """Someone a task is given to: who gave it, when, and when they first opened it."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='assignments')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='task_assignments')
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    assigned_at = models.DateTimeField(default=timezone.now)
    seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'task_assignees'
        ordering = ['assigned_at', 'id']
        constraints = [models.UniqueConstraint(fields=['task', 'user'], name='task_assignee_unique')]


class TaskChecklistItem(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='checklist')
    text = models.CharField(max_length=255)
    is_done = models.BooleanField(default=False)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    done_at = models.DateTimeField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'task_checklist_items'
        ordering = ['position', 'id']


class TaskComment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    body = models.TextField()
    mentions = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'task_comments'
        ordering = ['created_at', 'id']


class TaskAttachment(models.Model):
    """A file on a task. `file` is the stored file's address (/api/files/<key>), as every upload."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='attachments')
    file = models.CharField(max_length=500)
    name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField(default=0)
    content_type = models.CharField(max_length=120, blank=True, default='')
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'task_attachments'
        ordering = ['-created_at', '-id']


class TaskEvent(models.Model):
    """One change to a task, for its history. before/after are readable text."""

    class Kind(models.TextChoices):
        CREATED = 'created', 'Created'
        EDITED = 'edited', 'Edited'
        TITLE = 'title', 'Title'
        DESCRIPTION = 'description', 'Description'
        STATUS = 'status', 'Status'
        PRIORITY = 'priority', 'Priority'
        DUE = 'due', 'Deadline'
        START = 'start', 'Start'
        REMINDER = 'reminder', 'Reminder'
        REPEAT = 'repeat', 'Repeat'
        BUCKET = 'bucket', 'Bucket'
        LEAD = 'lead', 'Lead'
        PROGRESS = 'progress', 'Progress'
        ASSIGNED = 'assigned', 'Assigned'
        UNASSIGNED = 'unassigned', 'Unassigned'
        WATCHER_ADDED = 'watcher_added', 'Watcher added'
        WATCHER_REMOVED = 'watcher_removed', 'Watcher removed'
        LABEL_ADDED = 'label_added', 'Label added'
        LABEL_REMOVED = 'label_removed', 'Label removed'
        CHECKLIST_ADDED = 'checklist_added', 'Checklist item added'
        CHECKLIST_DONE = 'checklist_done', 'Checklist item done'
        CHECKLIST_UNDONE = 'checklist_undone', 'Checklist item not done'
        CHECKLIST_REMOVED = 'checklist_removed', 'Checklist item removed'
        CHECKLIST_EDITED = 'checklist_edited', 'Checklist item edited'
        COMMENT = 'comment', 'Comment'
        COMMENT_EDITED = 'comment_edited', 'Comment edited'
        COMMENT_DELETED = 'comment_deleted', 'Comment deleted'
        ATTACHMENT_ADDED = 'attachment_added', 'File added'
        ATTACHMENT_REMOVED = 'attachment_removed', 'File removed'
        COMPLETED = 'completed', 'Completed'
        REOPENED = 'reopened', 'Reopened'
        REPEATED = 'repeated', 'Repeated'

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='events')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    field = models.CharField(max_length=60, blank=True, default='')
    before = models.TextField(blank=True, default='')
    after = models.TextField(blank=True, default='')
    note = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'task_events'
        ordering = ['-created_at', '-id']


class TaskPrefs(models.Model):
    """What a person wants to hear about their tasks. Made on first read."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='task_prefs')
    email_on_assign = models.BooleanField(default=True)
    email_on_due = models.BooleanField(default=True)
    daily_summary = models.BooleanField(default=True)

    class Meta:
        db_table = 'task_prefs'
