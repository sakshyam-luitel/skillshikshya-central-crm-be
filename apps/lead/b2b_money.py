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
IN_HOUSE_HOURLY_RATE): no cash, but part of what the training cost. A
training's expenses (Expense: travel, food, stay...) count whether paid or
not. The margin is the taxable amount less what the mentors cost and the
expenses (VAT isn't ours).

Every sum is worked out from prefetched rows: training.payments.all(),
training.mentor_costs.all() with their mentors, and training.expenses.all().

money_summary is the B2B money page: cash in and out over a period, and
what is still owed either way.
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
    expenses = expenses_to_pay = ZERO
    for e in training.expenses.all():
        expenses += e.amount
        if e.status != 'paid':
            expenses_to_pay += e.amount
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
        'expenses': money(expenses),
        'expenses_to_pay': money(expenses_to_pay),
        'margin': taxable - money(mentor_cost) - money(expenses),
    }


SUMMARY_KEYS = [
    'total', 'taxable', 'vat', 'received', 'tds_deducted', 'due', 'mentor_cost', 'mentor_paid',
    'mentor_to_pay', 'in_house_estimate', 'expenses', 'expenses_to_pay', 'margin',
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


def expenses_summary(expenses, categories):
    """{count, total, paid, to_pay, by_category} of expenses (every category, zeros too)."""
    total = paid = to_pay = ZERO
    by_category = dict.fromkeys(categories, ZERO)
    count = 0
    for e in expenses:
        count += 1
        total += e.amount
        by_category[e.category] = by_category.get(e.category, ZERO) + e.amount
        if e.status == 'paid':
            paid += e.amount
        else:
            to_pay += e.amount
    return {
        'count': count, 'total': text(total), 'paid': text(paid), 'to_pay': text(to_pay),
        'by_category': {k: text(v) for k, v in by_category.items()},
    }



def _month_start(day):
    return day.replace(day=1)


def _add_months(day, n):
    """The first of the month n months after day's month (n can be below 0)."""
    total = day.year * 12 + day.month - 1 + n
    return day.replace(year=total // 12, month=total % 12 + 1, day=1)


def _in(field, start, end):
    """Filter kwargs: field within [start, end] (either can be None)."""
    q = {}
    if start is not None:
        q[f'{field}__gte'] = start
    if end is not None:
        q[f'{field}__lte'] = end
    return q


def money_summary(start, end, last_month, *, trainings, payments, costs, expenses, categories):
    """The B2B money page for the days start..end (None, None: all time).

    `trainings`, `payments`, `costs` and `expenses` are the workspace's rows
    (organizations in the recycle bin left out); trainings come with what
    training_money needs. Cash in is money received; cash out is mentors paid
    (fee and fuel) and expenses paid, on the day they were paid. Owed either
    way is over all time. `months` are the 12 months up to last_month.
    """
    from django.db.models import Q
    from django.db.models.functions import Coalesce, TruncDate

    period_payments = payments.filter(**_in('date', start, end))
    received = sum((p.amount for p in period_payments), ZERO)
    tds = sum((p.tds for p in period_payments), ZERO)

    paid_costs = costs.filter(status='paid')
    paid_expenses = expenses.filter(status='paid')
    if start is not None or end is not None:
        paid_costs = paid_costs.filter(**_in('paid_on', start, end))
        paid_expenses = paid_expenses.filter(**_in('paid_on', start, end))
    mentor_paid = sum((cost_parts(c)[1] for c in paid_costs), ZERO)
    expenses_paid = sum((e.amount for e in paid_expenses), ZERO)

    by_category = dict.fromkeys(categories, ZERO)
    for e in expenses.filter(**_in('date', start, end)):
        by_category[e.category] = by_category.get(e.category, ZERO) + e.amount

    live = trainings.exclude(status='cancelled')
    owed_to_us = sum((training_money(t)['due'] for t in live), ZERO)
    mentors_to_pay = sum((cost_parts(c)[1] for c in costs.filter(status='to_pay')), ZERO)
    expenses_to_pay = sum((e.amount for e in expenses.filter(status='to_pay')), ZERO)

    sold = live.annotate(sold_on=Coalesce('start_date', TruncDate('created_at'))).filter(**_in('sold_on', start, end))
    sold_count, sold_total, sold_margin = 0, ZERO, ZERO
    for t in sold:
        m = training_money(t)
        sold_count += 1
        sold_total += m['total']
        sold_margin += m['margin']

    first = _add_months(last_month, -11)
    after = _add_months(last_month, 1)
    months = {_add_months(first, i): {'received': ZERO, 'spent': ZERO} for i in range(12)}
    for p in payments.filter(date__gte=first, date__lt=after):
        months[_month_start(p.date)]['received'] += p.amount
    for c in costs.filter(status='paid', paid_on__gte=first, paid_on__lt=after):
        months[_month_start(c.paid_on)]['spent'] += cost_parts(c)[1]
    for e in expenses.filter(Q(status='paid'), paid_on__gte=first, paid_on__lt=after):
        months[_month_start(e.paid_on)]['spent'] += e.amount

    return {
        'received': text(received),
        'tds': text(tds),
        'mentor_paid': text(mentor_paid),
        'expenses_paid': text(expenses_paid),
        'net': text(received - mentor_paid - expenses_paid),
        'expenses_by_category': {k: text(v) for k, v in by_category.items()},
        'owed_to_us': text(owed_to_us),
        'mentors_to_pay': text(mentors_to_pay),
        'expenses_to_pay': text(expenses_to_pay),
        'trainings': {'count': sold_count, 'total': text(sold_total), 'margin': text(sold_margin)},
        'months': [
            {'month': f'{m:%Y-%m}', 'received': text(v['received']), 'spent': text(v['spent'])}
            for m, v in sorted(months.items())
        ],
    }
