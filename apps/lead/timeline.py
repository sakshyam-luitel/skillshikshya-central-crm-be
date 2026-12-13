"""Everything about a person in one list, newest first.

Read-only: it is built from the records the other steps already keep
(enquiries and their stage changes, calls, notes, follow-ups, enrollment
history, payments, invoices, reminders, documents, voice notes and emails
a counselor wrote). Nothing is stored for it. Emails the system sends on its
own are left out: nobody did anything there.

Each item: id, kind, at, title, detail, by, course, enrollment, enquiry,
voice_note, call_recording, email, amount, duration_seconds, before, after.
`kind` is one of KINDS, so the screen can show one kind at a time.
call_recording is the call's id when the call has a recording (played at
calls/{id}/recording/). email is the id of an email to the lead (shown at
leads/{id}/emails/{email}/).
"""
from datetime import datetime, time

from django.utils import timezone

from apps.global_config.models import EmailLog
from apps.global_config.permissions import OPEN
from apps.invoices.models import Invoice
from apps.lead import b2b_history, contacts
from apps.lead.models import (
    EnquiryStageChange, EnrollmentHistory, FollowUp, LeadActivity, LeadCall, LeadChange,
    Expense, LeadDocument, Payment, ReminderLog, TrainingPayment, Visit, VoiceNote,
)

KINDS = [
    'lead', 'enquiry', 'call', 'note', 'follow_up', 'voice_note', 'enrollment', 'batch',
    'money', 'teams', 'reminder', 'document', 'email', 'contact', 'visit', 'training',
    'task',
]

Action = EnrollmentHistory.Action
HISTORY_KIND = {
    Action.EDIT: 'enrollment',
    Action.CONFIRM: 'enrollment',
    Action.CANCEL: 'enrollment',
    Action.REINSTATE: 'enrollment',
    Action.JOIN_BATCH: 'batch',
    Action.SWITCH_BATCH: 'batch',
    Action.PAUSE: 'batch',
    Action.RESUME: 'batch',
    Action.GIVE_LICENCE: 'teams',
    Action.FREE_LICENCE: 'teams',
    Action.PAUSE_LICENCE: 'teams',
    Action.RESUME_LICENCE: 'teams',
    Action.COMPLETE: 'enrollment',
    Action.UNDO_COMPLETE: 'enrollment',
    Action.CHANGE_STATUS: 'enrollment',
    Action.MOVE_BRANCH: 'enrollment',
}  # everything else is money: fee changes, charges, discounts, refunds, voids, invoices, due dates

# History rows about money: shown only to users who can see payments.
MONEY_ACTIONS = [action for action in Action.values if action not in HISTORY_KIND]

# The right each kind needs. Fees, paid and left on an enrollment come with
# the enrollment; single payments, refunds and invoices need view_payment.
KIND_RIGHTS = {
    'lead': 'lead.view_lead',
    'enquiry': 'lead.view_leadcourseinterest',
    'call': 'lead.view_leadcall',
    'note': 'lead.view_leadactivity',
    'follow_up': 'lead.view_followup',
    'voice_note': 'lead.view_voicenote',
    'enrollment': 'lead.view_enrollment',
    'batch': 'lead.view_enrollment',
    'teams': 'lead.view_enrollment',
    'reminder': 'lead.view_enrollment',
    'money': 'lead.view_payment',
    'document': 'lead.view_leaddocument',
    'email': 'lead.view_lead',
    # A B2B organization's contact people added, edited or removed.
    'contact': 'lead.view_lead',
    # A B2B organization's visits, and the trainings sold to it.
    'visit': 'lead.view_visit',
    'training': 'lead.view_training',
    # Bucket list tasks linked to the lead: each only to who can see that task.
    'task': OPEN,
}
assert set(KIND_RIGHTS) == set(KINDS)


def visible_kinds(user):
    """The kinds of history this user may see."""
    from apps.global_config.permissions import can

    return {kind for kind, right in KIND_RIGHTS.items() if can(user, right)}

EMAIL_TITLE = {
    EmailLog.Status.QUEUED: 'Email sending',
    EmailLog.Status.SENT: 'Email sent',
    EmailLog.Status.FAILED: 'Email not sent',
    EmailLog.Status.SKIPPED: 'Email not sent',
}
INVOICE_TITLE = {Invoice.Type.ENROLLMENT: 'Fee invoice', Invoice.Type.PAYMENT: 'Receipt'}


def _name(user):
    return user.name if user else None


def _course(course, fallback=None):
    return course.name if course else fallback


def _item(kind, key, at, title, **extra):
    return {
        'id': f'{kind}-{key}',
        'kind': kind,
        'at': at,
        'title': title,
        'detail': extra.pop('detail', '') or '',
        'by': extra.pop('by', None),
        'course': extra.pop('course', None),
        'enrollment': extra.pop('enrollment', None),
        'enquiry': extra.pop('enquiry', None),
        'voice_note': extra.pop('voice_note', None),
        'call_recording': extra.pop('call_recording', None),
        'email': extra.pop('email', None),
        'amount': extra.pop('amount', None),
        'duration_seconds': extra.pop('duration_seconds', None),
        'before': extra.pop('before', None),
        'after': extra.pop('after', None),
    }


def _words(value):
    """An old outcome code such as "no_answer" as words ("No answer"); a status name as it is."""
    value = (value or '').strip()
    if '_' in value or value.islower():
        return value.replace('_', ' ').capitalize()
    return value


def _join(*parts):
    return ' · '.join(str(p) for p in parts if p)


FOLLOWUP_FIELDS = {
    LeadChange.Field.FOLLOWUP_TAKEN, LeadChange.Field.FOLLOWUP_OWNER, LeadChange.Field.FOLLOWUP_DUE,
    LeadChange.Field.FOLLOWUP_STATUS, LeadChange.Field.FOLLOWUP_PURPOSE,
}
FOLLOWUP_STATUS_TITLES = {
    'Cancelled': 'Follow-up cancelled', 'Deleted': 'Follow-up deleted',
    'Pending': 'Follow-up reopened', 'Missed': 'Follow-up marked missed',
}
FOLLOWUP_STATUS_VERBS = {'Cancelled': 'cancelled', 'Deleted': 'deleted', 'Pending': 'reopened'}


def _followup_change(c):
    """(title, detail) of a follow-up change row (apps.lead.followup_owner).

    Said as who did what: "Narayan took over the follow-up from Pujan".
    A change made by a job (no person) keeps a plain title.
    """
    by = _name(c.changed_by)
    was, now = c.from_value or 'Unassigned', c.to_value or 'Unassigned'
    if c.field == LeadChange.Field.FOLLOWUP_TAKEN:
        if not by:
            return 'Follow-up taken over', f'From {was}'
        return (f'{by} took over the follow-up from {was}' if c.from_value else f'{by} took over the follow-up'), ''
    if c.field == LeadChange.Field.FOLLOWUP_OWNER:
        if not by:
            return 'Follow-up reassigned', f'{was} → {now}'
        if not c.from_value:
            return f'{by} assigned the follow-up to {now}', ''
        return f'{by} reassigned the follow-up from {was} to {now}', ''
    if c.field == LeadChange.Field.FOLLOWUP_DUE:
        title = f'{by} moved the follow-up to {c.to_value}' if by else f'Follow-up moved to {c.to_value}'
        return title, f'Was {c.from_value}'
    if c.field == LeadChange.Field.FOLLOWUP_PURPOSE:
        title = f'{by} changed the follow-up purpose' if by else 'Follow-up purpose changed'
        return title, f'{c.from_value or "—"} → {c.to_value or "—"}'
    verb = FOLLOWUP_STATUS_VERBS.get(c.to_value)
    if by and verb:
        return f'{by} {verb} the follow-up', ''
    return FOLLOWUP_STATUS_TITLES.get(c.to_value, f'Follow-up {c.to_value.lower()}'), ''


EDIT_TITLES = {
    LeadChange.Field.EDIT: 'Lead details edited',
    LeadChange.Field.STUDENT_EDIT: 'Student details edited',
}


def _edit_items(changes):
    """Edit rows of one save (same form, same person, written together) as one
    item listing every field changed, old and new. `changes` come newest first."""
    items, group, first = [], None, None
    for c in changes:
        same = (
            group is not None and c.field == first.field and c.changed_by_id == first.changed_by_id
            and abs((first.created_at - c.created_at).total_seconds()) < 2
        )
        if not same:
            first = c
            group = _item(
                'lead', f'edit-{c.pk}', c.created_at, EDIT_TITLES[c.field],
                by=_name(c.changed_by), before={}, after={}, detail='',
            )
            items.append(group)
        group['before'][c.note] = c.from_value
        group['after'][c.note] = c.to_value
    return items


CONTACT_TITLES = {contacts.ADDED: 'Contact person added', contacts.REMOVED: 'Contact person removed'}


def _contact_items(changes):
    """A B2B organization's contact person rows (apps.lead.contacts): added and
    removed one item each; the edits of one save as one item, the person's name
    as detail and each field changed, old and new. `changes` come newest first."""
    items, group, first = [], None, None
    for c in changes:
        # An edit's note is '<name> · <field>'; an added or removed row's is the name.
        title = CONTACT_TITLES.get(c.to_value) if contacts.SEP not in c.note else None
        if title:
            items.append(_item('contact', c.pk, c.created_at, title, detail=c.note, by=_name(c.changed_by)))
            group = None
            continue
        name, _, label = c.note.rpartition(contacts.SEP)
        same = (
            group is not None and group['detail'] == name and c.changed_by_id == first.changed_by_id
            and abs((first.created_at - c.created_at).total_seconds()) < 2
        )
        if not same:
            first = c
            group = _item(
                'contact', c.pk, c.created_at, 'Contact person edited',
                detail=name, by=_name(c.changed_by), before={}, after={},
            )
            items.append(group)
        group['before'][label] = c.from_value
        group['after'][label] = c.to_value
    return items


def _midday(day):
    """A date as a time to sort by: midday that day, Nepal time."""
    return timezone.make_aware(datetime.combine(day, time(12)))


def _b2b_items(changes, kind, titles, labels):
    """History rows of visits, trainings or training payments (apps.lead.b2b_history):
    removed (and added, when `titles` has it) one item each, the edits of one
    save as one item with each field changed, old and new. `changes` come newest first."""
    items, group, first = [], None, None
    for c in changes:
        name, sep, label = c.note.rpartition(b2b_history.SEP)
        if not (sep and label in labels):
            title = titles.get(c.to_value)
            if title:
                items.append(_item(kind, f'change-{c.pk}', c.created_at, title, detail=c.note, by=_name(c.changed_by)))
            group = None
            continue
        same = (
            group is not None and group['detail'] == name and c.changed_by_id == first.changed_by_id
            and abs((first.created_at - c.created_at).total_seconds()) < 2
        )
        if not same:
            first = c
            group = _item(
                kind, f'change-{c.pk}', c.created_at, titles['edited'],
                detail=name, by=_name(c.changed_by), before={}, after={},
            )
            items.append(group)
        group['before'][label] = c.from_value
        group['after'][label] = c.to_value
    return items


VISIT_TITLES = {b2b_history.REMOVED: 'Visit removed', 'edited': 'Visit edited'}
TRAINING_TITLES = {
    b2b_history.ADDED: 'Training added', b2b_history.REMOVED: 'Training removed', 'edited': 'Training edited',
}
PAYMENT_TITLES = {b2b_history.REMOVED: 'Payment removed', 'edited': 'Payment edited'}
EXPENSE_TITLES = {b2b_history.REMOVED: 'Expense removed', 'edited': 'Expense edited'}
B2B_CHANGES = {
    LeadChange.Field.VISIT: ('visit', VISIT_TITLES, set(b2b_history.VISIT_FIELDS.values())),
    LeadChange.Field.TRAINING: ('training', TRAINING_TITLES, set(b2b_history.TRAINING_FIELDS.values())),
    LeadChange.Field.TRAINING_PAYMENT: ('money', PAYMENT_TITLES, set(b2b_history.PAYMENT_FIELDS.values())),
    LeadChange.Field.EXPENSE: ('money', EXPENSE_TITLES, set(b2b_history.EXPENSE_FIELDS.values())),
}


def _visit_items(lead):
    """One item per visit, on its date: what kind, the notes, and the rest in `after`."""
    visits = Visit.objects.filter(lead=lead).select_related('contact', 'training', 'created_by').prefetch_related(
        'team', 'riders',
    )
    items = []
    for v in visits:
        items.append(_item(
            'visit', v.pk, _midday(v.date), v.get_kind_display(), detail=v.notes, by=_name(v.created_by),
            after={
                'Date': v.date.isoformat(),
                'Kind': v.get_kind_display(),
                'Mode': v.get_mode_display(),
                'Met': v.contact.name if v.contact_id else v.met,
                'Team': ', '.join(sorted(u.name for u in v.team.all())),
                'Ride': ', '.join(sorted(u.name for u in v.riders.all())),
                'Training': v.training.title if v.training_id else '',
            },
        ))
    return items


def _training_payment_items(lead):
    payments = TrainingPayment.objects.filter(training__lead=lead).select_related('training', 'account', 'created_by')
    return [
        _item(
            'money', f'training-payment-{p.pk}', _midday(p.date), 'Payment received',
            detail=_join(p.training.title, p.account.name if p.account_id else '', p.reference,
                         f'TDS {p.tds:,.2f}' if p.tds else ''),
            by=_name(p.created_by), amount=str(p.amount),
        )
        for p in payments
    ]


def _expense_items(lead):
    """One item per expense of the organization, on its date, with the amount."""
    expenses = Expense._base_manager.filter(lead=lead).select_related('training', 'created_by')
    return [
        _item(
            'money', f'expense-{e.pk}', _midday(e.date), 'Expense added',
            detail=e.title, by=_name(e.created_by), amount=str(e.amount),
            after={
                'Date': e.date.isoformat(),
                'Category': e.get_category_display(),
                'Title': e.title,
                'Amount': f'{e.amount:,.2f}',
                'Vendor': e.vendor,
                'Status': e.get_status_display(),
                'Training': e.training.title if e.training_id else '',
            },
        )
        for e in expenses
    ]


def _task_items(lead, user):
    """Bucket list tasks linked to the lead: added, and done. With no user, every task."""
    from apps.tasks import history
    from apps.tasks.models import Task
    from apps.tasks.rights import visible_tasks

    tasks = Task.objects.filter(lead=lead)
    if user is not None:
        tasks = visible_tasks(user, tasks)
    items = []
    for t in tasks.select_related('created_by', 'completed_by').prefetch_related('assignments__user'):
        people = ', '.join(sorted(_name(a.user) or '' for a in t.assignments.all())) or 'Nobody'
        items.append(_item(
            'task', f'{t.pk}-added', t.created_at, 'Task added', detail=t.title, by=_name(t.created_by),
            before={}, after={'Title': t.title, 'Assigned to': people, 'Due': history.due_text(t) or 'No deadline'},
        ))
        if t.completed_at:
            items.append(_item(
                'task', f'{t.pk}-done', t.completed_at, 'Task done', detail=t.title, by=_name(t.completed_by),
            ))
    return items


def lead_timeline(lead, user=None):
    """`user`: who reads it (tasks show only to who can see them)."""
    items = [
        _item(
            'lead', lead.pk, lead.created_at, 'Lead added',
            detail=_join(
                lead.reference_number, lead.source.name if lead.source else None,
                f'Imported from {lead.custom_data["import_file"]}'
                if (lead.custom_data or {}).get('import_file') else None,
            ),
            by=_name(lead.created_by),
        ),
    ]

    edits, contact_changes = [], []
    b2b_changes = {field: [] for field in B2B_CHANGES}
    for c in LeadChange.objects.filter(lead=lead).select_related('changed_by'):
        if c.field in EDIT_TITLES:
            edits.append(c)
            continue
        if c.field == LeadChange.Field.CONTACT:
            contact_changes.append(c)
            continue
        if c.field in b2b_changes:
            b2b_changes[c.field].append(c)
            continue
        if c.field == LeadChange.Field.BIN:
            by = _name(c.changed_by)
            if c.to_value:
                title = f'{by} moved the lead to the recycle bin' if by else 'Moved to the recycle bin'
            else:
                where = c.from_value.lower()
                title = f'{by} restored the lead from the {where}' if by else f'Restored from the {where}'
            items.append(_item('lead', f'change-{c.pk}', c.created_at, title, by=by))
            continue
        if c.field == LeadChange.Field.DEAD:
            dead = bool(c.to_value)
            items.append(_item(
                'lead', f'change-{c.pk}', c.created_at, 'Moved to Dead leads' if dead else 'Brought back',
                detail=c.to_value if dead else (f'Was: {c.from_value}' if c.from_value else ''),
                by=_name(c.changed_by),
            ))
            continue
        if c.field == LeadChange.Field.PARKED:
            items.append(_item(
                'lead', f'change-{c.pk}', c.created_at,
                f'Moved to {c.to_value}' if c.to_value else 'Brought back',
                detail='' if c.to_value else (f'Was: {c.from_value}' if c.from_value else ''),
                by=_name(c.changed_by),
            ))
            continue
        if c.field == LeadChange.Field.WORKSPACE:
            items.append(_item(
                'lead', f'change-{c.pk}', c.created_at, f'Moved from {c.from_value} to {c.to_value}',
                detail=c.note, by=_name(c.changed_by),
            ))
            continue
        if c.field in FOLLOWUP_FIELDS:
            title, detail = _followup_change(c)
            items.append(_item(
                'follow_up', f'change-{c.pk}', c.created_at, title,
                # A purpose change already shows the purpose.
                detail=_join(detail, '' if c.field == LeadChange.Field.FOLLOWUP_PURPOSE else c.note),
                by=_name(c.changed_by),
                # Which change, for the icon (no "due": that is the "set" row's).
                after={'change': c.field},
            ))
            continue
        if c.field == LeadChange.Field.ACTION:
            items.append(_item(
                'lead', f'change-{c.pk}', c.created_at,
                f'Action: {c.to_value}' if c.to_value else 'Action removed',
                detail=f'Was: {c.from_value}' if c.from_value else '',
                by=_name(c.changed_by),
            ))
            continue
        label = c.get_field_display()
        items.append(_item(
            'lead', f'change-{c.pk}', c.created_at, f'{label} changed',
            by=_name(c.changed_by), before={label: c.from_value}, after={label: c.to_value},
        ))
    items.extend(_edit_items(edits))
    items.extend(_contact_items(contact_changes))
    for field, (kind, titles, labels) in B2B_CHANGES.items():
        items.extend(_b2b_items(b2b_changes[field], kind, titles, labels))
    items.extend(_visit_items(lead))
    items.extend(_training_payment_items(lead))
    items.extend(_expense_items(lead))

    for e in lead.course_interests.select_related('course', 'created_by', 'source'):
        items.append(_item(
            'enquiry', e.pk, e.created_at, 'Enquiry added',
            detail=e.source.name if e.source else '', by=_name(e.created_by),
            course=e.label or None, enquiry=e.pk,
        ))
    changes = EnquiryStageChange.objects.filter(enquiry__lead=lead).select_related(
        'enquiry__course', 'changed_by',
    )
    for c in changes:
        items.append(_item(
            'enquiry', f'stage-{c.pk}', c.created_at,
            f'Enquiry {c.get_to_stage_display().lower()}',
            detail=c.note, by=_name(c.changed_by),
            course=c.enquiry.label or None, enquiry=c.enquiry_id,
        ))

    recorded = set(VoiceNote.objects.filter(lead=lead, call__isnull=False).values_list('call_id', flat=True))
    for c in LeadCall.objects.filter(lead=lead).select_related('created_by'):
        items.append(_item(
            'call', c.pk, c.call_timestamp, f'{c.get_direction_display()} call',
            detail=_join(*dict.fromkeys([_words(c.outcome), c.notes])), by=_name(c.created_by) or c.caller,
            duration_seconds=c.duration_seconds, call_recording=c.pk if c.pk in recorded else None,
        ))

    for a in LeadActivity.objects.filter(lead=lead).select_related('performed_by'):
        items.append(_item(
            'note', a.pk, a.activity_at, a.title,
            detail=a.description, by=_name(a.performed_by),
        ))

    follow_ups = FollowUp.objects.filter(lead=lead).select_related(
        'created_by', 'updated_by', 'assigned_to', 'enrollment__course',
    )
    # "Follow-up set" shows who it is for and when it is due only while no later
    # row says that changed; the change rows tell the rest.
    changed_at = {
        kind: [c.created_at for c in LeadChange.objects.filter(lead=lead, field__in=fields)]
        for kind, fields in (
            ('owner', [LeadChange.Field.FOLLOWUP_TAKEN, LeadChange.Field.FOLLOWUP_OWNER]),
            ('due', [LeadChange.Field.FOLLOWUP_DUE]),
        )
    }

    def unchanged(kind, since):
        return not any(at >= since for at in changed_at[kind])

    for f in follow_ups:
        course = _course(f.enrollment.course) if f.enrollment_id else None
        items.append(_item(
            'follow_up', f.pk, f.created_at, 'Follow-up set',
            detail=_join(f.purpose, _name(f.assigned_to) if unchanged('owner', f.created_at) else ''),
            by=_name(f.created_by), course=course, enrollment=f.enrollment_id,
            after={'due': f.scheduled_at.isoformat()} if unchanged('due', f.created_at) else {},
        ))
        if f.completed_at:
            items.append(_item(
                'follow_up', f'done-{f.pk}', f.completed_at, 'Follow-up done',
                detail=f.notes, by=_name(f.updated_by or f.assigned_to),
                course=course, enrollment=f.enrollment_id,
            ))

    notes = VoiceNote.objects.filter(lead=lead, call__isnull=True).select_related(
        'created_by', 'enquiry__course',
    )
    for v in notes:
        items.append(_item(
            'voice_note', v.pk, v.created_at, 'Voice note',
            detail=v.note, by=_name(v.created_by),
            course=(v.enquiry.label or None) if v.enquiry_id else None,
            enquiry=v.enquiry_id, voice_note=v.pk, duration_seconds=v.duration_seconds,
        ))

    for en in lead.enrollments.select_related('course', 'created_by'):
        items.append(_item(
            'enrollment', en.pk, en.created_at, 'Enrollment added',
            by=_name(en.created_by), course=_course(en.course), enrollment=en.pk,
            amount=str(en.agreed_amount),
        ))
    # Rows from the old branch moves stay in the database but are not shown.
    history = EnrollmentHistory.objects.filter(enrollment__lead=lead).exclude(
        action=Action.MOVE_BRANCH,
    ).select_related('enrollment__course', 'performed_by')
    for h in history:
        items.append(_item(
            HISTORY_KIND.get(h.action, 'money'), h.pk, h.created_at, h.get_action_display(),
            # An edit's fields are the news; its reason is only "Edited".
            detail='' if h.action == Action.EDIT else h.reason, by=_name(h.performed_by), course=_course(h.enrollment.course),
            enrollment=h.enrollment_id, before=h.before, after=h.after,
        ))

    payments = Payment.objects.filter(enrollment__lead=lead).select_related(
        'enrollment__course', 'received_by', 'account',
    )
    for p in payments:
        items.append(_item(
            'money', f'payment-{p.pk}', p.payment_date, 'Payment received',
            detail=_join(p.account_name, p.transaction_reference),
            by=_name(p.received_by), course=_course(p.enrollment.course),
            enrollment=p.enrollment_id, amount=str(p.amount),
        ))

    invoices = Invoice.objects.filter(enrollment__lead=lead).select_related('created_by')
    for i in invoices:
        items.append(_item(
            'money', f'invoice-{i.pk}', i.created_at,
            f'{INVOICE_TITLE.get(i.type, "Invoice")} {i.invoice_number}',
            detail=f'Emailed to {i.emailed_to}' if i.sent_at and i.emailed_to else '',
            by=_name(i.created_by), course=i.course_name, enrollment=i.enrollment_id,
            amount=str(i.amount),
        ))

    reminders = ReminderLog.objects.filter(enrollment__lead=lead).select_related('enrollment__course')
    for r in reminders:
        items.append(_item(
            'reminder', r.pk, r.created_at, f'Reminder: {r.get_step_display().lower()}',
            detail=_join(r.get_channel_display(), r.get_status_display()),
            course=_course(r.enrollment.course), enrollment=r.enrollment_id, amount=str(r.amount),
        ))

    for d in LeadDocument.objects.filter(lead=lead).select_related('uploaded_by'):
        items.append(_item(
            'document', d.pk, d.uploaded_at, d.document_type, by=_name(d.uploaded_by),
        ))

    emails = EmailLog.objects.filter(lead=lead, kind=EmailLog.Kind.LEAD_EMAIL).select_related('created_by')
    for m in emails:
        items.append(_item(
            'email', m.pk, m.created_at, EMAIL_TITLE.get(m.status, 'Email'),
            detail=_join(m.subject, f'To {m.to_email}' if m.to_email else '', m.error if m.status == 'failed' else ''),
            by=_name(m.created_by), email=m.pk,
        ))

    items += _task_items(lead, user)

    items.sort(key=lambda i: i['at'], reverse=True)
    return items
