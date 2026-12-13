"""The New lead form finds a lead by phone and puts the form on it (apps.lead.again)."""
from django.utils import timezone

from apps.global_config.testing import give_rights
from apps.lead import dead, parked
from apps.lead.enquiries import add_enquiry
from apps.lead.models import Lead, LeadAction, LeadChange, LeadCourseInterest, LeadSource, Notification
from apps.lead.test_flow_leads import FlowTestCase

MATCH = '/api/leads/phone-match/'


class EnquiredAgainTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.mina = self._user(name='Mina')
        self.sita = self._as(give_rights(
            self._user(name='Sita'), 'lead.view_lead', 'lead.change_lead', 'lead.add_leadcourseinterest',
        ))
        self.walk_in = LeadSource.objects.create(name='Walk-in')
        self.lead = self._lead(self.ktm, full_name='', assigned_counselor=self.mina)
        add_enquiry(self.lead, course=self.java, user=self.admin)

    def _url(self, lead=None):
        return f'/api/leads/{(lead or self.lead).id}/enquired-again/'

    def _again(self, body, lead=None):
        return self.client.post(self._url(lead), body, format='json')

    def _match(self, lead=None):
        lead = lead or self.lead
        rows = self.client.get(MATCH, {'phone': lead.phone}).data
        return next(row for row in rows if row['id'] == lead.id)

    def test_the_match_has_the_form_fields_and_where_the_lead_is(self):
        row = self._match()
        for key in ('username', 'email', 'secondary_phone', 'address', 'landmark', 'heard_from', 'visited_office'):
            self.assertIn(key, row)
        self.assertEqual((row['state'], row['assigned_counselor']), ('new', self.mina.id))

        self.lead.mark_responded()
        self.assertEqual(self._match()['state'], 'responded')
        parked.park(self.lead, as_=Lead.Parked.NEXT_BATCH, user=self.admin)
        self.assertEqual(self._match()['state'], 'next_batch')
        dead.mark_dead(Lead.objects.get(pk=self.lead.pk), reason='No answer', user=self.admin)
        self.assertEqual(self._match()['state'], 'dead')
        Lead.objects.filter(pk=self.lead.pk).update(is_archived=True)
        self.assertEqual(self._match()['state'], 'archived')
        Lead.objects.filter(pk=self.lead.pk).update(is_converted=True)
        self.assertEqual(self._match()['state'], 'student')

        on_sheet = self._lead(self.ktm, ledger_at=timezone.now())
        self.assertEqual(self._match(on_sheet)['state'], 'ledger')

    def test_the_form_goes_on_the_lead_with_a_new_enquiry(self):
        response = self._again({
            'updates': {'full_name': 'Hari Gurung', 'email': 'hari@example.com', 'visited_office': True},
            'courses': [self.python.id], 'source': self.walk_in.id, 'note': 'Asked about the evening batch',
        })
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['origin'], 'walk_in')
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.full_name, lead.email, lead.visited_office), ('Hari Gurung', 'hari@example.com', True))
        self.assertIsNotNone(lead.responded_at)  # off New
        # It had no course: Python is its course now, and the primary enquiry.
        self.assertEqual(lead.primary_course, self.python)
        enquiry = lead.course_interests.get(course=self.python)
        self.assertEqual(
            (enquiry.stage, enquiry.source, enquiry.description, enquiry.is_primary, enquiry.created_by),
            ('new', self.walk_in, 'Asked about the evening batch', True, self.sita),
        )
        self.assertEqual(lead.course_interests.count(), 2)
        edited = set(LeadChange.objects.filter(lead=lead, field=LeadChange.Field.EDIT).values_list('note', flat=True))
        self.assertTrue({'Name', 'Email', 'Visited office'} <= edited, edited)
        # Mina's lead: she is told.
        notice = Notification.objects.get(recipient=self.mina, title='Your lead enquired again')
        self.assertIn('Python', notice.message)
        self.assertEqual(notice.link, f'/leads/{lead.pk}')

    def test_the_lead_keeps_its_course_and_its_counselor_is_not_told_of_their_own_work(self):
        self.lead.primary_course = self.java
        self.lead.save()
        mina = self._as(give_rights(self.mina, 'lead.add_leadcourseinterest'))
        response = self._again({'courses': [self.python.id]})
        self.assertEqual(response.status_code, 200, response.data)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual(lead.primary_course, self.java)
        self.assertEqual(lead.course_interests.get(course=self.python).source, lead.source)
        self.assertFalse(Notification.objects.filter(recipient=mina, title='Your lead enquired again').exists())

    def test_only_the_fields_saves_no_enquiry_and_tells_nobody(self):
        response = self._again({'updates': {'full_name': 'Hari'}})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).full_name, 'Hari')
        self.assertEqual(self.lead.course_interests.count(), 1)
        self.assertFalse(Notification.objects.filter(title='Your lead enquired again').exists())

    def test_an_open_enquiry_for_the_course_refuses_all_of_it(self):
        response = self._again({'updates': {'full_name': 'Hari'}, 'courses': [self.java.id]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('already has an open enquiry for Java', response.data['detail'])
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).full_name, '')

    def test_several_courses_are_several_enquiries(self):
        response = self._again({'courses': [self.python.id, self.python.id]})
        self.assertEqual(response.status_code, 200, response.data)
        other = type(self.python).objects.create(name='Design', full_amount=10000)
        response = self._again({'courses': [other.id], 'note': 'Weekends'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            sorted(self.lead.course_interests.values_list('course__name', flat=True)), ['Design', 'Java', 'Python'],
        )

    def test_a_lost_course_can_be_asked_about_again(self):
        from apps.lead.enquiries import mark_lost

        mark_lost(self.lead.course_interests.get(), reason='timing', user=self.admin)
        response = self._again({'courses': [self.java.id]})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            sorted(self.lead.course_interests.values_list('stage', flat=True)), ['lost', 'new'],
        )

    def test_a_dead_lead_comes_back_when_asked(self):
        dead.mark_dead(self.lead, reason='No answer', user=self.admin)
        response = self._again({'courses': [self.python.id]})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNotNone(Lead.objects.get(pk=self.lead.pk).dead_at)  # not asked: stays dead

        response = self._again({'bring_back': True})
        self.assertEqual(response.status_code, 200, response.data)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertIsNone(lead.dead_at)
        self.assertTrue(LeadChange.objects.filter(lead=lead, field=LeadChange.Field.DEAD, from_value='No answer').exists())
        self.assertIn('brought back', Notification.objects.filter(recipient=self.mina).first().message)

    def test_a_next_batch_lead_comes_back_off_its_action(self):
        later = LeadAction.objects.create(name='Next batch', kind=LeadAction.Kind.NEXT_BATCH)
        from apps.lead import actions

        actions.apply(self.lead, later, user=self.admin)
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).parked_as, Lead.Parked.NEXT_BATCH)
        response = self._again({'courses': [self.python.id], 'bring_back': True})
        self.assertEqual(response.status_code, 200, response.data)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.parked_as, lead.action_id), ('', None))

    def test_an_archived_lead_is_found_and_comes_back(self):
        Lead.objects.filter(pk=self.lead.pk).update(is_archived=True)
        response = self._again({'bring_back': True, 'updates': {'full_name': 'Hari'}})
        self.assertEqual(response.status_code, 200, response.data)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.is_archived, lead.full_name), (False, 'Hari'))
        self.assertTrue(LeadChange.objects.filter(lead=lead, field=LeadChange.Field.BIN, from_value='Archive').exists())

    def test_a_lead_off_the_old_sheet_is_answered(self):
        Lead.objects.filter(pk=self.lead.pk).update(ledger_at=timezone.now())
        self.assertEqual(self._match()['state'], 'ledger')
        self.assertEqual(self._again({'courses': [self.python.id]}).status_code, 200)
        self.assertEqual(self._match()['state'], 'responded')

    def test_rights_and_fields(self):
        refused = self._again({'updates': {'phone': '9800000000', 'assigned_counselor': self.sita.id}})
        self.assertEqual(refused.status_code, 400)
        self.assertIn('phone', str(refused.data['updates']))

        enquiries_only = self._as(give_rights(self._user(name='Ram'), 'lead.add_leadcourseinterest'))
        self.assertEqual(self._again({'updates': {'full_name': 'Hari'}}).status_code, 403)
        self.assertEqual(self._again({'bring_back': True}).status_code, 403)
        self.assertEqual(self._again({'courses': [self.python.id]}).status_code, 200)
        self.assertEqual(
            LeadCourseInterest.objects.get(lead=self.lead, course=self.python).created_by, enquiries_only,
        )

        self._as(give_rights(self._user(name='Gita'), 'lead.change_lead'))
        self.assertEqual(self._again({'courses': [self.java.id]}).status_code, 403)
        self.assertEqual(self._again({'updates': {'full_name': 'Hari'}}).status_code, 200)

    def test_a_bad_email_saves_nothing(self):
        response = self._again({'updates': {'email': 'not-an-email'}, 'courses': [self.python.id]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.data)
        self.assertFalse(self.lead.course_interests.filter(course=self.python).exists())
