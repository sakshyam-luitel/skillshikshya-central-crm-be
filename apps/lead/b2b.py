"""The B2B workspace (slug 'b2b'): one lead is one organization, and full_name is its name.

ensure_b2b_setup adds the sectors, stages and call outcomes the B2B team
works with. It only adds what is missing (names match whatever the case) and
never renames or deletes, so it is safe to run again. The data migration
lead 0071 does the same for a b2b workspace that already exists.

name_matches finds organizations with a name like a typed one, so the same
college isn't added twice.
"""
import unicodedata
from decimal import Decimal

from django.db.models import Max

SLUG = 'b2b'

# Training money (apps.lead.b2b_money).
VAT_PERCENT = Decimal('13')
DEFAULT_TDS_PERCENT = Decimal('1.5')
# An in-house mentor's hour when the mentor has no rate of their own.
IN_HOUSE_HOURLY_RATE = Decimal('800')

SECTORS = [
    'College', '+2 College', 'Technical college', 'Tech company', 'Company', 'Corporate house',
    'Bank', 'Insurance', 'Microfinance', 'INGO / NGO', 'Government', 'Consultancy', 'Hotel',
    'Media', 'Internet provider', 'Salon & beauty',
]

# Name, colour, final.
STAGES = [
    ('New', '#64748b', False),
    ('Called', '#0ea5e9', False),
    ('Proposal sent', '#6366f1', False),
    ('Meeting', '#a855f7', False),
    ('MOU signed', '#f59e0b', False),
    ('Training running', '#1da077', False),
    ('Completed', '#15803d', True),
    ('Not interested', '#ef4444', True),
]

# What a call ended with: tags only, not tabs on the list.
OUTCOMES = [
    'Call not received', 'Busy', 'Switched off', 'Number not registered', 'Call later',
    'Wants proposal', 'Meeting fixed', 'Not interested',
]


def _missing(model, workspace, names):
    have = {n.casefold() for n in model._base_manager.filter(workspace=workspace).values_list('name', flat=True)}
    return [n for n in names if n.casefold() not in have]


def _next_position(model, workspace, field='position'):
    last = model._base_manager.filter(workspace=workspace).aggregate(last=Max(field))['last']
    return 0 if last is None else last + 1


def fill(workspace, *, Sector, LeadStatus, LeadAction):
    """Add the missing sectors, stages and outcomes to `workspace`. Takes the
    models so the data migration can pass its own. Returns how many were added."""
    added = 0
    position = _next_position(Sector, workspace)
    for name in _missing(Sector, workspace, SECTORS):
        Sector._base_manager.create(workspace=workspace, name=name, position=position)
        position += 1
        added += 1
    missing = set(_missing(LeadStatus, workspace, [name for name, _, _ in STAGES]))
    for order, (name, color, final) in enumerate(STAGES, start=1):
        if name in missing:
            LeadStatus._base_manager.create(
                workspace=workspace, name=name, color=color, sort_order=order, is_final=final,
            )
            added += 1
    position = _next_position(LeadAction, workspace)
    for name in _missing(LeadAction, workspace, OUTCOMES):
        LeadAction._base_manager.create(
            workspace=workspace, name=name, kind='', show_on_leads=False, position=position,
        )
        position += 1
        added += 1
    return added


def ensure_b2b_setup(workspace):
    """The B2B sectors, stages and call outcomes, added to `workspace` where missing."""
    from apps.lead.models import LeadAction, LeadStatus, Sector

    return fill(workspace, Sector=Sector, LeadStatus=LeadStatus, LeadAction=LeadAction)


# Organization names -----------------------------------------------------------

# Words left out when comparing names: "ABC Pvt. Ltd." is "ABC".
NAME_NOISE = {'pvt', 'private', 'ltd', 'limited', 'the', 'co', 'company', 'inc'}
# A name inside another counts only from this length: "IT" is in too many.
MIN_INSIDE = 4


def name_key(name):
    """The name as compared: lower case, & as 'and', no punctuation, no Pvt/Ltd/The…"""
    text = (name or '').lower().replace('&', ' and ')
    text = ''.join(ch for ch in text if not unicodedata.category(ch).startswith(('P', 'S')))
    return ' '.join(word for word in text.split() if word not in NAME_NOISE)


def names_alike(a, b):
    """Two name keys: the same, or the shorter (MIN_INSIDE or longer) inside the other."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= MIN_INSIDE and short in long


def name_matches(name, *, exclude=None, limit=5):
    """Leads (not deleted) with a name like `name`, newest first, at most `limit`."""
    from apps.lead.models import Lead

    key = name_key(name)
    if not key:
        return Lead.objects.none()
    leads = Lead.objects.filter(is_deleted=False).exclude(full_name='')
    if exclude:
        leads = leads.exclude(pk=exclude)
    found = []
    for pk, full_name in leads.order_by('-created_at', '-id').values_list('pk', 'full_name'):
        if names_alike(key, name_key(full_name)):
            found.append(pk)
            if len(found) == limit:
                break
    return Lead.objects.filter(pk__in=found).order_by('-created_at', '-id')
