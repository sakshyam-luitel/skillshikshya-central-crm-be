"""History of a B2B organization's contact people, as LeadChange rows (field 'contact').

- added: note is the person's name, to_value 'Added';
- edited: one row per field changed, note '<name> · <field>', from and to the values as shown;
- removed: note is the name, to_value 'Removed'.

The lead's timeline shows each save as one item (apps.lead.timeline).
"""
from apps.lead import edit_history
from apps.lead.models import LeadChange

# Field -> the name shown in the history.
FIELDS = {
    'name': 'Name',
    'designation': 'Designation',
    'phone': 'Phone',
    'email': 'Email',
    'no_email': "Don't email",
    'notes': 'Notes',
}
ADDED = 'Added'
REMOVED = 'Removed'
SEP = ' · '


def snapshot(contact):
    """The contact's fields as shown in the history, to compare after a save."""
    return edit_history.snapshot(contact, FIELDS)


def _row(contact, user, **values):
    return LeadChange.objects.create(lead_id=contact.lead_id, field=LeadChange.Field.CONTACT, changed_by=user, **values)


def added(contact, user):
    return _row(contact, user, note=contact.name, to_value=ADDED)


def removed(contact, user):
    return _row(contact, user, note=contact.name, to_value=REMOVED)


def edited(contact, before, user):
    """One row per field changed since `before` (snapshot). Returns how many."""
    after = snapshot(contact)
    names = [name for name in FIELDS if before.get(name) != after[name]]
    for name in names:
        _row(
            contact, user, note=f'{contact.name}{SEP}{FIELDS[name]}',
            from_value=before.get(name, ''), to_value=after[name],
        )
    return len(names)
