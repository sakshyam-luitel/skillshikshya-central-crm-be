"""The working day ends at 6 PM, missed follow-ups move on, actions, WhatsApp calls and Assign yourself."""
from datetime import date, datetime, timedelta

from django.contrib.auth.models import Group

from apps.global_config.testing import give_rights
from apps.lead import business_day, missed, services
from apps.lead.followup_time import ANY_TIME, NEPAL
from apps.lead.models import FollowUp, Lead, LeadAction, LeadCall, LeadChange, Notification
from apps.lead.test_flow_leads import FlowTestCase


def nepal(y, m, d, hh=0, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=NEPAL)


# Monday 7 December 2026 (Saturday 12 December is the day off).
MON = date(2026, 12, 7)


class WorkingDayTests(FlowTestCase):
    def test_the_day_ends_at_six_pm(self):
        self.assertEqual(business_day.day_of(nepal(2026, 12, 6, 17, 59)), date(2026, 12, 6))
        self.assertEqual(business_day.day_of(nepal(2026, 12, 6, 18, 0)), MON)
        self.assertEqual(business_day.bounds(MON), (nepal(2026, 12, 6, 18), nepal(2026, 12, 7, 18)))
        self.assertEqual(business_day.next_working_day(date(2026, 12, 12)), date(2026, 12, 13))

    def test_a_lead_after_six_pm_counts_for_the_next_day(self):
        self._as(self.admin)
        evening = self._lead(self.ktm)
        morning = self._lead(self.ktm)
        Lead.objects.filter(pk=evening.pk).update(created_at=nepal(2026, 12, 6, 19))
        Lead.objects.filter(pk=morning.pk).update(created_at=nepal(2026, 12, 6, 10))

        def ids(**params):
            return {row['id'] for row in self.client.get('/api/leads/', params).data['results']}

        self.assertEqual(ids(created_date='2026-12-07'), {evening.id})
        self.assertEqual(ids(created_date='2026-12-06'), {morning.id})
        self.assertEqual(ids(from_date='2026-12-07', to_date='2026-12-07'), {evening.id})


class MissedFollowUpTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.counselor = self._user('Counselor', name='Mina')
        self.lead = self._lead(self.ktm, assigned_counselor=self.counselor)

    def _followup(self, when, set_at=None):
        followup = FollowUp.objects.create(
            lead=self.lead, scheduled_at=when, created_by=self.counselor, assigned_to=self.counselor,
        )
        FollowUp.objects.filter(pk=followup.pk).update(updated_at=set_at or when - timedelta(days=1))
        return FollowUp.objects.get(pk=followup.pk)

    def test_open_at_six_pm_moves_to_the_next_day_with_its_time_and_a_mark(self):
        timed = self._followup(nepal(2026, 12, 7, 10, 30))
        any_time = self._followup(datetime.combine(MON, ANY_TIME, tzinfo=NEPAL))
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 17, 59)), 0)

        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 18, 1)), 2)
        timed.refresh_from_db()
        any_time.refresh_from_db()
        self.assertEqual(timed.scheduled_at, nepal(2026, 12, 8, 10, 30))
        self.assertEqual(any_time.scheduled_at, datetime.combine(date(2026, 12, 8), ANY_TIME, tzinfo=NEPAL))
        self.assertEqual((timed.missed_count, timed.missed_since, timed.status), (1, MON, FollowUp.Status.PENDING))
        self.assertFalse(timed.reminder_sent)
        alerts = Notification.objects.filter(recipient=self.counselor, kind=Notification.Kind.FOLLOWUP_MISSED)
        self.assertEqual(alerts.count(), 2)

        # Missed again the next day: the count goes up, the first day stays.
        # The move was saved at the real time; put it at the test's 6:01 PM, so
        # the test doesn't depend on today's date.
        FollowUp.objects.filter(pk__in=[timed.pk, any_time.pk]).update(updated_at=nepal(2026, 12, 7, 18, 1))
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 8, 18, 1)), 2)
        timed.refresh_from_db()
        self.assertEqual((timed.missed_count, timed.missed_since), (2, MON))
        self.assertEqual(timed.scheduled_at, nepal(2026, 12, 9, 10, 30))

    def test_saturday_is_skipped(self):
        friday = self._followup(nepal(2026, 12, 11, 11))
        missed.carry_over(now=nepal(2026, 12, 11, 18, 5))
        friday.refresh_from_db()
        self.assertEqual(friday.scheduled_at, nepal(2026, 12, 13, 11))

    def test_one_after_six_pm_is_missed_after_its_own_time(self):
        evening = self._followup(nepal(2026, 12, 7, 19, 30))
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 19)), 0)
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 19, 31)), 1)
        evening.refresh_from_db()
        self.assertEqual(evening.scheduled_at, nepal(2026, 12, 8, 19, 30))

    def test_one_set_for_today_after_six_pm_is_for_the_next_day(self):
        late = self._followup(datetime.combine(MON, ANY_TIME, tzinfo=NEPAL), set_at=nepal(2026, 12, 7, 19))
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 20)), 0)
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 8, 18, 1)), 1)
        late.refresh_from_db()
        self.assertEqual(late.scheduled_at.astimezone(NEPAL).date(), date(2026, 12, 9))

    def test_done_cancelled_and_future_ones_stay(self):
        done = self._followup(nepal(2026, 12, 7, 10))
        FollowUp.objects.filter(pk=done.pk).update(status=FollowUp.Status.COMPLETED)
        self._followup(nepal(2026, 12, 8, 10))
        self.assertEqual(missed.carry_over(now=nepal(2026, 12, 7, 18, 1)), 0)

    def test_no_second_alert_when_the_timed_one_went_out(self):
        followup = self._followup(nepal(2026, 12, 7, 10))
        FollowUp.objects.filter(pk=followup.pk).update(missed_alert_for=followup.scheduled_at)
        missed.carry_over(now=nepal(2026, 12, 7, 18, 1))
        self.assertFalse(Notification.objects.filter(kind=Notification.Kind.FOLLOWUP_MISSED).exists())

    def test_the_missed_filter_and_count(self):
        moved = self._followup(nepal(2026, 12, 7, 10))
        self._followup(nepal(2026, 12, 9, 10))
        missed.carry_over(now=nepal(2026, 12, 7, 18, 1))
        self._as(self.admin)
        rows = self.client.get('/api/followups/', {'missed': 'true'}).data['results']
        self.assertEqual([(r['id'], r['missed_count'], r['missed_since']) for r in rows], [(moved.id, 1, '2026-12-07')])
        self.assertEqual(self.client.get('/api/followups/summary/').data['missed'], 1)


class ActionTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.counselor = self._as(self._user('Counselor', name='Mina'))
        self.lead = self._lead(self.ktm, assigned_counselor=self.counselor)
        self.lead.mark_responded()
        # The default workspace's, where these requests run.
        mine = LeadAction.objects.filter(workspace_id=self.lead.workspace_id)
        self.action = {a.kind or a.name: a for a in mine}
        self.seems = self.action['Seems interested']
        self.not_interested = self.action[LeadAction.Kind.NOT_INTERESTED]
        self.next_batch = self.action[LeadAction.Kind.NEXT_BATCH]
        self.enrolled = self.action[LeadAction.Kind.ENROLLED]

    def _ids(self, **params):
        response = self.client.get('/api/leads/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return {row['id'] for row in response.data['results']}

    def _followup(self, days=1):
        followup = FollowUp.objects.create(
            lead=self.lead, scheduled_at=self._now() + timedelta(days=days), created_by=self.counselor,
            assigned_to=self.counselor,
        )
        self.lead.sync_followup_dates()
        return followup

    def _call(self, **body):
        return self.client.post(f'/api/leads/{self.lead.id}/calls/', {
            'direction': 'outbound', 'phone_number': self.lead.phone, 'duration_seconds': 0, 'caller': 'Mina',
            'call_timestamp': self._now().isoformat(), **body,
        }, format='json')

    def _complete(self, followup, **body):
        return self.client.post(
            f'/api/leads/{self.lead.id}/followups/{followup.id}/complete/', {'next': 'done', **body}, format='json',
        )

    def test_every_workspace_starts_with_four(self):
        for workspace_id in set(LeadAction.objects.values_list('workspace_id', flat=True)):
            self.assertEqual(
                list(LeadAction.objects.filter(workspace_id=workspace_id).values_list('name', flat=True)),
                ['Not interested', 'Seems interested', 'Enrolled', 'Interested in next batch'],
            )
        self._as(self.admin)
        self.assertEqual(len(self.client.get('/api/lead-actions/').data), 4)

    def test_a_call_sets_the_action_and_its_tab_lists_the_lead(self):
        response = self._call(action=self.seems.id)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['action_name'], 'Seems interested')
        row = self.client.get(f'/api/leads/{self.lead.id}/').data
        self.assertEqual((row['action'], row['action_name'], row['action_kind']), (self.seems.id, 'Seems interested', ''))
        self.assertEqual(self._ids(action=self.seems.id), {self.lead.id})
        # A tag-only action keeps the lead on Responded.
        self.assertIn(self.lead.id, self._ids(responded='true'))
        titles = [i['title'] for i in self.client.get(f'/api/leads/{self.lead.id}/timeline/').data['results']]
        self.assertIn('Action: Seems interested', titles)

    def test_not_interested_on_a_follow_up_sets_it_aside_and_cancels_the_rest(self):
        first, later = self._followup(1), self._followup(5)
        response = self._complete(first, action=self.not_interested.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['lead']['action'], self.not_interested.id)
        self.assertEqual(response.data['lead']['parked_as'], 'not_interested')
        self.assertEqual(FollowUp.objects.get(pk=later.pk).status, FollowUp.Status.CANCELLED)
        self.assertEqual(self._ids(action=self.not_interested.id), {self.lead.id})
        self.assertNotIn(self.lead.id, self._ids(responded='true'))

    def test_not_interested_with_a_next_follow_up_is_refused(self):
        response = self._complete(
            self._followup(), action=self.not_interested.id, next='follow_up',
            scheduled_at=(self._now() + timedelta(days=2)).isoformat(),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('action', response.data)

    def test_the_old_way_picks_the_matching_action(self):
        self.assertEqual(self._complete(self._followup(), next='next_batch').status_code, 200)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.action_id, lead.parked_as), (self.next_batch.id, 'next_batch'))

    def test_another_action_brings_a_set_aside_lead_back(self):
        self._call(action=self.next_batch.id)
        self.assertEqual(Lead.objects.get(pk=self.lead.pk).parked_as, 'next_batch')
        self._call(action=self.seems.id)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.action_id, lead.parked_as), (self.seems.id, ''))
        self.assertIn(self.lead.id, self._ids(responded='true'))

    def test_bring_back_clears_the_action(self):
        self._call(action=self.not_interested.id)
        response = self.client.post(f'/api/leads/{self.lead.id}/bring-back/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data['action'], response.data['parked_as']), (None, ''))
        self.assertEqual(self._ids(action=self.not_interested.id), set())

    def test_setting_aside_needs_the_right_to_change_leads(self):
        Group.objects.get(name='Counselor').permissions.remove(
            *Group.objects.get(name='Counselor').permissions.filter(codename='change_lead'),
        )
        self._as(self.counselor)
        self.assertEqual(self._call(action=self.not_interested.id).status_code, 403)
        self.assertEqual(self._call(action=self.seems.id).status_code, 201)

    def test_a_new_student_gets_enrolled(self):
        services.mark_converted(Lead.objects.get(pk=self.lead.pk), user=self.counselor)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual(lead.action_id, self.enrolled.id)
        # A student is on the Students page, not in the Enrolled tab.
        self.assertEqual(self._ids(action=self.enrolled.id), set())

    def test_settings_add_rename_reorder_and_remove(self):
        self.assertEqual(self.client.post('/api/lead-actions/', {'name': 'Busy'}, format='json').status_code, 403)
        self._as(self.admin)
        rows = self.client.get('/api/lead-actions/').data
        self.assertEqual(len(rows), 4)

        made = self.client.post('/api/lead-actions/', {'name': 'Call later', 'show_on_leads': False}, format='json')
        self.assertEqual(made.status_code, 201, made.data)
        self.assertEqual((made.data['position'], made.data['leads']), (4, 0))
        taken = self.client.post('/api/lead-actions/', {'name': ' call LATER '}, format='json')
        self.assertEqual(taken.status_code, 400)
        twice = self.client.post('/api/lead-actions/', {'name': 'Gone', 'kind': 'not_interested'}, format='json')
        self.assertEqual(twice.status_code, 400)
        locked = self.client.patch(f'/api/lead-actions/{self.seems.id}/', {'kind': 'enrolled'}, format='json')
        self.assertEqual(locked.status_code, 400)
        renamed = self.client.patch(f'/api/lead-actions/{self.seems.id}/', {'name': 'Keen'}, format='json')
        self.assertEqual(renamed.data['name'], 'Keen')

        order = [made.data['id'], self.seems.id, self.enrolled.id, self.next_batch.id, self.not_interested.id]
        rows = self.client.post('/api/lead-actions/reorder/', {'ids': order}, format='json').data
        self.assertEqual([r['id'] for r in rows], order)

        # Removing Not interested takes it off its leads and brings them back.
        self._as(self.counselor)
        self._call(action=self.not_interested.id)
        self._as(self.admin)
        self.assertEqual(self.client.get('/api/lead-actions/').data[-1]['leads'], 1)
        self.assertEqual(self.client.delete(f'/api/lead-actions/{self.not_interested.id}/').status_code, 204)
        lead = Lead.objects.get(pk=self.lead.pk)
        self.assertEqual((lead.action_id, lead.parked_as), (None, ''))
        self.assertTrue(LeadChange.objects.filter(lead=lead, field='parked').exists())


class WhatsAppCallTests(FlowTestCase):
    def test_a_whatsapp_call_uses_no_minutes(self):
        counselor = self._as(self._user('Counselor'))
        lead = self._lead(self.ktm, assigned_counselor=counselor)
        body = {
            'phone_number': lead.phone, 'duration_seconds': 120, 'caller': 'Me',
            'call_timestamp': self._now().isoformat(),
        }
        phone = self.client.post(f'/api/leads/{lead.id}/calls/', {**body, 'direction': 'outbound'}, format='json')
        self.assertEqual(phone.status_code, 400)  # no minutes left
        whatsapp = self.client.post(f'/api/leads/{lead.id}/calls/', {**body, 'direction': 'whatsapp'}, format='json')
        self.assertEqual(whatsapp.status_code, 201, whatsapp.data)
        self.assertEqual(LeadCall.objects.get().get_direction_display(), 'WhatsApp call')


class AssignYourselfTests(FlowTestCase):
    def test_every_role_has_it_and_it_is_its_own_right(self):
        for group in Group.objects.all():
            self.assertTrue(group.permissions.filter(codename='assign_self').exists(), group.name)
        lead = self._lead(self.ktm)
        nobody = self._as(self._user(None))
        self.assertEqual(self.client.post(f'/api/leads/{lead.id}/assign-me/').status_code, 403)
        self._as(give_rights(nobody, 'lead.assign_self', 'lead.view_lead'))
        response = self.client.post(f'/api/leads/{lead.id}/assign-me/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Lead.objects.get(pk=lead.pk).assigned_counselor_id, nobody.id)

    def test_the_roles_screen_lists_it(self):
        self._as(self.admin)
        names = {p['name'] for p in self.client.get('/api/permissions/', {'page_size': 1000}).data['results']}
        self.assertIn('Can assign themselves to a lead', names)
        self.assertIn('Can change lead action', names)


