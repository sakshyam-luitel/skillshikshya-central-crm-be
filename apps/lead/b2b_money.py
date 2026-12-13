"""The money of B2B trainings and mentor costs (apps.lead.models Training, MentorCost).

A training's `amount` is the price as agreed; `vat` says how VAT applies:

- excluded (VAT added): taxable = amount, VAT = 13% of it, total = taxable + VAT;
- included: total = amount, taxable = amount / 1.13, VAT = total - taxable;
- none: taxable = total = amount, no VAT.

TDS is held back by the organization: tds_percent of the taxable amount.
A payment's amount (in hand) and its tds both count towards the total, so
due = total - received - tds deducted (never below 0).

A mentor cost's payable is the fee (amount) plus fuel: cash going out. An
in-house mentor's time is an estimate, hours x their rate (or
IN_HOUSE_HOURLY_RATE): no cash, but part of what the training cost. The
margin is the taxable amount less what the mentors cost (VAT isn't ours).

Every sum is worked out from prefetched rows: training.payments.all() and
training.mentor_costs.all() with their mentors.
"""
from decimal import ROUND_HALF_UP, Decimal

from apps.lead.b2b import IN_HOUSE_HOURLY_RATE, VAT_PERCENT

CENT = Decimal('0.01')
ZERO = Decimal('0')
HUNDRED = Decimal('100')


def money(value):
    return (value or ZERO).quantize(CENT, rounding=ROUND_HALF_UP)


def text(value):
    """A sum as the API sends it: a string with 2 decimals."""
    return f'{money(value):.2f}'


def vat_split(amount, vat):
    """(taxable, vat, total) of a price."""
    amount = money(amount)
    if vat == 'included':
        taxable = money(amount * HUNDRED / (HUNDRED + VAT_PERCENT))
        return taxable, amount - taxable, amount
    if vat == 'none':
        return amount, ZERO, amount
    tax = money(amount * VAT_PERCENT / HUNDRED)
    return amount, tax, amount + tax


def cost_parts(cost):
    """(estimate, payable, cost) of a mentor cost."""
    payable = money((cost.amount or ZERO) + (cost.fuel or ZERO))
    estimate = ZERO
    if cost.in_house and cost.hours:
        rate = cost.mentor.hourly_rate if cost.mentor.hourly_rate is not None else IN_HOUSE_HOURLY_RATE
        estimate = money(cost.hours * rate)
    return estimate, payable, payable + estimate


def training_money(training):
    """Every computed sum of a training, as Decimals."""
    taxable, vat, total = vat_split(training.amount, training.vat)
    payments = list(training.payments.all())
    received = sum((p.amount for p in payments), ZERO)
    tds_deducted = sum((p.tds for p in payments), ZERO)
    settled = received + tds_deducted
    estimate = mentor_cost = mentor_paid = mentor_to_pay = ZERO
    for c in training.mentor_costs.all():
        est, payable, cost = cost_parts(c)
        estimate += est
        mentor_cost += cost
        if c.status == 'paid':
            mentor_paid += payable
        else:
            mentor_to_pay += payable
    return {
        'taxable': taxable,
        'vat_amount': vat,
        'total': total,
        'tds_expected': money(taxable * (training.tds_percent or ZERO) / HUNDRED),
        'received': money(received),
        'tds_deducted': money(tds_deducted),
        'settled': money(settled),
        'due': max(total - settled, ZERO),
        'mentor_cost': money(mentor_cost),
        'mentor_paid': money(mentor_paid),
        'mentor_to_pay': money(mentor_to_pay),
        'in_house_estimate': money(estimate),
        'margin': taxable - money(mentor_cost),
    }


SUMMARY_KEYS = [
    'total', 'taxable', 'vat', 'received', 'tds_deducted', 'due', 'mentor_cost', 'mentor_paid',
    'mentor_to_pay', 'in_house_estimate', 'margin',
]


def trainings_summary(trainings, statuses):
    """Totals of trainings (cancelled ones left out of the money, counted in by_status)."""
    sums = dict.fromkeys(SUMMARY_KEYS, ZERO)
    by_status = dict.fromkeys(statuses, 0)
    count = 0
    for t in trainings:
        count += 1
        by_status[t.status] = by_status.get(t.status, 0) + 1
        if t.status == 'cancelled':
            continue
        m = training_money(t)
        m['vat'] = m['vat_amount']
        for key in SUMMARY_KEYS:
            sums[key] += m[key]
    return {'count': count, **{k: text(v) for k, v in sums.items()}, 'by_status': by_status}


def costs_summary(costs):
    paid = to_pay = estimate = total = ZERO
    count = 0
    for c in costs:
        count += 1
        est, payable, cost = cost_parts(c)
        estimate += est
        total += cost
        if c.status == 'paid':
            paid += payable
        else:
            to_pay += payable
    return {'count': count, 'paid': text(paid), 'to_pay': text(to_pay), 'in_house_estimate': text(estimate), 'cost': text(total)}
