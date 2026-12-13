from django.contrib import admin

from apps.tasks.models import (
    Task, TaskAssignee, TaskAttachment, TaskBucket, TaskChecklistItem, TaskComment, TaskEvent, TaskLabel,
    TaskPrefs,
)


class AssigneeInline(admin.TabularInline):
    model = TaskAssignee
    fk_name = 'task'
    extra = 0
    raw_id_fields = ['user', 'assigned_by']


class ChecklistInline(admin.TabularInline):
    model = TaskChecklistItem
    extra = 0
    raw_id_fields = ['done_by']


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ['id', 'title', 'status', 'priority', 'due_date', 'created_by', 'created_at']
    list_filter = ['status', 'priority', 'repeat']
    search_fields = ['title', 'description']
    raw_id_fields = ['created_by', 'completed_by', 'lead', 'repeated_from', 'watchers']
    inlines = [AssigneeInline, ChecklistInline]


@admin.register(TaskEvent)
class TaskEventAdmin(admin.ModelAdmin):
    list_display = ['id', 'task', 'kind', 'field', 'actor', 'created_at']
    list_filter = ['kind']
    raw_id_fields = ['task', 'actor']


admin.site.register(TaskBucket)
admin.site.register(TaskLabel)
admin.site.register(TaskComment)
admin.site.register(TaskAttachment)
admin.site.register(TaskPrefs)
