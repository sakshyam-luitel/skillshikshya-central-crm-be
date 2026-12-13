"""New and Responded leads, and a call's next follow-up showing as a follow-up."""
from datetime import timedelta

from apps.lead.models import FollowUp, Lead, LeadChange, LeadStatus
from apps.lead.test_flow_leads import FlowTestCase


class RespondedTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.counselor = self._as(self._user('Counselor', name='Mina'))
        self.lead = self._lead(self.ktm, assigned_counselor=self.counselor)

    def _ids(self, responded):
        response = self.client.get('/api/leads/', {'responded': responded})
        self.assertEqual(response.status_code, 200, response.data)
        return {row['id'] for row in response.data['results']}

    def _call(self, **extra):
        response = self.client.post(f'/api/leads/{self.lead.id}/calls/', {
            'call_timestamp': self._now().isoformat(), 'caller': 'Mina', 'phone_number': self.lead.phone,
            'outcome': 'interested', **extra,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_a_new_lead_waits_in_the_new_tab(self):
        self.assertIn(self.lead.id, self._ids('false'))
        self.assertNotIn(self.lead.id, self._ids('true'))

    def test_a_logged_call_moves_it_to_responded(self):
        self._call()
        self.assertNotIn(self.lead.id, self._ids('false'))
        self.assertIn(self.lead.id, self._ids('true'))
        self.assertIsNotNone(Lead.objects.get(pk=self.lead.pk).responded_at)

    def test_a_scheduled_follow_up_moves_it_to_responded(self):
        response = self.client.post(f'/api/leads/{self.lead.id}/followups/', {
            'scheduled_at': (self._now() + timedelta(days=1)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(self.lead.id, self._ids('true'))

    def test_an_enquiry_added_by_staff_moves_it_to_responded(self):
        response = self.client.post(f'/api/leads/{self.lead.id}/course-interests/', {
            'course': self.java.id,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(self.lead.id, self._ids('true'))

    def test_a_lead_made_from_the_form_starts_new(self):
        response = self.client.post('/api/leads/', {
            'full_name': 'Walk In', 'phone': self._phone(), 'branch': self.ktm.id,
            'primary_course': self.python.id,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(response.data['id'], self._ids('false'))

    def test_a_student_leaves_both_tabs(self):
        self._call()
        Lead.objects.filter(pk=self.lead.pk).update(is_converted=True)
        self.assertNotIn(self.lead.id, self._ids('true'))
        self.assertNotIn(self.lead.id, self._ids('false'))

    def test_a_student_who_never_answered_is_not_new(self):
        Lead.objects.filter(pk=self.lead.pk).update(is_converted=True)
        self.assertNotIn(self.lead.id, self._ids('false'))

    def test_without_a_tab_the_list_leaves_students_out(self):
        Lead.objects.filter(pk=self.lead.pk).update(is_converted=True)
        response = self.client.get('/api/leads/')
        self.assertNotIn(self.lead.id, {row['id'] for row in response.data['results']})
        response = self.client.get('/api/leads/', {'with_students': 'true'})
        self.assertIn(self.lead.id, {row['id'] for row in response.data['results']})

    def test_the_first_answer_is_kept(self):
        self._call()
        first = Lead.objects.get(pk=self.lead.pk).responded_at
        self._call()
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).responded_at, first)

    def test_the_list_shows_the_newest_call(self):
        self._call(outcome='busy')
        self._call(call_timestamp=(self._now() + timedelta(minutes=5)).isoformat(), outcome='interested')
        row = next(r for r in self.client.get('/api/leads/').data['results'] if r['id'] == self.lead.id)
        self.assertEqual((row['last_call_outcome'], row['calls_count']), ('interested', 2))
        self.assertIsNotNone(row['last_call_at'])

    def test_a_lead_without_calls_shows_none(self):
        row = next(r for r in self.client.get('/api/leads/').data['results'] if r['id'] == self.lead.id)
        self.assertEqual((row['last_call_outcome'], row['calls_count'], row['last_call_at']), (None, 0, None))

    def _activity(self, kind, at):
        response = self.client.post(f'/api/leads/{self.lead.id}/activities/', {
            'activity_type': kind, 'title': kind, 'activity_at': at.isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)

    def _row(self):
        return next(r for r in self.client.get('/api/leads/').data['results'] if r['id'] == self.lead.id)

    def test_the_list_shows_the_newest_activity_other_than_a_call(self):
        self._activity('note', self._now())
        self._activity('whatsapp', self._now() + timedelta(minutes=5))
        self._call(call_timestamp=(self._now() + timedelta(minutes=10)).isoformat())
        row = self._row()
        self.assertEqual(row['last_activity_type'], 'whatsapp')
        self.assertIsNotNone(row['last_activity_at'])
        self.assertEqual(row['last_call_outcome'], 'interested')

    def test_a_lead_without_other_activity_shows_none(self):
        LeadChange.objects.filter(lead=self.lead).delete()
        self._call()
        row = self._row()
        self.assertEqual((row['last_activity_type'], row['last_activity_at']), (None, None))

    def test_a_status_change_shows_with_the_new_status(self):
        self._activity('note', self._now() - timedelta(days=1))
        status = LeadStatus.objects.create(name='Interested', color='#16a34a')
        response = self.client.patch(f'/api/leads/{self.lead.id}/', {'status': status.id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        row = self._row()
        self.assertEqual((row['last_activity_type'], row['last_activity_detail']), ('status', 'Interested'))

    def test_unassigning_shows_as_a_counselor_change(self):
        self._activity('note', self._now() - timedelta(days=1))
        self._as(self._user('Branch Manager', name='Hari'))
        self.client.patch(f'/api/leads/{self.lead.id}/', {'assigned_counselor': None}, format='json')
        row = self._row()
        self.assertEqual((row['last_activity_type'], row['last_activity_detail']), ('counselor', 'Unassigned'))

    def test_a_follow_up_added_then_done_shows(self):
        LeadChange.objects.filter(lead=self.lead).delete()
        response = self.client.post(f'/api/leads/{self.lead.id}/followups/', {
            'scheduled_at': (self._now() + timedelta(days=1)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._row()['last_activity_type'], 'follow_up')
        FollowUp.objects.filter(pk=response.data['id']).update(
            status=FollowUp.Status.COMPLETED, completed_at=self._now() + timedelta(hours=1),
        )
        self.assertEqual(self._row()['last_activity_type'], 'follow_up_done')

    def test_a_lead_can_be_left_unassigned(self):
        self._as(self._user('Branch Manager', name='Hari'))
        response = self.client.patch(f'/api/leads/{self.lead.id}/', {'assigned_counselor': None}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(Lead.objects.get(pk=self.lead.pk).assigned_counselor_id)


class CallFollowUpTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.me = self._as(self._user('Counselor', name='Mina'))
        self.lead = self._lead(self.ktm, assigned_counselor=self.me)
        self.when = self._now() + timedelta(days=2)

    def _call(self, **extra):
        response = self.client.post(f'/api/leads/{self.lead.id}/calls/', {
            'call_timestamp': self._now().isoformat(), 'caller': 'Mina', 'phone_number': self.lead.phone,
            **extra,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_a_call_with_a_next_follow_up_makes_one(self):
        call = self._call(next_followup_at=self.when.isoformat(), next_action='Send the fee plan')
        followup = FollowUp.objects.get(lead=self.lead)
        self.assertEqual(followup.call_id, call['id'])
        self.assertEqual(followup.scheduled_at, self.when)
        self.assertEqual(followup.reminder_at, self.when - timedelta(hours=1))
        self.assertEqual((followup.status, followup.purpose), ('pending', 'Send the fee plan'))
        self.assertEqual((followup.assigned_to, followup.created_by), (self.me, self.me))
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).next_followup_at, self.when)

    def test_it_shows_on_the_follow_ups_page(self):
        self._call(next_followup_at=self.when.isoformat())
        response = self.client.get('/api/followups/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['lead'] for row in response.data['results']], [self.lead.id])

    def test_a_call_without_one_makes_none(self):
        self._call()
        self.assertFalse(FollowUp.objects.exists())

    def test_without_a_counselor_the_caller_assigns_themselves_and_gets_it(self):
        self.lead.assigned_counselor = None
        self.lead.save()
        self.assertEqual(self.client.post(f'/api/leads/{self.lead.id}/assign-me/').status_code, 200)
        self._call(next_followup_at=self.when.isoformat())
        self.assertEqual(FollowUp.objects.get().assigned_to, self.me)

    def test_editing_the_call_moves_it(self):
        call = self._call(next_followup_at=self.when.isoformat())
        later = self.when + timedelta(days=1)
        response = self.client.patch(
            f'/api/leads/{self.lead.id}/calls/{call["id"]}/', {'next_followup_at': later.isoformat()}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        followup = FollowUp.objects.get()
        self.assertEqual((followup.scheduled_at, followup.status), (later, 'pending'))

    def test_clearing_the_date_cancels_it(self):
        call = self._call(next_followup_at=self.when.isoformat())
        response = self.client.patch(
            f'/api/leads/{self.lead.id}/calls/{call["id"]}/', {'next_followup_at': None}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(FollowUp.objects.get().status, 'cancelled')
        self.assertIsNone(Lead.objects.get(pk=self.lead.pk).next_followup_at)


class BackfillTests(FlowTestCase):
    """The migration's data step, run on today's models."""

    def _run(self):
        from importlib import import_module

        from django.apps import apps

        step = import_module('apps.lead.migrations.0047_fill_responded_and_call_followups')
        step.first_answers(apps, None)
        step.calls_to_followups(apps, None)

    def _call(self, lead, at, **fields):
        from apps.lead.models import LeadCall

        return LeadCall.objects.create(
            lead=lead, call_timestamp=at, caller='Mina', phone_number=lead.phone,
            branch=lead.branch, created_by=self.admin, **fields,
        )

    def test_old_leads_get_their_first_answer_and_follow_up(self):
        counselor = self._user('Counselor')
        called = self._lead(self.ktm, assigned_counselor=counselor)
        untouched = self._lead(self.ktm)
        first = self._now() - timedelta(days=3)
        when = self._now() + timedelta(days=1)
        self._call(called, first, next_followup_at=self._now() + timedelta(hours=5))
        self._call(called, first + timedelta(days=1), next_followup_at=when, next_action='Call back')
        self._run()

        called.refresh_from_db()
        untouched.refresh_from_db()
        self.assertEqual(called.responded_at, first)
        self.assertIsNone(untouched.responded_at)
        followup = FollowUp.objects.get()
        self.assertEqual((followup.scheduled_at, followup.assigned_to, followup.purpose), (when, counselor, 'Call back'))
        self.assertFalse(followup.reminder_sent)
        self.assertEqual(called.next_followup_at, when)

    def test_a_latest_call_without_a_date_makes_no_follow_up(self):
        lead = self._lead(self.ktm)
        self._call(lead, self._now() - timedelta(days=2), next_followup_at=self._now() + timedelta(days=1))
        self._call(lead, self._now() - timedelta(days=1))
        self._run()
        self.assertFalse(FollowUp.objects.exists())

    def test_running_twice_makes_one_follow_up(self):
        lead = self._lead(self.ktm)
        self._call(lead, self._now(), next_followup_at=self._now() + timedelta(days=1))
        self._run()
        self._run()
        self.assertEqual(FollowUp.objects.count(), 1)
