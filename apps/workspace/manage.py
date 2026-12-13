"""Adding, copying the setup of, and removing workspaces (Settings › Workspaces)."""
from django.apps import apps
from django.db import transaction
from django.db.models import ProtectedError
from django.utils.text import slugify

from apps.workspace.models import Workspace

# The setup a new workspace can copy, in copy order (a campaign needs its source).
SETUP_MODELS = [
    'lead.LeadStatus', 'lead.LeadSource', 'lead.Campaign', 'lead.LeadPriority', 'lead.LeadTag', 'lead.Sector',
]

# Rows that make a workspace "in use": it can't be removed while it has any.
# Everything else that belongs to it (its setup, settings and logs) goes with it.
DATA_MODELS = {
    'lead.Lead': ('leads', 'lead', 'leads'),
    'course.Course': ('courses', 'course', 'courses'),
    'course.Batch': ('batches', 'batch', 'batches'),
    'student.Student': ('students', 'student', 'students'),
    'lead.TeamsAccount': ('teams_licences', 'Teams licence', 'Teams licences'),
    'callminutes.CallMinutesTransaction': ('call_minutes', 'call-minutes entry', 'call-minutes entries'),
}


def _rows(label, workspace):
    """Every row of `label` in `workspace`, whatever workspace is open."""
    return apps.get_model(label)._base_manager.filter(workspace=workspace)


def unique_slug(name):
    """A slug made from the name that no workspace has yet."""
    base = slugify(name)[:40] or 'workspace'
    slug, n = base, 2
    while Workspace.objects.filter(slug=slug).exists():
        slug, n = f'{base}-{n}', n + 1
    return slug


def copy_setup(source, target):
    """Copy statuses, sources, campaigns, priorities, tags and sectors from `source` to `target`."""
    new_source_ids = {}
    for label in SETUP_MODELS:
        for row in _rows(label, source).order_by('pk'):
            old_pk = row.pk
            row.pk = None
            row.workspace = target
            if label == 'lead.Campaign' and row.source_id is not None:
                row.source_id = new_source_ids.get(row.source_id)
            row.save(force_insert=True)
            if label == 'lead.LeadSource':
                new_source_ids[old_pk] = row.pk


def counts(workspace):
    """How many rows of each kind of data the workspace holds (only kinds it has)."""
    found = {}
    for label, (key, _, _) in DATA_MODELS.items():
        n = _rows(label, workspace).count()
        if n:
            found[key] = n
    return found


def blocked_reason(workspace):
    """Why the workspace can't be removed, or '' when it can."""
    if workspace.is_default:
        return 'The default workspace can’t be removed.'
    words = {key: (one, many) for key, one, many in DATA_MODELS.values()}
    found = counts(workspace)
    if found:
        parts = [f'{n} {words[key][0] if n == 1 else words[key][1]}' for key, n in found.items()]
        return 'It still has ' + ', '.join(parts) + '.'
    return ''


@transaction.atomic
def remove(workspace):
    """Remove an empty workspace with its setup, settings and logs."""
    reason = blocked_reason(workspace)
    if reason:
        raise ValueError(reason)
    # A protected source guards its leads; this workspace has none.
    _rows('lead.LeadSource', workspace).update(is_protected=False)
    # Every row pointing at the workspace (its links are hidden: related_name '+').
    linked = [
        (rel.related_model, rel.field.name)
        for rel in Workspace._meta.get_fields(include_hidden=True)
        if rel.auto_created and (rel.one_to_many or rel.one_to_one)
    ]
    # Rows can protect each other (a campaign its source); go round until all are gone.
    for _ in range(len(linked) + 1):
        left = []
        for model, field in linked:
            try:
                with transaction.atomic():
                    model._base_manager.filter(**{field: workspace}).delete()
            except ProtectedError:
                left.append((model, field))
        if not left:
            break
        linked = left
    workspace.users.clear()
    workspace.delete()
