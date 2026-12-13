"""The person asked again: a lead found by phone number on the New lead form.

Instead of a second lead, the form goes on the lead they already have
(LeadViewSet.enquired_again):

- the fields picked on the form are saved as an edit, so the lead's history
  shows each one (apps.lead.edit_history);
- each course becomes a new enquiry, at New (one open enquiry per course),
  and the first one the lead's course when it has none;
- a dead, set-aside (Not interested, next batch) or archived lead comes back
  to Responded, when asked;
- the lead counts as answered, so it leaves New and Ledger;
- the lead's counselor is told when someone else added the enquiry or
  brought the lead back.
"""
from apps.lead import actions, dead, parked
from apps.lead.enquiries import add_enquiry, ensure_primary_enquiry
from apps.lead.models import LeadChange, Notification

# The lead fields the New lead form can put on the lead it found.
FORM_FIELDS = (
    'full_name', 'username', 'email', 'secondary_phone',
    'address', 'landmark', 'heard_from', 'visited_office',
)


def is_set_aside(lead):
    """Off the New and Responded tabs: dead, not interested, next batch or archived."""
    return lead.dead_at is not None or bool(lead.parked_as) or lead.is_archived


def bring_back(lead, *, user):
    """A dead, not interested, next-batch or archived lead back to Responded."""
    if lead.is_archived:
        lead.is_archived = False
        lead.save(update_fields=['is_archived'])
        LeadChange.objects.create(lead=lead, field=LeadChange.Field.BIN, from_value='Archive', changed_by=user)
    if lead.dead_at is not None:
        lead = dead.bring_back(lead, user=user)
    elif lead.parked_as:
        lead = parked.unpark(lead, user=user)
    # Off its action's tab too (Not interested, Interested in next batch);
    # "Brought back" is its history row.
    if lead.action_id and lead.action.kind in actions.SETS_ASIDE:
        lead = actions.clear(lead, user=user, record=False)
    return lead


def enquired_again(lead, *, user, courses=(), source=None, note='', come_back=False):
    """The enquiries and the coming back; the form's fields are saved before this.

    Returns the new enquiries. A course the lead already has an open enquiry
    for is refused (ActionRefused), so the caller's transaction saves nothing.
    """
    courses = list(dict.fromkeys(courses))
    brought_back = False
    if come_back and is_set_aside(lead):
        lead = bring_back(lead, user=user)
        brought_back = True
    enquiries = [
        add_enquiry(lead, course=course, user=user, source=source, description=note) for course in courses
    ]
    if courses and lead.primary_course_id is None:
        lead.primary_course = courses[0]
        lead.save(update_fields=['primary_course', 'lead_score'])
        ensure_primary_enquiry(lead, user=user)
    lead.mark_responded()
    if enquiries or brought_back:
        _tell_counselor(lead, user=user, courses=courses, brought_back=brought_back)
    return enquiries


def _tell_counselor(lead, *, user, courses, brought_back):
    counselor = lead.assigned_counselor
    if counselor is None or counselor.pk == user.pk or not counselor.is_active:
        return
    who = f'{lead.display_name} ({lead.reference_number})'
    if courses:
        names = ', '.join(course.name for course in courses)
        message = f'{who} enquired again, about {names}. Added by {user.name}.'
    else:
        message = f'{who} was brought back by {user.name}.'
    Notification.objects.create(
        recipient=counselor, title='Your lead enquired again', message=message, link=f'/leads/{lead.pk}',
    )
