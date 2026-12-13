"""A lead that became a student is on the Students page only, not in any list of leads."""
from datetime import date

from apps.lead.models import Enrollment, Lead, LeadAction, LeadStatus
from apps.lead.test_flow_leads import FlowTestCase
from apps.student.models import Student


class StudentsOffLeadsTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self._as(self._user(is_superuser=True, is_staff=True, name='Admin'))
        self.interested = LeadAction.objects.create(name='Seems interested')
        self.lead = self._lead(self.ktm)
        self.other = self._lead(self.ktm)

    def _ids(self, **params):
        response = self.client.get('/api/leads/', params)
        self.assertEqual(response.status_code, 200, response.data)
        return {row['id'] for row in response.data['results']}

    def _convert(self, lead, status='active'):
        student = Student.objects.create(full_name=lead.full_name, phone=lead.phone, lead=lead)
        enrollment = Enrollment.objects.create(
            lead=lead, student=student, course=self.python, enrollment_date=date.today(),
            listed_fee=30000, agreed_amount=30000, status=status,
        )
        if status not in ('pending', 'cancelled'):
            Lead.objects.filter(pk=lead.pk).update(is_converted=True)
        return student, enrollment

    def test_a_converted_lead_is_in_no_tab(self):
        Lead.objects.filter(pk=self.lead.pk).update(action=self.interested, responded_at=self._now())
        self._convert(self.lead)
        for params in ({}, {'responded': 'false'}, {'responded': 'true'}, {'action': self.interested.id}):
            self.assertNotIn(self.lead.id, self._ids(**params), params)
        self.assertIn(self.other.id, self._ids())

    def test_a_hand_added_student_put_in_a_batch_is_not_new(self):
        # Its lead was made for the enrollment, which is still pending.
        self._convert(self.lead, status='pending')
        self.assertFalse(Lead.objects.get(pk=self.lead.pk).is_converted)
        self.assertNotIn(self.lead.id, self._ids(responded='false'))
        self.assertNotIn(self.lead.id, self._ids())

    def test_a_student_with_every_enrollment_cancelled_is_a_lead_again(self):
        self._convert(self.lead, status='cancelled')
        self.assertIn(self.lead.id, self._ids(responded='false'))

    def test_the_pickers_still_find_students(self):
        self._convert(self.lead)
        self.assertIn(self.lead.id, self._ids(with_students='true', search=self.lead.phone))

    def test_stage_counts_leave_students_out(self):
        stage = LeadStatus.objects.create(name='Counselled', sort_order=1)
        Lead.objects.filter(pk__in=[self.lead.pk, self.other.pk]).update(status=stage)
        self._convert(self.lead)
        response = self.client.get('/api/leads/stage-counts/')
        self.assertEqual(response.status_code, 200, response.data)
        row = next(r for r in response.data if r['status'] == stage.id)
        self.assertEqual(row['count'], 1)

    def test_the_new_card_leaves_students_out(self):
        self._convert(self.lead, status='pending')
        response = self.client.get('/api/leads/summary/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(sum(o['new'] for o in response.data['by_origin'].values()), 1)

    def test_the_duplicate_box_says_student(self):
        self._convert(self.lead, status='pending')
        response = self.client.get('/api/leads/phone-match/', {'phone': self.lead.phone})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([m['state'] for m in response.data], ['student'])

    def test_the_lead_page_still_opens(self):
        self._convert(self.lead)
        self.assertEqual(self.client.get(f'/api/leads/{self.lead.id}/').status_code, 200)
