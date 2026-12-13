"""History of a B2B organization's visits, trainings, training payments and
expenses, as LeadChange rows (fields 'visit', 'training', 'tr_payment' and
'expense'), like apps.lead.contacts:

- added: note is what it is, to_value 'Added';
- edited: one row per field changed, note '<what> · <field>', from and to the values as shown;
- removed: note is what it was, to_value 'Removed'.

What it is: a visit's '<date> · <kind>', a training's title, a payment's
'<training title> · <amount>', an expense's '<title> · <amount>'. The lead's
timeline groups one save into one item. An expense with no organization has
no history.
"""
from apps.lead import edit_history
from apps.lead.models import LeadChange

ADDED = 'Added'
REMOVED = 'Removed'
SEP = ' · '

VISIT_FIELDS = {
    'date': 'Date',
    'kind': 'Kind',
    'mode': 'Mode',
    'contact': 'Contact',
    'met': 'Met',
    'notes': 'Notes',
    'team': 'Team',
    'riders': 'Ride',
    'training': 'Training',
}
TRAINING_FIELDS = {
    'title': 'Title',
    'hours': 'Hours',
    'days': 'Days',
    'amount': 'Amount',
    'vat': 'VAT',
    'tds_percent': 'TDS %',
    'status': 'Status',
    'start_date': 'Start date',
    'end_date': 'End date',
    'contact': 'Contact',
    'owner': 'Owner',
    'notes': 'Notes',
}
PAYMENT_FIELDS = {
    'date': 'Date',
    'amount': 'Amount',
    'tds': 'TDS',
    'account': 'Account',
    'reference': 'Reference',
    'note': 'Note',
}

EXPENSE_FIELDS = {
    'date': 'Date',
    'category': 'Category',
    'title': 'Title',
    'amount': 'Amount',
    'vendor': 'Vendor',
    'status': 'Status',
    'paid_on': 'Paid on',
    'spent_by': 'Spent by',
    'account': 'Account',
    'training': 'Training',
    'visit': 'Visit',
    'note': 'Note',
}

_FIELD = {
    'visit': (LeadChange.Field.VISIT, VISIT_FIELDS),
    'training': (LeadChange.Field.TRAINING, TRAINING_FIELDS),
    'payment': (LeadChange.Field.TRAINING_PAYMENT, PAYMENT_FIELDS),
    'expense': (LeadChange.Field.EXPENSE, EXPENSE_FIELDS),
}


def _what(kind, row):
    if kind == 'visit':
        return f'{edit_history._shown(row.date)}{SEP}{row.get_kind_display()}'
    if kind == 'training':
        return row.title
    if kind == 'expense':
        return f'{row.title}{SEP}{edit_history._shown(row.amount)}'
    return f'{row.training.title}{SEP}{edit_history._shown(row.amount)}'


def _lead_id(kind, row):
    return row.training.lead_id if kind == 'payment' else row.lead_id


def snapshot(kind, row):
    """The fields of `row` as shown in the history, to compare after a save.
    Team and riders are the people's names, in name order."""
    fields = _FIELD[kind][1]
    return edit_history.snapshot(row, fields)


def _row(kind, row, user, **values):
    if _lead_id(kind, row) is None:
        return None  # An expense with no organization.
    return LeadChange.objects.create(
        lead_id=_lead_id(kind, row), field=_FIELD[kind][0], changed_by=user, **values,
    )


def added(kind, row, user):
    return _row(kind, row, user, note=_what(kind, row), to_value=ADDED)


def removed(kind, row, user):
    return _row(kind, row, user, note=_what(kind, row), to_value=REMOVED)


def edited(kind, row, before, user):
    """One row per field changed since `before` (snapshot). Returns how many."""
    fields = _FIELD[kind][1]
    after = snapshot(kind, row)
    names = [name for name in fields if before.get(name) != after[name]]
    what = _what(kind, row)
    for name in names:
        _row(kind, row, user, note=f'{what}{SEP}{fields[name]}', from_value=before.get(name, ''), to_value=after[name])
    return len(names)
