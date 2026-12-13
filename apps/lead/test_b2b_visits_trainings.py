"""B2B part 2: mentors, visits, trainings (VAT and TDS), money received and mentor costs,
all hanging off the organization (the lead)."""
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from apps.lead import b2b_money
from apps.lead.models import (
    Lead, LeadChange, Mentor, MentorCost, PaymentAccount, Training, TrainingPayment, Visit,
)
from apps.lead.test_b2b_organizations import B2BBase
from apps.workspace.context import use_workspace

MENTOR_RIGHTS = ('view_mentor', 'add_mentor', 'change_mentor', 'delete_mentor')
VISIT_RIGHTS = ('view_lead', 'view_visit', 'add_visit', 'change_visit', 'delete_visit')
TRAINING_RIGHTS = ('view_lead', 'view_training', 'add_training', 'change_training', 'delete_training')


class PartTwoBase(B2BBase):
    def setUp(self):
        super().setUp()
        self.karisha = self.user('Karisha', *VISIT_RIGHTS)
        self.umanga = self.user('Umanga', *VISIT_RIGHTS)
        self.money = self.user('Money', *TRAINING_RIGHTS, 'view_payment', *MENTOR_RIGHTS)

    def mentor(self, name, **fields):
        with use_workspace(self.ws.id):
            return Mentor.objects.create(name=name, **fields)

    def training(self, lead=None, **fields):
        fields.setdefault('title', 'Advance MS Office')
        with use_workspace(self.ws.id):
            return Training.objects.create(lead=lead or self.org, **fields)

    def visit(self, lead=None, **fields):
        fields.setdefault('date', date(2026, 7, 6))
        with use_workspace(self.ws.id):
            return Visit.objects.create(lead=lead or self.org, **fields)

    def get(self, url, params=None):
        response = self.client.get(url, params or {})
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        return response.data

    def timeline(self, kind=None):
        return self.get(f'/api/leads/{self.org.pk}/timeline/', {'kind': kind} if kind else {})['results']


class MoneyMathTests(PartTwoBase):
    def test_vat_included_excluded_and_none(self):
        self.assertEqual(b2b_money.vat_split(Decimal('60000'), 'included'),
                         (Decimal('53097.35'), Decimal('6902.65'), Decimal('60000.00')))
        self.assertEqual(b2b_money.vat_split(Decimal('5000'), 'excluded'),
                         (Decimal('5000.00'), Decimal('650.00'), Decimal('5650.00')))
        self.assertEqual(b2b_money.vat_split(Decimal('25000'), 'none'),
                         (Decimal('25000.00'), Decimal('0'), Decimal('25000.00')))

    def test_a_training_shows_its_money(self):
        t = self.training(amount=Decimal('60000'), vat=Training.Vat.INCLUDED)
        TrainingPayment._base_manager.create(training=t, date=date(2026, 1, 10), amount=Decimal('50000'), tds=Decimal('796.46'))
        rate = self.mentor('Nitesh')
        in_house = self.mentor('Karisha Sijapati', in_house=True)
        own_rate = self.mentor('Somraj', in_house=True, hourly_rate=Decimal('1000'))
        MentorCost._base_manager.create(training=t, mentor=rate, amount=Decimal('17500'), fuel=Decimal('500'), status='paid')
        MentorCost._base_manager.create(training=t, mentor=in_house, in_house=True, hours=Decimal('18'), fuel=Decimal('583'))
        MentorCost._base_manager.create(training=t, mentor=own_rate, in_house=True, hours=Decimal('2'))
        self.sign_in(self.money)
        data = self.get(f'/api/trainings/{t.pk}/')
        self.assertEqual(
            {k: data[k] for k in (
                'taxable', 'vat_amount', 'total', 'tds_expected', 'received', 'tds_deducted', 'settled', 'due',
                'mentor_cost', 'mentor_paid', 'mentor_to_pay', 'in_house_estimate', 'margin',
            )},
            {
                'taxable': '53097.35', 'vat_amount': '6902.65', 'total': '60000.00', 'tds_expected': '796.46',
                'received': '50000.00', 'tds_deducted': '796.46', 'settled': '50796.46', 'due': '9203.54',
                # 18000 paid; in-house 18h x 800 = 14400 + 583 fuel; 2h x 1000 = 2000.
                'mentor_cost': '34983.00', 'mentor_paid': '18000.00', 'mentor_to_pay': '583.00',
                'in_house_estimate': '16400.00', 'margin': '18114.35',
            },
        )
        self.assertEqual((data['payments_count'], data['visits_count']), (1, 0))
        self.assertEqual(data['mentor_names'], ['Nitesh', 'Karisha Sijapati', 'Somraj'])

    def test_due_never_goes_below_zero(self):
        t = self.training(amount=Decimal('1000'), vat=Training.Vat.NONE)
        TrainingPayment._base_manager.create(training=t, date=date(2026, 1, 10), amount=Decimal('1200'))
        self.sign_in(self.money)
        self.assertEqual(self.get(f'/api/trainings/{t.pk}/')['due'], '0.00')


class MentorTests(PartTwoBase):
    def test_reading_needs_the_mentor_right(self):
        self.mentor('Nitesh')
        self.sign_in(self.user('Nobody', 'view_lead'))
        self.assertEqual(self.client.get('/api/mentors/').status_code, 403)
        self.sign_in(self.user('Reader', 'view_mentor'))
        rows = self.get('/api/mentors/')['results']
        self.assertEqual([r['name'] for r in rows], ['Nitesh'])
        self.assertEqual(
            set(rows[0]),
            {'id', 'name', 'phone', 'email', 'courses', 'in_house', 'user', 'user_name', 'hourly_rate', 'notes',
             'is_active', 'created_at', 'costs_count', 'paid_total', 'to_pay_total'},
        )
        self.assertEqual(self.client.post('/api/mentors/', {'name': 'X'}, format='json').status_code, 403)

    def test_add_edit_and_totals(self):
        self.sign_in(self.money)
        made = self.client.post('/api/mentors/', {
            'name': '  Karisha ', 'in_house': True, 'user': self.karisha.pk, 'courses': 'HR',
        }, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual((made.data['name'], made.data['user_name'], made.data['hourly_rate']), ('Karisha', 'Karisha', None))
        mentor = Mentor._base_manager.get(pk=made.data['id'])
        self.assertEqual(mentor.workspace, self.ws)
        t = self.training()
        MentorCost._base_manager.create(training=t, mentor=mentor, amount=Decimal('100'), fuel=Decimal('50'), status='paid')
        MentorCost._base_manager.create(training=t, mentor=mentor, amount=Decimal('300'))
        row = self.get(f'/api/mentors/{mentor.pk}/')
        self.assertEqual((row['costs_count'], row['paid_total'], row['to_pay_total']), (2, '150.00', '300.00'))
        self.assertEqual(self.client.post('/api/mentors/', {'name': ' '}, format='json').status_code, 400)

    def test_a_mentor_with_payments_is_not_deleted(self):
        used, free = self.mentor('Used'), self.mentor('Free')
        MentorCost._base_manager.create(training=self.training(), mentor=used)
        self.sign_in(self.money)
        response = self.client.delete(f'/api/mentors/{used.pk}/')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['detail'], 'This mentor has 1 payment. Switch them off instead.')
        MentorCost._base_manager.create(training=self.training(), mentor=used)
        self.assertEqual(
            self.client.delete(f'/api/mentors/{used.pk}/').data['detail'],
            'This mentor has 2 payments. Switch them off instead.',
        )
        self.assertEqual(self.client.delete(f'/api/mentors/{free.pk}/').status_code, 204)

    def test_mentors_belong_to_their_workspace(self):
        with use_workspace(self.b2c.id):
            Mentor.objects.create(name='B2C mentor')
        self.mentor('B2B mentor')
        self.sign_in(self.money)
        self.assertEqual([r['name'] for r in self.get('/api/mentors/')['results']], ['B2B mentor'])


class VisitTests(PartTwoBase):
    def post_visit(self, **body):
        body.setdefault('lead', self.org.pk)
        body.setdefault('date', '2026-07-06')
        return self.client.post('/api/visits/', body, format='json')

    def test_add_a_visit_with_team_riders_and_contact(self):
        principal = self.contact(self.org, 'Bijay Mishra')
        self.sign_in(self.karisha)
        made = self.post_visit(
            kind='workshop', mode='physical', contact=principal.pk, notes='Accounting workshop',
            team=[self.karisha.pk, self.umanga.pk], riders=[self.karisha.pk],
        )
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(
            {k: made.data[k] for k in (
                'lead_name', 'lead_sector_name', 'kind', 'mode', 'contact_name', 'team_names', 'rider_names',
                'training', 'created_by_name',
            )},
            {
                'lead_name': 'Kathmandu Model College', 'lead_sector_name': 'College', 'kind': 'workshop',
                'mode': 'physical', 'contact_name': 'Bijay Mishra', 'team_names': ['Karisha', 'Umanga'],
                'rider_names': ['Karisha'], 'training': None, 'created_by_name': 'Karisha',
            },
        )
        row = LeadChange._base_manager.get(lead=self.org, field=LeadChange.Field.VISIT)
        self.assertEqual((row.note, row.to_value), ('6 Jul 2026 · Workshop', 'Added'))

    def test_rights(self):
        self.visit()
        self.sign_in(self.user('Caller', 'view_lead'))
        self.assertEqual(self.client.get('/api/visits/').status_code, 403)
        self.sign_in(self.user('Reader', 'view_lead', 'view_visit'))
        self.assertEqual(len(self.get('/api/visits/')['results']), 1)
        self.assertEqual(self.post_visit().status_code, 403)

    def test_contact_training_and_people_are_checked(self):
        other = self.org_with('Other College')
        stranger = self.contact(other, 'Not ours')
        their_training = self.training(lead=other)
        gone = self.user('Gone')
        gone.is_active = False
        gone.save()
        outsider = self.user('Outsider', workspaces=[self.b2c])
        self.sign_in(self.karisha)
        self.assertIn('contact', self.post_visit(contact=stranger.pk).data)
        self.assertIn('training', self.post_visit(training=their_training.pk).data)
        self.assertEqual(self.post_visit(team=[gone.pk]).data['team'], ['Gone is not an active user.'])
        self.assertEqual(self.post_visit(riders=[outsider.pk]).data['riders'], ['Outsider cannot open this workspace.'])
        ours = self.training()
        self.assertEqual(self.post_visit(training=ours.pk, kind='training').status_code, 201)

    def test_organizations_in_the_recycle_bin(self):
        binned = self.org_with('Binned College', is_deleted=True)
        self.visit(lead=binned)
        self.sign_in(self.karisha)
        self.assertEqual(self.post_visit(lead=binned.pk).status_code, 400)
        self.assertEqual(self.get('/api/visits/')['count'], 0)

    def test_the_organization_stays_on_edit(self):
        v = self.visit()
        other = self.org_with('Other College')
        self.sign_in(self.karisha)
        response = self.client.patch(f'/api/visits/{v.pk}/', {'lead': other.pk, 'notes': 'x'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['lead'], self.org.pk)

    def test_filters_and_summary(self):
        a = self.visit(date=date(2026, 7, 6), kind='meeting')
        a.team.set([self.karisha, self.umanga])
        a.riders.set([self.karisha])
        b = self.visit(date=date(2026, 7, 20), kind='mou', mode='online')
        b.team.set([self.karisha])
        bank = self.org_with('Nabil Bank', sector=self.bank)
        self.visit(lead=bank, date=date(2026, 6, 30), kind='meeting')
        self.sign_in(self.karisha)
        ids = lambda params: [r['id'] for r in self.get('/api/visits/', params)['results']]  # noqa: E731
        self.assertEqual(ids({'month': '2026-07'}), [b.pk, a.pk])
        self.assertEqual(ids({'month': '2026-13'}), [])
        self.assertEqual(ids({'team': self.umanga.pk}), [a.pk])
        self.assertEqual(ids({'sector': self.bank.pk}), [Visit._base_manager.get(lead=bank).pk])
        self.assertEqual(ids({'date__gte': '2026-07-07', 'date__lte': '2026-07-31'}), [b.pk])
        self.assertEqual(ids({'kind': 'mou'}), [b.pk])
        summary = self.get('/api/visits/summary/', {'month': '2026-07'})
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['by_kind'], {'meeting': 1, 'workshop': 0, 'training': 0, 'mou': 1, 'stall': 0, 'other': 0})
        self.assertEqual(summary['by_mode'], {'physical': 1, 'online': 1, 'our_office': 0})
        self.assertEqual(summary['by_team'], [
            {'user': self.karisha.pk, 'name': 'Karisha', 'count': 2},
            {'user': self.umanga.pk, 'name': 'Umanga', 'count': 1},
        ])
        self.assertEqual(summary['rides'], [{'user': self.karisha.pk, 'name': 'Karisha', 'count': 1}])

    def test_history_and_timeline(self):
        self.sign_in(self.user('Boss', *VISIT_RIGHTS))
        made = self.post_visit(kind='meeting', met='Sujan Sir', team=[self.karisha.pk], notes='Proposal')
        self.assertEqual(made.status_code, 201, made.data)
        visit_id = made.data['id']
        edited = self.client.patch(f'/api/visits/{visit_id}/', {'kind': 'mou', 'team': [self.karisha.pk, self.umanga.pk]}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.data['team_names'], ['Karisha', 'Umanga'])
        items = self.timeline('visit')
        self.assertEqual([i['title'] for i in items], ['Visit edited', 'MOU'])
        self.assertEqual(items[0]['before'], {'Kind': 'Meeting', 'Team': 'Karisha'})
        self.assertEqual(items[0]['after'], {'Kind': 'MOU', 'Team': 'Karisha, Umanga'})
        self.assertEqual(items[1]['after'], {
            'Date': '2026-07-06', 'Kind': 'MOU', 'Mode': 'Physical', 'Met': 'Sujan Sir',
            'Team': 'Karisha, Umanga', 'Ride': '', 'Training': '',
        })
        self.assertEqual((items[1]['detail'], items[1]['by']), ('Proposal', 'Boss'))
        self.assertEqual(self.client.delete(f'/api/visits/{visit_id}/').status_code, 204)
        self.assertEqual([i['title'] for i in self.timeline('visit')], ['Visit removed', 'Visit edited'])

    def test_a_visit_counts_as_activity_on_the_lead_list(self):
        self.visit(date=date(2026, 7, 6))
        self.sign_in(self.user('Lister', 'view_lead', *VISIT_RIGHTS))
        self.post_visit(date='2026-07-20')
        row = next(r for r in self.get('/api/leads/')['results'] if r['id'] == self.org.pk)
        self.assertEqual((row['visits_count'], row['last_visit_at'], row['last_activity_type']), (2, '2026-07-20', 'visit'))
        self.assertIsNone(row['last_activity_detail'])

    def test_visits_belong_to_their_workspace(self):
        self.visit()
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin, 'b2c')
        self.assertEqual(self.get('/api/visits/')['count'], 0)
        self.assertEqual(self.post_visit().status_code, 400)


class TrainingTests(PartTwoBase):
    def post_training(self, **body):
        body.setdefault('lead', self.org.pk)
        body.setdefault('title', 'Python Django')
        return self.client.post('/api/trainings/', body, format='json')

    def test_add_a_training(self):
        principal = self.contact(self.org, 'Shrijan')
        self.sign_in(self.money)
        made = self.post_training(
            hours='30', amount='63000', vat='none', contact=principal.pk, owner=self.money.pk,
            start_date='2026-01-12', end_date='2026-02-18',
        )
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(
            {k: made.data[k] for k in ('lead_name', 'status', 'tds_percent', 'contact_name', 'owner_name', 'total', 'tds_expected')},
            {'lead_name': 'Kathmandu Model College', 'status': 'confirmed', 'tds_percent': '1.50',
             'contact_name': 'Shrijan', 'owner_name': 'Money', 'total': '63000.00', 'tds_expected': '945.00'},
        )
        self.assertEqual(self.post_training(start_date='2026-02-01', end_date='2026-01-01').status_code, 400)
        self.assertEqual(self.post_training(title='  ').status_code, 400)
        self.assertEqual(self.post_training(amount='-1').status_code, 400)

    def test_rights(self):
        t = self.training()
        self.sign_in(self.user('Caller', 'view_lead', 'view_visit'))
        self.assertEqual(self.client.get('/api/trainings/').status_code, 403)
        self.assertEqual(self.client.get(f'/api/trainings/{t.pk}/payments/').status_code, 403)
        self.assertEqual(self.client.get('/api/mentor-costs/').status_code, 403)
        reader = self.user('Reader', 'view_lead', 'view_training')
        self.sign_in(reader)
        self.assertEqual(self.get('/api/trainings/')['count'], 1)
        self.assertEqual(
            self.client.post(f'/api/trainings/{t.pk}/payments/', {'date': '2026-01-01', 'amount': '10'}, format='json').status_code,
            403,
        )
        self.assertEqual(self.post_training().status_code, 403)

    def test_payments_received(self):
        t = self.training(amount=Decimal('60000'), vat=Training.Vat.INCLUDED)
        with use_workspace(self.ws.id):
            bank = PaymentAccount.objects.create(name='NIC Asia')
        self.sign_in(self.money)
        url = f'/api/trainings/{t.pk}/payments/'
        made = self.client.post(url, {'date': '2026-01-04', 'amount': '59203.54', 'tds': '796.46', 'account': bank.pk, 'reference': ' chq 12 '}, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual((made.data['account_name'], made.data['reference'], made.data['created_by_name']), ('NIC Asia', 'chq 12', 'Money'))
        self.assertEqual(self.client.post(url, {'date': '2026-01-04', 'amount': '0'}, format='json').status_code, 400)
        rows = self.get(url)
        self.assertEqual([r['amount'] for r in rows], ['59203.54'])
        self.assertEqual(self.get(f'/api/trainings/{t.pk}/')['due'], '0.00')
        # The account now holds a payment.
        self.sign_in(self.admin)
        self.assertEqual(self.client.delete(f'/api/payment-accounts/{bank.pk}/').status_code, 400)

    def test_a_training_with_payments_is_not_deleted(self):
        t = self.training()
        TrainingPayment._base_manager.create(training=t, date=date(2026, 1, 1), amount=Decimal('10'))
        self.sign_in(self.money)
        response = self.client.delete(f'/api/trainings/{t.pk}/')
        self.assertEqual(response.data['detail'], 'This training has payments. Remove them first.')
        free = self.training(title='Free')
        self.assertEqual(self.client.delete(f'/api/trainings/{free.pk}/').status_code, 204)

    def test_filters_and_summary(self):
        done = self.training(title='Done', amount=Decimal('60000'), vat='included', status='completed', end_date=date(2026, 1, 4))
        TrainingPayment._base_manager.create(training=done, date=date(2026, 1, 4), amount=Decimal('59203.54'), tds=Decimal('796.46'))
        running = self.training(title='Running', amount=Decimal('5000'), status='running', start_date=date(2026, 7, 1))
        self.training(title='Off', amount=Decimal('99999'), status='cancelled', end_date=date(2026, 7, 2))
        MentorCost._base_manager.create(training=running, mentor=self.mentor('M'), amount=Decimal('1000'))
        self.sign_in(self.money)
        ids = lambda params: [r['title'] for r in self.get('/api/trainings/', params)['results']]  # noqa: E731
        self.assertEqual(ids({'status__in': 'completed,running'}), ['Running', 'Done'])
        self.assertEqual(ids({'date__gte': '2026-07-01', 'ordering': 'on_date'}), ['Running', 'Off'])
        self.assertEqual(ids({'date__lte': '2026-06-30'}), ['Done'])
        summary = self.get('/api/trainings/summary/')
        self.assertEqual(summary, {
            'count': 3, 'total': '65650.00', 'taxable': '58097.35', 'vat': '7552.65', 'received': '59203.54',
            'tds_deducted': '796.46', 'due': '5650.00', 'mentor_cost': '1000.00', 'mentor_paid': '0.00',
            'mentor_to_pay': '1000.00', 'in_house_estimate': '0.00', 'expenses': '0.00', 'expenses_to_pay': '0.00',
            'margin': '57097.35',
            'by_status': {'proposed': 0, 'confirmed': 0, 'running': 1, 'completed': 1, 'cancelled': 1},
        })

    def test_history_and_timeline(self):
        self.sign_in(self.money)
        made = self.post_training(amount='25000')
        tid = made.data['id']
        self.assertEqual(self.client.patch(f'/api/trainings/{tid}/', {'status': 'completed'}, format='json').status_code, 200)
        pay = self.client.post(f'/api/trainings/{tid}/payments/', {'date': '2026-02-11', 'amount': '25000'}, format='json')
        self.assertEqual(pay.status_code, 201, pay.data)
        self.assertEqual(self.client.delete(f'/api/trainings/{tid}/payments/{pay.data["id"]}/').status_code, 204)
        items = self.timeline('training')
        self.assertEqual([i['title'] for i in items], ['Training edited', 'Training added'])
        self.assertEqual((items[0]['before'], items[0]['after'], items[0]['detail']),
                         ({'Status': 'Confirmed'}, {'Status': 'Completed'}, 'Python Django'))
        self.assertEqual(items[1]['detail'], 'Python Django')
        self.assertEqual([i['title'] for i in self.timeline('money')], ['Payment removed'])
        self.assertEqual(self.timeline('money')[0]['detail'], 'Python Django · 25,000')

    def test_a_payment_shows_as_money_on_the_timeline(self):
        t = self.training(title='Gen AI')
        TrainingPayment._base_manager.create(training=t, date=date(2026, 3, 20), amount=Decimal('36000'), tds=Decimal('477.88'))
        self.sign_in(self.money)
        items = self.timeline('money')
        self.assertEqual([(i['title'], i['amount'], i['detail']) for i in items],
                         [('Payment received', '36000.00', 'Gen AI · TDS 477.88')])
        # Without the payment right, money stays hidden.
        self.sign_in(self.user('Seller', 'view_lead', 'view_training'))
        self.assertEqual(self.timeline('money'), [])
        self.assertEqual(len(self.timeline('training')), 0)

    def test_lead_list_counts_trainings_but_not_cancelled_ones(self):
        self.training()
        self.training(status='cancelled')
        self.sign_in(self.money)
        row = next(r for r in self.get('/api/leads/')['results'] if r['id'] == self.org.pk)
        self.assertEqual(row['trainings_count'], 1)

    def test_a_lead_with_trainings_stays_in_its_workspace(self):
        self.training()
        self.visit()
        other = self.org_with('Visited only')
        self.visit(lead=other)
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin)
        response = self.client.post('/api/leads/transfer/', {
            'leads': [self.org.pk, other.pk], 'workspace': 'b2c', 'note': 'Wrong workspace',
        }, format='json')
        self.assertEqual(response.data['moved'], [other.pk], response.data)
        self.assertEqual(response.data['skipped'][0]['reason'], 'A lead with trainings stays in its workspace.')
        self.assertEqual(Visit._base_manager.get(lead=other).lead.workspace, self.b2c)

    def test_trainings_belong_to_their_workspace(self):
        self.training()
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin, 'b2c')
        self.assertEqual(self.get('/api/trainings/')['count'], 0)
        self.assertEqual(self.post_training().status_code, 400)


class MentorCostTests(PartTwoBase):
    def test_add_a_cost(self):
        t = self.training(title='HR Workshop')
        karisha = self.mentor('Karisha Sijapati', in_house=True)
        outside = self.mentor('Taruka')
        self.sign_in(self.money)
        made = self.client.post('/api/mentor-costs/', {'training': t.pk, 'mentor': karisha.pk, 'hours': '18', 'fuel': '583'}, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual(
            {k: made.data[k] for k in ('training_title', 'lead', 'lead_name', 'mentor_name', 'in_house', 'status', 'paid_on', 'estimate', 'payable', 'cost')},
            {'training_title': 'HR Workshop', 'lead': self.org.pk, 'lead_name': 'Kathmandu Model College',
             'mentor_name': 'Karisha Sijapati', 'in_house': True, 'status': 'to_pay', 'paid_on': None,
             'estimate': '14400.00', 'payable': '583.00', 'cost': '14983.00'},
        )
        fee = self.client.post('/api/mentor-costs/', {'training': t.pk, 'mentor': outside.pk, 'amount': '456', 'status': 'paid'}, format='json')
        self.assertEqual((fee.data['in_house'], fee.data['paid_on']), (False, timezone.localdate().isoformat()))
        back = self.client.patch(f'/api/mentor-costs/{fee.data["id"]}/', {'status': 'to_pay'}, format='json')
        self.assertEqual(back.data['paid_on'], None)
        paid = self.client.patch(f'/api/mentor-costs/{fee.data["id"]}/', {'status': 'paid', 'paid_on': '2026-03-03'}, format='json')
        self.assertEqual(paid.data['paid_on'], '2026-03-03')
        summary = self.get('/api/mentor-costs/summary/', {'training': t.pk})
        self.assertEqual(summary, {'count': 2, 'paid': '456.00', 'to_pay': '583.00', 'in_house_estimate': '14400.00', 'cost': '15439.00'})
        self.assertEqual(self.get('/api/mentor-costs/', {'status': 'paid'})['count'], 1)
        self.assertEqual(self.get('/api/mentor-costs/', {'lead': self.org.pk})['count'], 2)

    def test_a_mentor_of_another_workspace_is_refused(self):
        with use_workspace(self.b2c.id):
            theirs = Mentor.objects.create(name='B2C mentor')
        self.sign_in(self.money)
        response = self.client.post('/api/mentor-costs/', {'training': self.training().pk, 'mentor': theirs.pk}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('mentor', response.data)

    def test_dates_filter_on_the_paid_day_else_the_day_added(self):
        t = self.training()
        m = self.mentor('M')
        old = MentorCost._base_manager.create(training=t, mentor=m, status='paid', paid_on=date(2026, 1, 5))
        MentorCost._base_manager.create(training=t, mentor=m)
        self.sign_in(self.money)
        self.assertEqual([r['id'] for r in self.get('/api/mentor-costs/', {'date__lte': '2026-01-31'})['results']], [old.pk])
        today = timezone.localdate()
        self.assertEqual(self.get('/api/mentor-costs/', {'date__gte': (today - timedelta(days=1)).isoformat()})['count'], 1)


class RolesScreenTests(PartTwoBase):
    def test_roles_screen_lists_the_new_rights(self):
        self.sign_in(self.admin)
        codenames, page = set(), 1
        while True:
            data = self.get('/api/permissions/', {'page': page, 'page_size': 100})
            codenames |= {row['codename'] for row in data['results']}
            if not data.get('next'):
                break
            page += 1
        for model in ('mentor', 'visit', 'training'):
            for action in ('add', 'change', 'delete', 'view'):
                self.assertIn(f'{action}_{model}', codenames)
        self.assertNotIn('add_mentorcost', codenames)


class PaymentAccountMoveTests(PartTwoBase):
    def test_moving_an_account_moves_training_payments_too(self):
        with use_workspace(self.ws.id):
            old = PaymentAccount.objects.create(name='Old')
            new = PaymentAccount.objects.create(name='New')
        payment = TrainingPayment._base_manager.create(
            training=self.training(), date=date(2026, 1, 1), amount=Decimal('10'), account=old,
        )
        self.sign_in(self.admin)
        response = self.client.post(f'/api/payment-accounts/{old.pk}/move-and-delete/', {'move_to': new.pk}, format='json')
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.assertEqual(response.data['moved'], 1)
        payment.refresh_from_db()
        self.assertEqual(payment.account, new)
        self.assertFalse(PaymentAccount._base_manager.filter(pk=old.pk).exists())


class LeadModelTests(PartTwoBase):
    def test_deleting_the_organization_for_good_takes_its_rows(self):
        t = self.training()
        self.visit(training=t)
        MentorCost._base_manager.create(training=t, mentor=self.mentor('M'))
        Lead._base_manager.filter(pk=self.org.pk).delete()
        self.assertEqual(
            (Training._base_manager.count(), Visit._base_manager.count(), MentorCost._base_manager.count()), (0, 0, 0),
        )
