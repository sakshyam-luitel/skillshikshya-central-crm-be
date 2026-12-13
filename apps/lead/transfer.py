"""Moving a lead to another workspace, for example from B2C to Master class.

The lead keeps everything that hangs off it: calls, follow-ups, enquiries,
notes, documents, voice notes, its history and the emails sent to it. Its
setup values become the other workspace's ones:

- status: the one of the same name, else that workspace's first open status;
- source and tags: the ones of the same name, made there when missing;
- campaign, priority and sector: the ones of the same name, else none;
- action (the lead's and its calls'): the same name, else the same kind, else none;
- course: the one of the same name, else none. An enquiry keeps the course
  name as text.

The counselor stays when they can open the other workspace, unless another
one (or none) is picked. Pending follow-ups of someone who can't go with the
new counselor.

The history gets a "Workspace" row with both names and the note, and the lead
gets a "Transferred from <old workspace>" tag.

A lead with a student, an enrollment or a B2B training or expense stays where it is:
money, invoices, batch seats and Teams licences belong to the workspace they
were made in. B2B visits go with the lead.
Call-minute charges stay in the old workspace's balance too: the minutes
were spent there.
"""
from django.db import transaction
from django.db.models import Q

from apps.lead.models import (
    Campaign, Enrollment, Expense, FollowUp, Lead, LeadAction, LeadCall, LeadChange, LeadCourseInterest,
    LeadPriority, LeadSource, LeadStatus, LeadTag, Sector, Training,
)
from apps.lead.services import ActionRefused
from apps.workspace.access import open_workspace_ids
from apps.workspace.context import use_workspace

# Amber, so the tag stands out from the workspace's own ones.
TRANSFERRED_TAG_COLOR = '#d97706'

# Left out of the call: the counselor stays when they can open the other workspace.
KEEP = object()


def transferred_tag_name(workspace):
    return f'Transferred from {workspace.name}'


def why_not(lead):
    """Why this lead can't move, or None when it can."""
    from apps.student.models import Student

    if lead.is_deleted:
        return 'This lead is in the recycle bin.'
    if lead.is_converted or Student._base_manager.filter(lead=lead).exists():
        return 'A student stays in its workspace.'
    if Enrollment._base_manager.filter(lead=lead).exists():
        return 'A lead with an enrollment stays in its workspace.'
    if Training._base_manager.filter(lead=lead).exists():
        return 'A lead with trainings stays in its workspace.'
    if Expense._base_manager.filter(lead=lead).exists():
        return 'A lead with expenses stays in its workspace.'
    return None


def can_open(user, workspace):
    return user is not None and user.is_active and workspace.pk in open_workspace_ids(user)


def same_phone(lead, workspace):
    """A lead in the other workspace with the same phone, if there is one."""
    from apps.lead.phones import phone_matches

    with use_workspace(workspace.pk):
        return phone_matches(lead.phone, lead.secondary_phone, exclude=lead.pk).first()


class _Twins:
    """The other workspace's setup rows that stand for this workspace's ones."""

    def __init__(self, workspace):
        self.workspace = workspace
        self._found = {}

    def _named(self, model, name):
        return model._base_manager.filter(workspace=self.workspace, name__iexact=name).order_by('pk').first()

    def _once(self, kind, row, find):
        if row is None:
            return None
        if row.workspace_id == self.workspace.pk:
            return row
        key = (kind, row.pk)
        if key not in self._found:
            self._found[key] = find(row)
        return self._found[key]

    def status(self, row):
        return self._once('status', row, lambda r: self._named(LeadStatus, r.name) or (
            LeadStatus._base_manager.filter(workspace=self.workspace, is_active=True, is_final=False)
            .order_by('sort_order', 'name', 'pk').first()
        ))

    def source(self, row):
        return self._once('source', row, lambda r: self._named(LeadSource, r.name) or LeadSource._base_manager.create(
            workspace=self.workspace, name=r.name, description=r.description,
            is_active=r.is_active, is_protected=r.is_protected, branch_id=r.branch_id,
        ))

    def tag(self, row):
        return self._once('tag', row, lambda r: self._named(LeadTag, r.name) or LeadTag._base_manager.create(
            workspace=self.workspace, name=r.name, color=r.color, is_active=r.is_active, branch_id=r.branch_id,
        ))

    def campaign(self, row):
        return self._once('campaign', row, lambda r: self._named(Campaign, r.name))

    def priority(self, row):
        return self._once('priority', row, lambda r: self._named(LeadPriority, r.name))

    def sector(self, row):
        return self._once('sector', row, lambda r: self._named(Sector, r.name))

    def action(self, row):
        def find(r):
            same = LeadAction._base_manager.filter(workspace=self.workspace, name__iexact=r.name).first()
            if same is None and r.kind:
                same = LeadAction._base_manager.filter(workspace=self.workspace, kind=r.kind).first()
            return same

        return self._once('action', row, find)

    def course(self, row):
        from apps.course.models import Course

        return self._once('course', row, lambda r: self._named(Course, r.name))

    def transferred_tag(self, source_workspace):
        name = transferred_tag_name(source_workspace)
        return self._named(LeadTag, name) or LeadTag._base_manager.create(
            workspace=self.workspace, name=name, color=TRANSFERRED_TAG_COLOR,
        )


@transaction.atomic
def transfer(lead, workspace, *, user, note, counselor=KEEP, twins=None):
    """Move the lead to `workspace`. Returns the lead; ActionRefused when it can't move."""
    lead = Lead._base_manager.select_for_update(of=('self',)).select_related(
        'workspace', 'status', 'assigned_counselor',
    ).get(pk=lead.pk)
    reason = why_not(lead)
    if reason:
        raise ActionRefused(reason)
    if lead.workspace_id == workspace.pk:
        raise ActionRefused(f'This lead is already in {workspace.name}.')
    if not can_open(user, workspace):
        raise ActionRefused(f'You cannot open {workspace.name}.')
    if counselor is not KEEP and counselor is not None and not can_open(counselor, workspace):
        raise ActionRefused(f'{counselor.name} cannot open {workspace.name}.')

    twins = twins or _Twins(workspace)
    was = lead.workspace
    old_status = lead.status.name if lead.status else ''
    tags = list(lead.tags.all())

    if counselor is KEEP:
        counselor = lead.assigned_counselor if can_open(lead.assigned_counselor, workspace) else None

    lead.workspace = workspace
    lead.status = twins.status(lead.status)
    lead.source = twins.source(lead.source)
    lead.campaign = twins.campaign(lead.campaign)
    lead.priority = twins.priority(lead.priority)
    lead.sector = twins.sector(lead.sector)
    lead.action = twins.action(lead.action)
    lead.primary_course = twins.course(lead.primary_course)
    lead.assigned_counselor = counselor
    lead.updated_by = user
    lead._changed_by = user
    new_status = lead.status.name if lead.status else ''
    # The status row is written below with both names; Lead.save() would look
    # them up in one workspace only.
    lead._original_status_id = lead.status_id
    # In the new workspace: the new counselor's notice and email go out from there.
    with use_workspace(workspace.pk):
        lead.save()
    lead.tags.set([twins.tag(t) for t in tags] + [twins.transferred_tag(was)])

    for enquiry in LeadCourseInterest._base_manager.filter(lead=lead).select_related('course', 'source', 'counselor'):
        if enquiry.course is not None and enquiry.course.workspace_id != workspace.pk:
            twin = twins.course(enquiry.course)
            if twin is None and not enquiry.course_name:
                enquiry.course_name = enquiry.course.name
            enquiry.course = twin
        enquiry.source = twins.source(enquiry.source)
        if enquiry.counselor_id and not can_open(enquiry.counselor, workspace):
            enquiry.counselor = counselor
        enquiry.save(update_fields=['course', 'course_name', 'source', 'counselor'])

    for call in LeadCall._base_manager.filter(lead=lead, action__isnull=False).select_related('action'):
        LeadCall._base_manager.filter(pk=call.pk).update(action=twins.action(call.action))

    pending = FollowUp._base_manager.filter(lead=lead, status=FollowUp.Status.PENDING, assigned_to__isnull=False)
    for followup in pending.select_related('assigned_to'):
        if not can_open(followup.assigned_to, workspace):
            FollowUp._base_manager.filter(pk=followup.pk).update(assigned_to=counselor)

    _move_emails(lead, workspace)

    LeadChange.objects.create(
        lead=lead, field=LeadChange.Field.WORKSPACE, from_value=was.name, to_value=workspace.name,
        note=note, changed_by=user,
    )
    if old_status and new_status and old_status.lower() != new_status.lower():
        LeadChange.objects.create(
            lead=lead, field=LeadChange.Field.STATUS, from_value=old_status, to_value=new_status, changed_by=user,
        )
    _tell_old_workspace(lead, was)
    return lead


def _move_emails(lead, workspace):
    """The emails sent to the lead move too, so they stay in its history."""
    from apps.global_config.models import EmailLog

    EmailLog._base_manager.filter(Q(lead=lead) | Q(enrollment__lead=lead)).update(workspace=workspace)


def _tell_old_workspace(lead, was):
    """Open screens of the old workspace drop the lead without a reload."""
    from apps.live.events import note_change

    note_change('lead', lead.pk, lead_id=lead.pk, action='moved', workspace_id=was.pk)
