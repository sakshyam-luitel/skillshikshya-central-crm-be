"""History of what was edited on the lead's form and on the student's form.

    before = snapshot(lead, LEAD_FIELDS)
    ...save...
    record_edits(lead, before, snapshot(lead, LEAD_FIELDS), user=request.user)

Each changed field becomes one LeadChange row (note = the field's name, from
and to = the values as shown then). The lead's timeline shows one save as one
"Lead details edited" item listing every field changed.

Status and counselor are not here: Lead.save() already records those, and
marking dead, setting aside and actions have their own rows. An enrollment's
edits become one EnrollmentHistory row (record_enrollment_edits).
"""
from decimal import Decimal

from apps.lead.models import LeadChange

LONG = 255

# Field -> the name shown in the history.
LEAD_FIELDS = {
    'full_name': 'Name',
    'phone': 'Phone',
    'secondary_phone': 'Second phone',
    'email': 'Email',
    'username': 'Username',
    'address': 'Address',
    'province': 'Province',
    'city': 'City',
    'landmark': 'Landmark',
    'reference_number': 'Reference number',
    'source': 'Source',
    'heard_from': 'Heard from',
    'visited_office': 'Visited office',
    'campaign': 'Campaign',
    'branch': 'Branch',
    'priority': 'Priority',
    'primary_course': 'Course',
    'expected_revenue': 'Expected revenue',
    'tags': 'Tags',
    'notes': 'Notes',
    'sector': 'Sector',
    'website': 'Website',
}

ENROLLMENT_FIELDS = {
    'course': 'Course',
    'batch': 'Batch',
    'shift': 'Shift',
    'enrollment_date': 'Enrollment date',
    'status': 'Status',
    'standard_discount': 'Discount',
    'additional_discount': 'Extra discount',
    'agreed_amount': 'Agreed fee',
    'sold_by': 'Sold by',
    'remarks': 'Remarks',
}

STUDENT_FIELDS = {
    'full_name': 'Name',
    'phone': 'Phone',
    'secondary_phone': 'Second phone',
    'email': 'Email',
    'date_of_birth': 'Date of birth',
    'gender': 'Gender',
    'address': 'Address',
    'city': 'City',
    'state': 'State',
    'guardian_name': 'Guardian name',
    'guardian_phone': 'Guardian phone',
    'guardian_relation': 'Guardian relation',
    'emergency_contact_name': 'Emergency contact',
    'emergency_contact_phone': 'Emergency phone',
    'source': 'Source',
    'branch': 'Branch',
    'assigned_counselor': 'Counselor',
    'enrolled_at': 'Enrolled on',
    'status': 'Status',
    'photo_url': 'Photo',
    'notes': 'Notes',
}


def _shown(value):
    if value is None or value == '':
        return ''
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, Decimal):
        return f'{value:,.2f}'.rstrip('0').rstrip('.')
    if hasattr(value, 'strftime'):
        return value.strftime('%-d %b %Y')
    text = ' '.join(str(value).split())
    return text if len(text) <= LONG else text[:LONG - 1] + '…'


def _value(obj, name):
    field = obj._meta.get_field(name)
    if field.many_to_many:
        if obj.pk is None:
            return ''
        return ', '.join(sorted(str(t) for t in getattr(obj, name).all()))
    if field.is_relation:
        return _shown(getattr(obj, name))
    if field.choices:
        return _shown(getattr(obj, f'get_{name}_display')())
    return _shown(getattr(obj, name))


def snapshot(obj, fields):
    """The fields of `obj` as shown in the history."""
    return {name: _value(obj, name) for name in fields}


def changed(before, after, fields):
    """{name: value} before and after, of the fields that changed only."""
    names = [n for n in fields if before.get(n) != after.get(n)]
    return (
        {fields[n]: before[n] for n in names},
        {fields[n]: after[n] for n in names},
    )


def record_enrollment_edits(enrollment, before, after, *, user):
    """One "Enrollment edited" history row listing the fields that changed, if any."""
    from apps.lead.models import EnrollmentHistory

    was, now = changed(before, after, ENROLLMENT_FIELDS)
    if not now:
        return None
    return EnrollmentHistory.record(
        enrollment=enrollment, action=EnrollmentHistory.Action.EDIT,
        reason='Edited', performed_by=user, before=was, after=now,
    )


def record_edits(lead, before, after, *, fields, user, kind=LeadChange.Field.EDIT):
    """One LeadChange row per field that changed. Returns how many."""
    rows = [
        LeadChange(
            lead=lead, field=kind, note=fields[name],
            from_value=before[name], to_value=after[name], changed_by=user,
        )
        for name in fields
        if before.get(name) != after.get(name)
    ]
    for row in rows:
        row.save()
    return len(rows)
