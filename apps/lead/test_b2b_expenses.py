"""B2B part 3: expenses (on an organization, a training, a visit or none) and
the money summary (cash in and out, what is still owed)."""
from datetime import date
from decimal import Decimal

from django.utils import timezone

from apps.lead.models import Expense, Lead, LeadChange, MentorCost, PaymentAccount, Training, TrainingPayment
from apps.lead.test_b2b_visits_trainings import MENTOR_RIGHTS, TRAINING_RIGHTS, PartTwoBase
from apps.workspace.context import use_workspace

EXPENSE_RIGHTS = ('view_expense', 'add_expense', 'change_expense', 'delete_expense')
CATEGORIES = ['sponsorship', 'travel', 'fuel', 'food', 'stay', 'software', 'marketing', 'other']


class ExpenseBase(PartTwoBase):
    def setUp(self):
        super().setUp()
        self.spender = self.user('Spender', *TRAINING_RIGHTS, 'view_payment', *MENTOR_RIGHTS, *EXPENSE_RIGHTS)

    def expense(self, **fields):
        fields.setdefault('date', date(2026, 7, 10))
        fields.setdefault('title', 'Bus to Ilam')
        fields.setdefault('amount', Decimal('2800'))
        if fields.get('status', 'paid') == 'paid':
            fields.setdefault('paid_on', fields['date'])
        with use_workspace(self.ws.id):
            return Expense.objects.create(**fields)

    def post(self, **body):
        body.setdefault('date', '2026-07-10')
        body.setdefault('title', 'Bus to Ilam')
        body.setdefault('amount', '2800')
        return self.client.post('/api/expenses/', body, format='json')


class ExpenseRightsTests(ExpenseBase):
    def test_reading_and_writing_need_the_expense_rights(self):
        self.expense()
        self.sign_in(self.user('Nobody', 'view_lead', 'view_training'))
        self.assertEqual(self.client.get('/api/expenses/').status_code, 403)
        self.assertEqual(self.client.get('/api/expenses/summary/').status_code, 403)
        reader = self.user('Reader', 'view_expense')
        self.sign_in(reader)
        self.assertEqual(self.get('/api/expenses/')['count'], 1)
        self.assertEqual(self.post().status_code, 403)

    def test_the_rights_migration_follows_the_training_rights(self):
        import importlib

        grants = importlib.import_module('apps.lead.migrations.0075_b2b_expense_rights').GRANTS
        self.assertEqual(grants, {
            'add_expense': 'add_training', 'change_expense': 'change_training',
            'delete_expense': 'delete_training', 'view_expense': 'view_training',
        })


class ExpenseCrudTests(ExpenseBase):
    def test_add_one_on_an_organization(self):
        self.sign_in(self.spender)
        made = self.post(lead=self.org.pk, category='sponsorship', title='  KUHS IT Meet 2026 ', vendor=' KUHS ')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(set(made.data), {
            'id', 'date', 'category', 'category_label', 'title', 'amount', 'lead', 'lead_name', 'training',
            'training_title', 'visit', 'visit_date', 'vendor', 'spent_by', 'spent_by_name', 'status', 'paid_on',
            'account', 'account_name', 'note', 'created_by_name', 'created_at',
        })
        self.assertEqual(
            (made.data['title'], made.data['vendor'], made.data['category_label'], made.data['lead_name']),
            ('KUHS IT Meet 2026', 'KUHS', 'Sponsorship', 'Kathmandu Model College'),
        )
        # Paid by default, on the expense's date.
        self.assertEqual((made.data['status'], made.data['paid_on']), ('paid', '2026-07-10'))
        self.assertEqual(made.data['created_by_name'], 'Spender')
        self.assertEqual(Expense._base_manager.get(pk=made.data['id']).workspace, self.ws)

    def test_one_with_no_organization(self):
        self.sign_in(self.spender)
        made = self.post(category='software', title='CapCut IDs x9, batch 6', amount='3150', vendor='Gurkha Tools',
                         status='to_pay', paid_on='2026-07-11')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual((made.data['lead'], made.data['status'], made.data['paid_on']), (None, 'to_pay', None))
        self.assertFalse(LeadChange._base_manager.filter(field=LeadChange.Field.EXPENSE).exists())
        paid = self.client.patch(f'/api/expenses/{made.data["id"]}/', {'status': 'paid'}, format='json')
        self.assertEqual((paid.data['status'], paid.data['paid_on']), ('paid', '2026-07-10'))
        again = self.client.patch(f'/api/expenses/{made.data["id"]}/', {'status': 'to_pay'}, format='json')
        self.assertEqual(again.data['paid_on'], None)

    def test_the_organization_comes_from_the_training_or_the_visit(self):
        t = self.training(amount=Decimal('80000'))
        v = self.visit(training=t)
        self.sign_in(self.spender)
        made = self.post(training=t.pk, category='food')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual((made.data['lead'], made.data['training_title']), (self.org.pk, 'Advance MS Office'))
        made = self.post(visit=v.pk, category='fuel', spent_by=self.karisha.pk)
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(
            (made.data['lead'], made.data['visit_date'], made.data['spent_by_name']),
            (self.org.pk, '2026-07-06', 'Karisha'),
        )

    def test_the_organization_training_and_visit_must_agree(self):
        other = self.org_with('Cosmos College')
        t = self.training(lead=other)
        v = self.visit(lead=other)
        self.sign_in(self.spender)
        self.assertEqual(self.post(lead=self.org.pk, training=t.pk).data['training'],
                         ['This training is not of this organization.'])
        self.assertEqual(self.post(lead=self.org.pk, visit=v.pk).data['visit'],
                         ['This visit is not of this organization.'])
        mine = self.training()
        self.assertEqual(self.post(training=mine.pk, visit=v.pk).data['visit'],
                         ['This visit is not of this organization.'])
        made = self.post(lead=self.org.pk)
        moved = self.client.patch(f'/api/expenses/{made.data["id"]}/', {'training': t.pk}, format='json')
        self.assertEqual(moved.status_code, 400)

    def test_what_is_refused(self):
        self.sign_in(self.spender)
        self.assertEqual(self.post(title='  ').data['title'], ['Enter what it was for.'])
        self.assertEqual(self.post(amount='0').data['amount'], ['Enter the amount.'])
        self.assertIn('category', self.post(category='party').data)
        outsider = self.user('Outsider', workspaces=[self.b2c])
        self.assertEqual(self.post(spent_by=outsider.pk).data['spent_by'], ['Outsider cannot open this workspace.'])
        self.assertEqual(self.client.put('/api/expenses/1/', {}, format='json').status_code, 405)

    def test_edit_and_remove(self):
        e = self.expense(lead=self.org)
        self.sign_in(self.spender)
        edited = self.client.patch(f'/api/expenses/{e.pk}/', {'amount': '3000', 'note': 'Return ticket'}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual((edited.data['amount'], edited.data['note']), ('3000.00', 'Return ticket'))
        self.assertEqual(self.client.delete(f'/api/expenses/{e.pk}/').status_code, 204)
        self.assertFalse(Expense._base_manager.filter(pk=e.pk).exists())


class ExpenseListTests(ExpenseBase):
    def setUp(self):
        super().setUp()
        self.cosmos = self.org_with('Cosmos College')
        self.t = self.training()
        self.bus = self.expense(lead=self.org, training=self.t, category='travel', vendor='Sajha')
        self.lunch = self.expense(lead=self.org, training=self.t, category='food', title='Lunch', amount=Decimal('1200'),
                                  status='to_pay')
        self.hackathon = self.expense(lead=self.cosmos, category='sponsorship', title='EKALYA (Hackathon)',
                                      amount=Decimal('15000'), date=date(2026, 6, 5))
        self.capcut = self.expense(category='software', title='CapCut IDs', amount=Decimal('3150'),
                                   vendor='Gurkha Tools', date=date(2026, 7, 2), status='to_pay')
        self.sign_in(self.spender)

    def ids(self, params):
        return [r['id'] for r in self.get('/api/expenses/', params)['results']]

    def test_filters(self):
        self.assertEqual(self.ids({}), [self.lunch.pk, self.bus.pk, self.capcut.pk, self.hackathon.pk])
        self.assertEqual(self.ids({'month': '2026-06'}), [self.hackathon.pk])
        self.assertEqual(self.ids({'month': '2026-13'}), [])
        self.assertEqual(self.ids({'from_date': '2026-07-01', 'to_date': '2026-07-05'}), [self.capcut.pk])
        self.assertEqual(self.ids({'category': 'software'}), [self.capcut.pk])
        self.assertEqual(self.ids({'status': 'to_pay'}), [self.lunch.pk, self.capcut.pk])
        self.assertEqual(self.ids({'lead': self.cosmos.pk}), [self.hackathon.pk])
        self.assertEqual(self.ids({'training': self.t.pk}), [self.lunch.pk, self.bus.pk])
        self.assertEqual(self.ids({'search': 'gurkha'}), [self.capcut.pk])
        self.assertEqual(self.ids({'search': 'cosmos'}), [self.hackathon.pk])

    def test_summary_counts_both_statuses_by_category(self):
        summary = self.get('/api/expenses/summary/', {'month': '2026-07', 'status': 'to_pay'})
        self.assertEqual(
            {k: summary[k] for k in ('count', 'total', 'paid', 'to_pay')},
            {'count': 3, 'total': '7150.00', 'paid': '2800.00', 'to_pay': '4350.00'},
        )
        self.assertEqual(list(summary['by_category']), CATEGORIES)
        self.assertEqual(
            {k: v for k, v in summary['by_category'].items() if v != '0.00'},
            {'travel': '2800.00', 'food': '1200.00', 'software': '3150.00'},
        )

    def test_an_organization_in_the_recycle_bin_takes_its_expenses_away(self):
        Lead._base_manager.filter(pk=self.cosmos.pk).update(is_deleted=True)
        self.assertNotIn(self.hackathon.pk, self.ids({}))
        self.assertIn(self.capcut.pk, self.ids({}))

    def test_expenses_belong_to_their_workspace(self):
        with use_workspace(self.b2c.id):
            Expense.objects.create(date=date(2026, 7, 1), title='B2C rent', amount=Decimal('100'), paid_on=date(2026, 7, 1))
        self.assertEqual(len(self.ids({})), 4)
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin, 'b2c')
        self.assertEqual([r['title'] for r in self.get('/api/expenses/')['results']], ['B2C rent'])
        # A training of another workspace isn't found.
        refused = self.client.post('/api/expenses/', {
            'date': '2026-07-01', 'title': 'X', 'amount': '10', 'training': self.t.pk,
        }, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('training', refused.data)

    def test_training_and_visit_rows_show_their_expenses(self):
        visit = self.visit(training=self.t)
        self.expense(visit=visit, lead=self.org, category='fuel', title='Fuel', amount=Decimal('583'))
        self.sign_in(self.user('Visits', 'view_lead', 'view_visit'))
        row = self.get(f'/api/visits/{visit.pk}/')
        self.assertEqual(row['expense_total'], '583.00')
        self.assertEqual(self.get('/api/visits/')['results'][0]['expense_total'], '583.00')


class TrainingMarginTests(ExpenseBase):
    def test_the_margin_takes_off_mentors_and_expenses(self):
        t = self.training(amount=Decimal('60000'), vat=Training.Vat.INCLUDED)
        nitesh = self.mentor('Nitesh')
        MentorCost._base_manager.create(training=t, mentor=nitesh, amount=Decimal('17500'), status='paid')
        self.expense(lead=self.org, training=t, category='travel')
        self.expense(lead=self.org, training=t, category='food', amount=Decimal('1200'), status='to_pay')
        self.sign_in(self.spender)
        data = self.get(f'/api/trainings/{t.pk}/')
        self.assertEqual(
            (data['taxable'], data['mentor_cost'], data['expenses'], data['expenses_to_pay'], data['margin']),
            ('53097.35', '17500.00', '4000.00', '1200.00', '31597.35'),
        )
        summary = self.get('/api/trainings/summary/')
        self.assertEqual((summary['expenses'], summary['expenses_to_pay'], summary['margin']),
                         ('4000.00', '1200.00', '31597.35'))

    def test_with_no_expenses_the_margin_is_as_before(self):
        t = self.training(amount=Decimal('25000'), vat=Training.Vat.NONE)
        self.sign_in(self.spender)
        data = self.get(f'/api/trainings/{t.pk}/')
        self.assertEqual((data['expenses'], data['margin']), ('0.00', '25000.00'))


class MoneySummaryTests(ExpenseBase):
    def setUp(self):
        super().setUp()
        self.t = self.training(amount=Decimal('60000'), vat=Training.Vat.INCLUDED, start_date=date(2026, 7, 8))
        TrainingPayment._base_manager.create(training=self.t, date=date(2026, 7, 15), amount=Decimal('50000'),
                                             tds=Decimal('796.46'))
        MentorCost._base_manager.create(training=self.t, mentor=self.mentor('Nitesh'), amount=Decimal('17500'),
                                        status='paid', paid_on=date(2026, 7, 20))
        # In-house: 10h x 800 is no cash; the 500 fuel is still to pay.
        MentorCost._base_manager.create(training=self.t, mentor=self.mentor('Karisha', in_house=True), in_house=True,
                                        hours=Decimal('10'), fuel=Decimal('500'))
        self.expense(lead=self.org, training=self.t, category='travel')
        self.expense(lead=self.org, training=self.t, category='food', title='Lunch', amount=Decimal('1200'),
                     status='to_pay')
        cosmos = self.org_with('Cosmos College')
        self.expense(lead=cosmos, category='sponsorship', title='EKALYA', amount=Decimal('15000'), date=date(2026, 6, 5))
        self.expense(category='software', title='CapCut IDs', amount=Decimal('3150'), date=date(2026, 7, 2),
                     status='to_pay')
        # Cancelled: left out of what is owed and sold.
        self.training(title='Off', amount=Decimal('9000'), status=Training.Status.CANCELLED, start_date=date(2026, 7, 9))
        self.sign_in(self.spender)

    def test_a_month(self):
        data = self.get('/api/money/summary/', {'month': '2026-07'})
        self.assertEqual(
            {k: data[k] for k in (
                'received', 'tds', 'mentor_paid', 'expenses_paid', 'net', 'owed_to_us', 'mentors_to_pay',
                'expenses_to_pay',
            )},
            {
                'received': '50000.00', 'tds': '796.46', 'mentor_paid': '17500.00', 'expenses_paid': '2800.00',
                'net': '29700.00', 'owed_to_us': '9203.54', 'mentors_to_pay': '500.00', 'expenses_to_pay': '4350.00',
            },
        )
        self.assertEqual(list(data['expenses_by_category']), CATEGORIES)
        self.assertEqual(
            {k: v for k, v in data['expenses_by_category'].items() if v != '0.00'},
            {'travel': '2800.00', 'food': '1200.00', 'software': '3150.00'},
        )
        # 53097.35 - (17500 + 8000 + 500) - 4000.
        self.assertEqual(data['trainings'], {'count': 1, 'total': '60000.00', 'margin': '23097.35'})
        months = data['months']
        self.assertEqual(len(months), 12)
        self.assertEqual((months[0]['month'], months[-1]['month']), ('2025-08', '2026-07'))
        self.assertEqual(months[-1], {'month': '2026-07', 'received': '50000.00', 'spent': '20300.00'})
        self.assertEqual(months[-2], {'month': '2026-06', 'received': '0.00', 'spent': '15000.00'})

    def test_all_time_and_a_range(self):
        data = self.get('/api/money/summary/')
        self.assertEqual((data['received'], data['expenses_paid'], data['net']), ('50000.00', '17800.00', '14700.00'))
        self.assertEqual(data['expenses_by_category']['sponsorship'], '15000.00')
        self.assertEqual(data['trainings']['count'], 1)
        self.assertEqual(data['months'][-1]['month'], f'{timezone.localdate():%Y-%m}')
        june = self.get('/api/money/summary/', {'from_date': '2026-06-01', 'to_date': '2026-06-30'})
        self.assertEqual((june['received'], june['expenses_paid'], june['net']), ('0.00', '15000.00', '-15000.00'))
        self.assertEqual(june['trainings']['count'], 0)
        # What is owed doesn't follow the period.
        self.assertEqual((june['owed_to_us'], june['expenses_to_pay']), ('9203.54', '4350.00'))
        self.assertEqual(june['months'][-1]['month'], '2026-06')

    def test_bad_periods_and_rights(self):
        self.assertEqual(self.client.get('/api/money/summary/', {'month': '2026-13'}).status_code, 400)
        self.assertEqual(self.client.get('/api/money/summary/', {'from_date': 'soon'}).status_code, 400)
        self.assertEqual(
            self.client.get('/api/money/summary/', {'from_date': '2026-07-02', 'to_date': '2026-07-01'}).status_code, 400,
        )
        self.sign_in(self.user('Caller', 'view_lead', 'view_expense'))
        self.assertEqual(self.client.get('/api/money/summary/').status_code, 403)

    def test_another_workspace_is_left_out(self):
        with use_workspace(self.b2c.id):
            Expense.objects.create(date=date(2026, 7, 1), title='B2C rent', amount=Decimal('100'),
                                   paid_on=date(2026, 7, 1))
        self.assertEqual(self.get('/api/money/summary/', {'month': '2026-07'})['expenses_paid'], '2800.00')


class ExpenseHistoryTests(ExpenseBase):
    def test_added_edited_and_removed_on_the_timeline(self):
        t = self.training()
        self.sign_in(self.spender)
        made = self.post(lead=self.org.pk, training=t.pk, category='travel', vendor='Sajha')
        self.assertEqual(made.status_code, 201, made.data)
        items = [i for i in self.timeline('money') if i['id'].startswith('money-expense')]
        self.assertEqual(len(items), 1)
        self.assertEqual(
            (items[0]['title'], items[0]['detail'], items[0]['amount'], items[0]['by']),
            ('Expense added', 'Bus to Ilam', '2800.00', 'Spender'),
        )
        self.assertEqual(items[0]['after'], {
            'Date': '2026-07-10', 'Category': 'Travel', 'Title': 'Bus to Ilam', 'Amount': '2,800.00',
            'Vendor': 'Sajha', 'Status': 'Paid', 'Training': 'Advance MS Office',
        })
        self.client.patch(f'/api/expenses/{made.data["id"]}/', {'amount': '3000', 'status': 'to_pay'}, format='json')
        edited = [i for i in self.timeline('money') if i['title'] == 'Expense edited']
        self.assertEqual(len(edited), 1)
        self.assertEqual(edited[0]['detail'], 'Bus to Ilam · 3,000')
        self.assertEqual(edited[0]['before'], {'Amount': '2,800', 'Status': 'Paid', 'Paid on': '10 Jul 2026'})
        self.assertEqual(edited[0]['after'], {'Amount': '3,000', 'Status': 'To pay', 'Paid on': ''})
        self.client.delete(f'/api/expenses/{made.data["id"]}/')
        titles = [i['title'] for i in self.timeline('money')]
        self.assertIn('Expense removed', titles)
        self.assertNotIn('Expense added', titles)

    def test_the_timeline_needs_the_payment_right(self):
        self.expense(lead=self.org)
        self.sign_in(self.user('Caller', 'view_lead'))
        ids = [i['id'] for i in self.timeline()]
        self.assertFalse(any(i.startswith('money-expense') for i in ids))


class ExpenseKeepsTests(ExpenseBase):
    def test_an_account_with_expenses_stays_until_they_move(self):
        with use_workspace(self.ws.id):
            account = PaymentAccount.objects.create(name='Petty cash')
        self.expense(account=account)
        self.sign_in(self.admin)
        response = self.client.delete(f'/api/payment-accounts/{account.pk}/')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(PaymentAccount._base_manager.filter(pk=account.pk).exists())

    def test_a_lead_with_expenses_stays_in_its_workspace(self):
        from apps.lead.transfer import why_not

        self.expense(lead=self.org)
        self.assertEqual(why_not(self.org), 'A lead with expenses stays in its workspace.')
