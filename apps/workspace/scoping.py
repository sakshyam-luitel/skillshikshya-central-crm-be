"""Rows of one workspace only.

A scoped model's default manager (`objects`) adds a condition that is filled
in when the query runs, from apps.workspace.context:

    <path> = COALESCE(<current workspace>, <path>)

With a workspace picked, only its rows match. With none (jobs, shell,
migrations), every row matches. Because the value is read when the SQL is
built, querysets made at import time (viewset `queryset`, serializer fields)
follow the request's workspace too.

Rows of a lead (calls, follow-ups, enrollments...) are scoped through the
lead, so they need no field of their own. `_base_manager` stays unscoped:
Django uses it for saves, deletes and `row.parent` lookups.
"""
from django.db import models
from django.db.models import F
from django.db.models.expressions import Expression
from django.db.models.functions import Coalesce

from apps.workspace.context import current_workspace_id, workspace_for_new_row


class CurrentWorkspace(Expression):
    output_field = models.BigIntegerField()

    def as_sql(self, compiler, connection):
        workspace_id = current_workspace_id()
        if workspace_id is None:
            return 'NULL', []
        return '%s', [workspace_id]


def in_current_workspace(path='workspace'):
    """A filter: rows of the current workspace (every row when none is picked)."""
    return models.Q(**{f'{path}_id': Coalesce(
        CurrentWorkspace(), F(f'{path}_id'), output_field=models.BigIntegerField(),
    )})


class WorkspaceManager(models.Manager):
    """Rows of the current workspace. Subclasses set the path to the workspace."""

    workspace_path = 'workspace'

    def get_queryset(self):
        return super().get_queryset().filter(in_current_workspace(self.workspace_path))


class ByLead(WorkspaceManager):
    workspace_path = 'lead__workspace'


class ByEnquiry(WorkspaceManager):
    workspace_path = 'enquiry__lead__workspace'


class ByEnrollment(WorkspaceManager):
    workspace_path = 'enrollment__lead__workspace'


class ByTraining(WorkspaceManager):
    workspace_path = 'training__lead__workspace'


class ByPaymentPlan(WorkspaceManager):
    workspace_path = 'plan__enrollment__lead__workspace'


class ByCourse(WorkspaceManager):
    workspace_path = 'course__workspace'


class ByCourseBatch(WorkspaceManager):
    workspace_path = 'course_batch__course__workspace'


class ByStudent(WorkspaceManager):
    workspace_path = 'student__workspace'


def workspace_field():
    """The `workspace` column of a model that belongs to one workspace.

    Not editable: forms and the API never take it, so a row can't be moved to
    another workspace by editing it. Moving a lead is apps.lead.transfer.
    """
    return models.ForeignKey(
        'workspace.Workspace', on_delete=models.PROTECT, related_name='+',
        default=workspace_for_new_row, editable=False,
    )
