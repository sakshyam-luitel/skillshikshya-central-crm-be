"""Find leads (or students) by phone number, whatever way the number was typed.

"+977 980-000-0700", "9779800000700" and "9800000700" are the same number:
only digits count, a leading 977 is dropped, and the last 10 digits are
compared.
"""
import re

from django.db.models import CharField, Exists, F, Func, OuterRef, Q, Value

from apps.lead.models import Lead, LeadContact

# Shorter numbers match too many leads to be useful.
MIN_DIGITS = 7


def phone_key(raw):
    digits = re.sub(r'\D', '', raw or '')
    if len(digits) > 10 and digits.startswith('977'):
        digits = digits[3:]
    return digits[-10:]


def _digits(field):
    return Func(
        F(field), Value('[^0-9]'), Value(''), Value('g'),
        function='REGEXP_REPLACE', output_field=CharField(),
    )


def _keys(phones):
    keys = {phone_key(p) for p in phones}
    return [k for k in keys if len(k) >= MIN_DIGITS]


def _ends_with(keys, *names):
    match = Q()
    for key in keys:
        for name in names:
            match |= Q(**{f'{name}__endswith': key})
    return match


def with_phone(queryset, *phones):
    """Rows of `queryset` (leads or students) whose phone or second phone matches any of the numbers."""
    keys = _keys(phones)
    if not keys:
        return queryset.none()
    return queryset.annotate(
        phone_digits=_digits('phone'), secondary_digits=_digits('secondary_phone'),
    ).filter(_ends_with(keys, 'phone_digits', 'secondary_digits'))


def phone_matches(*phones, exclude=None):
    """Leads (not deleted) whose phone, second phone or a contact person's phone matches any of the numbers."""
    keys = _keys(phones)
    if not keys:
        return Lead.objects.none()
    contacts = LeadContact._base_manager.filter(lead=OuterRef('pk')).annotate(
        phone_digits=_digits('phone'),
    ).filter(_ends_with(keys, 'phone_digits'))
    leads = Lead.objects.filter(is_deleted=False).annotate(
        phone_digits=_digits('phone'), secondary_digits=_digits('secondary_phone'),
    ).filter(_ends_with(keys, 'phone_digits', 'secondary_digits') | Exists(contacts))
    if exclude:
        leads = leads.exclude(pk=exclude)
    return leads.order_by('-created_at')
