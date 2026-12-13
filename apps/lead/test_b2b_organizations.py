"""B2B workspace: one lead is one organization, with sectors, contact people,
name and contact-phone matches, emails to contact people and stage counts."""
import importlib
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from apps.account.models import User
from apps.global_config.models import EmailLog
from apps.lead import b2b
from apps.lead.models import Lead, LeadAction, LeadChange, LeadContact, LeadStatus, Sector
from apps.workspace.context import use_workspace
from apps.workspace.models import Workspace


def rights(*codenames):
    return list(Permission.objects.filter(content_type__app_label='lead', codename__in=codenames))


class B2BBase(APITestCase):
    def setUp(self):
        patcher = mock.patch('apps.live.events._group_send')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.b2c = Workspace.objects.get(slug='b2c')
        self.ws = Workspace.objects.create(name='B2B', slug='b2b', position=9)
        self.admin = User.objects.create_user(email='admin@b2b.test', name='Admin', password='x', is_staff=True)
        self.pranav = self.user('Pranav', 'view_lead', 'change_lead', 'add_lead', 'send_email')
        with use_workspace(self.ws.id):
            self.college = Sector.objects.create(name='College', position=0)
            self.bank = Sector.objects.create(name='Bank', position=1)
            self.org = Lead.objects.create(full_name='Kathmandu Model College', sector=self.college)

    def user(self, name, *codenames, workspaces=None):
        user = User.objects.create_user(email=f'{name.lower()}@b2b.test', name=name, password='x')
        user.workspaces.set(workspaces or [self.ws])
        user.user_permissions.add(*rights(*codenames))
        return user

    def sign_in(self, user, workspace='b2b'):
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(user)}')
        self.client.defaults['HTTP_X_WORKSPACE'] = workspace

    def org_with(self, name, **fields):
        with use_workspace(self.ws.id):
            return Lead.objects.create(full_name=name, **fields)

    def contact(self, lead, name, **fields):
        last = LeadContact._base_manager.filter(lead=lead).count()
        return LeadContact._base_manager.create(lead=lead, name=name, position=last, **fields)


class SectorTests(B2BBase):
    def test_anyone_signed_in_reads_sectors_with_their_counts(self):
        self.org_with('Gone College', sector=self.college, is_deleted=True)
        self.sign_in(self.user('Intern'))
        response = self.client.get('/api/sectors/')
        self.assertEqual(response.status_code, 200, response.data)
        rows = {row['name']: row for row in response.data['results']}
        self.assertEqual(
            rows['College'], {'id': self.college.pk, 'name': 'College', 'position': 0, 'is_active': True, 'lead_count': 1},
        )
        self.assertEqual(rows['Bank']['lead_count'], 0)
        self.assertEqual([r['name'] for r in response.data['results']], ['College', 'Bank'])

    def test_sectors_belong_to_their_workspace(self):
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin, 'b2c')
        self.assertEqual(self.client.get('/api/sectors/').data['results'], [])
        response = self.client.post('/api/sectors/', {'name': 'College'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Sector._base_manager.get(pk=response.data['id']).workspace, self.b2c)

    def test_writing_needs_the_sector_rights(self):
        self.sign_in(self.user('Viewer', 'view_lead'))
        self.assertEqual(self.client.post('/api/sectors/', {'name': 'Hotel'}, format='json').status_code, 403)
        self.sign_in(self.user('Editor', 'add_sector', 'change_sector'))
        response = self.client.post('/api/sectors/', {'name': '  Hotel '}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data['name'], response.data['position'], response.data['lead_count']), ('Hotel', 2, 0))
        patched = self.client.patch(f'/api/sectors/{self.bank.pk}/', {'is_active': False}, format='json')
        self.assertEqual((patched.status_code, patched.data['is_active']), (200, False))
        self.assertEqual(self.client.delete(f'/api/sectors/{self.bank.pk}/').status_code, 403)

    def test_names_are_unique_whatever_the_case(self):
        self.sign_in(self.admin)
        response = self.client.post('/api/sectors/', {'name': 'college'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['name'], ['There is already a sector with this name.'])
        renamed = self.client.patch(f'/api/sectors/{self.college.pk}/', {'name': 'COLLEGE'}, format='json')
        self.assertEqual(renamed.status_code, 200, renamed.data)

    def test_a_sector_in_use_is_not_deleted(self):
        self.org_with('Second College', sector=self.college)
        self.sign_in(self.admin)
        response = self.client.delete(f'/api/sectors/{self.college.pk}/')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['detail'], 'This sector is used by 2 organizations. Move them first.')
        self.assertEqual(self.client.delete(f'/api/sectors/{self.bank.pk}/').status_code, 204)
        self.assertFalse(Sector._base_manager.filter(pk=self.bank.pk).exists())

    def test_a_lead_in_the_recycle_bin_still_holds_its_sector(self):
        self.org_with('Old Bank', sector=self.bank, is_deleted=True)
        self.sign_in(self.admin)
        response = self.client.delete(f'/api/sectors/{self.bank.pk}/')
        self.assertEqual(response.data['detail'], 'This sector is used by 1 organization. Move it first.')

    def test_roles_screen_lists_the_sector_rights(self):
        self.sign_in(self.admin)
        codenames = set()
        page = 1
        while True:
            data = self.client.get('/api/permissions/', {'page': page, 'page_size': 200}).data
            codenames |= {row['codename'] for row in data['results']}
            if not data.get('next'):
                break
            page += 1
        self.assertTrue({'add_sector', 'change_sector', 'delete_sector', 'view_sector'} <= codenames)


class OrganizationFieldsTests(B2BBase):
    def test_sector_and_website_are_saved_shown_and_kept_in_history(self):
        self.sign_in(self.pranav)
        response = self.client.post('/api/leads/', {
            'full_name': 'Nabil Bank', 'sector': self.bank.pk, 'website': 'https://nabilbank.com',
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            (response.data['sector'], response.data['sector_name'], response.data['website']),
            (self.bank.pk, 'Bank', 'https://nabilbank.com'),
        )
        lead_id = response.data['id']
        edited = self.client.patch(f'/api/leads/{lead_id}/', {'sector': self.college.pk, 'website': ''}, format='json')
        self.assertEqual((edited.status_code, edited.data['sector_name']), (200, 'College'))
        rows = {
            c.note: (c.from_value, c.to_value)
            for c in LeadChange._base_manager.filter(lead_id=lead_id, field=LeadChange.Field.EDIT)
        }
        self.assertEqual(rows, {'Sector': ('Bank', 'College'), 'Website': ('https://nabilbank.com', '')})

    def test_a_sector_of_another_workspace_is_refused(self):
        with use_workspace(self.b2c.id):
            other = Sector.objects.create(name='Hotel')
        self.sign_in(self.pranav)
        response = self.client.patch(f'/api/leads/{self.org.pk}/', {'sector': other.pk}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('sector', response.data)

    def test_the_list_shows_sector_contacts_and_last_email(self):
        self.contact(self.org, 'Ram Sharma', designation='Principal', phone='9801000001', email='ram@kmc.edu.np')
        self.contact(self.org, 'Sita Rai', email='sita@kmc.edu.np')
        with use_workspace(self.ws.id):
            old = EmailLog.objects.create(
                kind='lead_email', status='sent', to_email='ram@kmc.edu.np', subject='a', body_html='', body_text='',
                lead=self.org,
            )
            failed = EmailLog.objects.create(
                kind='lead_email', status='failed', to_email='ram@kmc.edu.np', subject='b', body_html='',
                body_text='', lead=self.org,
            )
            auto = EmailLog.objects.create(
                kind='enquiry_received', status='sent', to_email='ram@kmc.edu.np', subject='c', body_html='',
                body_text='', lead=self.org,
            )
        EmailLog._base_manager.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=3))
        EmailLog._base_manager.filter(pk__in=[failed.pk, auto.pk]).update(created_at=timezone.now())
        bare = self.org_with('Global IME Bank', website='globalime.com')
        self.sign_in(self.pranav)
        rows = {row['id']: row for row in self.client.get('/api/leads/').data['results']}
        row = rows[self.org.pk]
        self.assertEqual((row['sector'], row['sector_name'], row['contacts_count']), (self.college.pk, 'College', 2))
        self.assertEqual(row['first_contact'], {
            'id': LeadContact._base_manager.get(name='Ram Sharma').pk, 'name': 'Ram Sharma',
            'designation': 'Principal', 'phone': '9801000001', 'email': 'ram@kmc.edu.np',
        })
        self.assertEqual(parse_datetime(row['last_emailed_at']), EmailLog._base_manager.get(pk=old.pk).created_at)
        bare_row = rows[bare.pk]
        self.assertEqual(
            (bare_row['sector'], bare_row['sector_name'], bare_row['website'], bare_row['contacts_count'],
             bare_row['first_contact'], bare_row['last_emailed_at']),
            (None, None, 'globalime.com', 0, None, None),
        )

    def test_the_list_needs_no_more_queries_for_more_organizations(self):
        self.sign_in(self.pranav)

        def queries():
            with CaptureQueriesContext(connection) as seen:
                self.assertEqual(self.client.get('/api/leads/').status_code, 200)
            self._last = seen.captured_queries
            return len(seen)

        self.contact(self.org, 'Ram')
        few = queries()
        for n in range(4):
            lead = self.org_with(f'College {n}', sector=self.bank)
            self.contact(lead, f'Person {n}')
            self.contact(lead, f'Other {n}')
        self.assertEqual(queries(), few, [q['sql'][:300] for q in self._last])

    def test_filters_for_sector_no_sector_no_stage_and_no_owner(self):
        with use_workspace(self.ws.id):
            called = LeadStatus.objects.create(name='Called', sort_order=2)
        no_sector = self.org_with('Hotel Yak', status=called, assigned_counselor=self.pranav)
        bank = self.org_with('NIC Asia', sector=self.bank, status=called)
        self.sign_in(self.pranav)

        def ids(**params):
            return {row['id'] for row in self.client.get('/api/leads/', params).data['results']}

        self.assertEqual(ids(sector=self.bank.pk), {bank.pk})
        self.assertEqual(ids(sector__in=f'{self.bank.pk},{self.college.pk}'), {bank.pk, self.org.pk})
        self.assertEqual(ids(sector__isnull='true'), {no_sector.pk})
        self.assertEqual(ids(sector__isnull='false'), {bank.pk, self.org.pk})
        self.assertEqual(ids(status__isnull='true'), {self.org.pk})
        self.assertEqual(ids(status__isnull='false'), {no_sector.pk, bank.pk})
        self.assertEqual(ids(assigned_counselor__isnull='true'), {self.org.pk, bank.pk})
        self.assertEqual(ids(assigned_counselor__isnull='false'), {no_sector.pk})

    def test_search_finds_an_organization_by_its_contact_people_once(self):
        self.contact(self.org, 'Ram Sharma', phone='980-1000001', email='ram@kmc.edu.np')
        self.contact(self.org, 'Ram Karki', phone='9801000002', email='karki@kmc.edu.np')
        other = self.org_with('Nabil Bank')
        self.contact(other, 'Sita Rai', email='sita@nabil.com')
        self.sign_in(self.pranav)

        def found(text):
            data = self.client.get('/api/leads/', {'search': text}).data
            self.assertEqual(data['count'], len(data['results']))
            return [row['id'] for row in data['results']]

        self.assertEqual(found('Ram'), [self.org.pk])
        self.assertEqual(found('sita@nabil'), [other.pk])
        self.assertEqual(found('9801000001'), [self.org.pk])
        self.assertEqual(found('980100000'), [self.org.pk])


class ContactTests(B2BBase):
    def url(self, lead=None, contact=None):
        base = f'/api/leads/{(lead or self.org).pk}/contacts/'
        return f'{base}{contact.pk}/' if contact else base

    def test_adding_editing_and_removing_a_contact_person(self):
        self.sign_in(self.pranav)
        added = self.client.post(self.url(), {
            'name': '  Ram Sharma ', 'designation': 'Principal', 'phone': '9801000001', 'email': 'ram@kmc.edu.np',
        }, format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.assertEqual(set(added.data), {
            'id', 'lead', 'name', 'designation', 'phone', 'email', 'no_email', 'notes', 'position',
            'created_at', 'created_by_name',
        })
        self.assertEqual(
            (added.data['lead'], added.data['name'], added.data['position'], added.data['created_by_name']),
            (self.org.pk, 'Ram Sharma', 0, 'Pranav'),
        )
        second = self.client.post(self.url(), {'name': 'Sita Rai', 'position': 7, 'lead': 999}, format='json')
        self.assertEqual((second.data['position'], second.data['lead']), (1, self.org.pk))

        listed = self.client.get(self.url())
        self.assertEqual([row['name'] for row in listed.data], ['Ram Sharma', 'Sita Rai'])
        ram = LeadContact._base_manager.get(pk=added.data['id'])
        self.assertEqual(self.client.get(self.url(contact=ram)).data['name'], 'Ram Sharma')

        edited = self.client.patch(self.url(contact=ram), {
            'designation': 'Vice principal', 'no_email': True, 'phone': '9801000001',
        }, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(self.client.put(self.url(contact=ram), {'name': 'X'}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(self.url(contact=ram)).status_code, 204)
        self.assertFalse(LeadContact._base_manager.filter(pk=ram.pk).exists())

        rows = [
            (c.note, c.from_value, c.to_value)
            for c in LeadChange._base_manager.filter(lead=self.org, field=LeadChange.Field.CONTACT).order_by('id')
        ]
        self.assertEqual(rows, [
            ('Ram Sharma', '', 'Added'),
            ('Sita Rai', '', 'Added'),
            ('Ram Sharma · Designation', 'Principal', 'Vice principal'),
            ("Ram Sharma · Don't email", 'No', 'Yes'),
            ('Ram Sharma', '', 'Removed'),
        ])

        items = self.client.get(f'/api/leads/{self.org.pk}/timeline/', {'kind': 'contact'}).data['results']
        self.assertTrue(all(item['id'].startswith('contact-') for item in items))
        shown = [(i['kind'], i['title'], i['detail'], i['by'], i['before'], i['after']) for i in items]
        self.assertEqual(sorted(shown, key=lambda s: (s[1], s[2])), sorted([
            ('contact', 'Contact person added', 'Ram Sharma', 'Pranav', None, None),
            ('contact', 'Contact person added', 'Sita Rai', 'Pranav', None, None),
            ('contact', 'Contact person edited', 'Ram Sharma', 'Pranav',
             {'Designation': 'Principal', "Don't email": 'No'}, {'Designation': 'Vice principal', "Don't email": 'Yes'}),
            ('contact', 'Contact person removed', 'Ram Sharma', 'Pranav', None, None),
        ], key=lambda s: (s[1], s[2])))

        row = next(r for r in self.client.get('/api/leads/').data['results'] if r['id'] == self.org.pk)
        self.assertEqual((row['last_activity_type'], row['last_activity_detail']), ('contact', None))

    def test_a_name_is_needed(self):
        self.sign_in(self.pranav)
        response = self.client.post(self.url(), {'name': '   ', 'email': 'x@y.com'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.data)

    def test_reading_needs_the_lead_read_right_and_writing_the_edit_right(self):
        ram = self.contact(self.org, 'Ram')
        self.sign_in(self.user('Nobody'))
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.sign_in(self.user('Viewer', 'view_lead'))
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.post(self.url(), {'name': 'Sita'}, format='json').status_code, 403)
        self.assertEqual(self.client.patch(self.url(contact=ram), {'name': 'R'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(self.url(contact=ram)).status_code, 403)

    def test_a_deleted_or_other_workspace_lead_has_no_contacts_here(self):
        self.org.is_deleted = True
        self.org.save(update_fields=['is_deleted'])
        with use_workspace(self.b2c.id):
            b2c_lead = Lead.objects.create(full_name='B2C person', phone='9800000001')
        self.sign_in(self.pranav)
        self.assertEqual(self.client.get(self.url()).status_code, 404)
        self.assertEqual(self.client.post(self.url(), {'name': 'Ram'}, format='json').status_code, 404)
        self.assertEqual(self.client.get(self.url(lead=b2c_lead)).status_code, 404)

    def test_a_contacts_phone_finds_the_organization(self):
        self.contact(self.org, 'Ram', phone='+977 980-1000001')
        self.sign_in(self.pranav)
        found = self.client.get('/api/leads/phone-match/', {'phone': '9801000001'}).data
        self.assertEqual([row['id'] for row in found], [self.org.pk])
        self.assertEqual(self.client.get('/api/leads/phone-match/', {'phone': '000001'}).data, [])
        self.assertEqual(
            self.client.get('/api/leads/phone-match/', {'phone': '9801000001', 'exclude': self.org.pk}).data, [],
        )
        refused = self.client.post('/api/leads/', {'full_name': 'KMC again', 'phone': '9801000001'}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual([row['id'] for row in refused.data['phone_match']], [self.org.pk])

    def test_transfer_takes_the_sector_of_the_same_name_and_the_contacts(self):
        self.contact(self.org, 'Ram')
        with use_workspace(self.b2c.id):
            b2c_college = Sector.objects.create(name='college')
        self.admin.workspaces.set([self.ws, self.b2c])
        self.sign_in(self.admin)
        response = self.client.post('/api/leads/transfer/', {
            'leads': [self.org.pk], 'workspace': 'b2c', 'note': 'Wrong workspace',
        }, format='json')
        self.assertEqual(response.data['moved'], [self.org.pk], response.data)
        moved = Lead._base_manager.get(pk=self.org.pk)
        self.assertEqual((moved.workspace, moved.sector), (self.b2c, b2c_college))
        self.assertEqual(LeadContact._base_manager.filter(lead=moved).count(), 1)


class NameMatchTests(B2BBase):
    def test_names_are_compared_without_pvt_ltd_and_punctuation(self):
        for raw, key in [
            ('ABC Pvt. Ltd.', 'abc'),
            ('The Himalayan Bank Limited', 'himalayan bank'),
            ('Salon & Beauty Co.', 'salon and beauty'),
            ("St. Xavier's  College", 'st xaviers college'),
            ('Tech Company Inc', 'tech'),
        ]:
            self.assertEqual(b2b.name_key(raw), key, raw)
        self.assertTrue(b2b.names_alike('abc', 'abc'))
        self.assertTrue(b2b.names_alike('nabil', 'nabil bank'))
        self.assertFalse(b2b.names_alike('nic', 'nic asia bank'))
        self.assertFalse(b2b.names_alike('', 'abc'))

    def test_name_match_finds_like_names_newest_first(self):
        model = self.org_with('KATHMANDU MODEL COLLEGE PVT. LTD.')
        inside = self.org_with('Kathmandu Model')
        self.org_with('Kat')  # too short to count inside another name
        self.org_with('Gone Kathmandu Model College', is_deleted=True)
        self.sign_in(self.pranav)

        def found(name, **params):
            response = self.client.get('/api/leads/name-match/', {'name': name, **params})
            self.assertEqual(response.status_code, 200, response.data)
            return [row['id'] for row in response.data]

        self.assertEqual(found('Kathmandu Model College'), [inside.pk, model.pk, self.org.pk])
        self.assertEqual(found('kathmandu model college', exclude=self.org.pk), [inside.pk, model.pk])
        self.assertEqual(found('Pvt Ltd'), [])
        self.assertEqual(found(''), [])
        row = self.client.get('/api/leads/name-match/', {'name': 'Kathmandu Model'}).data[0]
        self.assertIn('state', row)
        self.assertIn('reference_number', row)

    def test_at_most_five(self):
        for n in range(7):
            self.org_with(f'Everest College {n}')
        self.sign_in(self.pranav)
        self.assertEqual(len(self.client.get('/api/leads/name-match/', {'name': 'Everest College'}).data), 5)

    def test_name_match_needs_the_lead_read_right(self):
        self.sign_in(self.user('Nobody'))
        self.assertEqual(self.client.get('/api/leads/name-match/', {'name': 'Kathmandu'}).status_code, 403)


class ContactEmailTests(B2BBase):
    BODY = {'subject': 'Training proposal', 'body': '<p>Dear {{name}}</p>'}

    def logs(self):
        return list(EmailLog._base_manager.filter(kind='lead_email').order_by('id').values_list('lead_id', 'to_email'))

    def test_one_email_to_a_contact_person_is_not_saved_on_the_organization(self):
        self.contact(self.org, 'Ram', email='Ram@KMC.edu.np')
        self.sign_in(self.pranav)
        url = f'/api/leads/{self.org.pk}/send-email/'
        response = self.client.post(url, {**self.BODY, 'to': 'ram@kmc.edu.np'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.org.refresh_from_db()
        self.assertFalse(self.org.email)
        response = self.client.post(url, {**self.BODY, 'to': 'office@kmc.edu.np'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.org.refresh_from_db()
        self.assertEqual(self.org.email, 'office@kmc.edu.np')
        # Once the organization has an email, any address can still be typed.
        self.client.post(url, {**self.BODY, 'to': 'someone@else.com'}, format='json')
        self.assertEqual([to for _, to in self.logs()], ['ram@kmc.edu.np', 'office@kmc.edu.np', 'someone@else.com'])
        self.org.refresh_from_db()
        self.assertEqual(self.org.email, 'office@kmc.edu.np')

    def test_bulk_email_goes_to_the_first_contact_who_may_be_emailed(self):
        own = self.org_with('Nabil Bank', email='info@nabil.com')
        self.contact(own, 'Sita', email='sita@nabil.com')
        self.contact(self.org, 'No mail', email='')
        self.contact(self.org, 'Ram', email='ram@kmc.edu.np', no_email=True)
        self.contact(self.org, 'Hari', email='hari@kmc.edu.np')
        only_no_email = self.org_with('Hotel Yak')
        self.contact(only_no_email, 'Gita', email='gita@yak.com', no_email=True)
        self.sign_in(self.pranav)
        leads = [own.pk, self.org.pk, only_no_email.pk]
        check = self.client.post('/api/leads/bulk-email/', {'leads': leads, 'dry_run': True, **self.BODY}, format='json')
        self.assertEqual(check.status_code, 200, check.data)
        self.assertEqual(check.data['sending'], 2)
        self.assertEqual([row['id'] for row in check.data['no_email']], [only_no_email.pk])
        sent = self.client.post('/api/leads/bulk-email/', {'leads': leads, **self.BODY}, format='json')
        self.assertEqual(sent.status_code, 201, sent.data)
        self.assertEqual(sent.data['sent'], 2)
        self.assertEqual([row['id'] for row in sent.data['skipped']], [only_no_email.pk])
        self.assertEqual(self.logs(), [(own.pk, 'info@nabil.com'), (self.org.pk, 'hari@kmc.edu.np')])

    def test_the_list_shows_when_it_was_last_emailed(self):
        self.contact(self.org, 'Hari', email='hari@kmc.edu.np')
        self.sign_in(self.pranav)
        self.client.post('/api/leads/bulk-email/', {'leads': [self.org.pk], **self.BODY}, format='json')
        row = next(r for r in self.client.get('/api/leads/').data['results'] if r['id'] == self.org.pk)
        self.assertIsNotNone(row['last_emailed_at'])


class StageCountTests(B2BBase):
    def test_every_active_stage_is_counted_with_the_lists_filters(self):
        with use_workspace(self.ws.id):
            new = LeadStatus.objects.create(name='New', sort_order=1)
            called = LeadStatus.objects.create(name='Called', sort_order=2)
            LeadStatus.objects.create(name='Old stage', sort_order=3, is_active=False)
            done = LeadStatus.objects.create(name='Completed', sort_order=4, is_final=True)
        self.org_with('A', status=new, sector=self.bank)
        self.org_with('B', status=new)
        self.org_with('C', status=called, sector=self.bank)
        self.org_with('D', status=called, is_deleted=True)
        self.org_with('E', status=called, is_archived=True)
        with use_workspace(self.b2c.id):
            Lead.objects.create(full_name='B2C', phone='9800000001')
        self.sign_in(self.pranav)
        response = self.client.get('/api/leads/stage-counts/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data, [
            {'status': new.pk, 'count': 2}, {'status': called.pk, 'count': 1}, {'status': done.pk, 'count': 0},
            {'status': None, 'count': 1},
        ])
        by_sector = self.client.get('/api/leads/stage-counts/', {'sector': self.bank.pk, 'ordering': '-last_any_at'})
        self.assertEqual(by_sector.data, [
            {'status': new.pk, 'count': 1}, {'status': called.pk, 'count': 1}, {'status': done.pk, 'count': 0},
            {'status': None, 'count': 0},
        ])
        self.contact(self.org, 'Ram Sharma')
        self.contact(self.org, 'Ram Karki')
        searched = self.client.get('/api/leads/stage-counts/', {'search': 'Ram'}).data
        self.assertEqual(searched[-1], {'status': None, 'count': 1})

    def test_stage_counts_need_the_lead_read_right(self):
        self.sign_in(self.user('Nobody'))
        self.assertEqual(self.client.get('/api/leads/stage-counts/').status_code, 403)


class B2BSetupTests(APITestCase):
    def setUp(self):
        patcher = mock.patch('apps.live.events._group_send')
        patcher.start()
        self.addCleanup(patcher.stop)

    def rows(self, ws):
        return (
            list(Sector._base_manager.filter(workspace=ws).values_list('name', flat=True)),
            list(LeadStatus._base_manager.filter(workspace=ws).order_by('sort_order').values_list(
                'name', 'color', 'sort_order', 'is_final',
            )),
            list(LeadAction._base_manager.filter(workspace=ws).order_by('position', 'id').values_list(
                'name', 'kind', 'show_on_leads',
            )),
        )

    def test_setup_adds_the_sectors_stages_and_outcomes_once(self):
        ws = Workspace.objects.create(name='B2B', slug='b2b')
        self.assertEqual(b2b.ensure_b2b_setup(ws), 16 + 8 + 8)
        sectors, stages, outcomes = self.rows(ws)
        self.assertEqual(sectors, b2b.SECTORS)
        self.assertEqual(stages[0], ('New', '#64748b', 1, False))
        self.assertEqual(stages[-2:], [('Completed', '#15803d', 7, True), ('Not interested', '#ef4444', 8, True)])
        self.assertEqual([name for name, _, _, _ in stages], [name for name, _, _ in b2b.STAGES])
        self.assertEqual(outcomes, [(name, '', False) for name in b2b.OUTCOMES])
        self.assertEqual(b2b.ensure_b2b_setup(ws), 0)
        self.assertEqual(self.rows(ws), (sectors, stages, outcomes))

    def test_setup_keeps_what_is_there(self):
        ws = Workspace.objects.create(name='B2B', slug='b2b')
        with use_workspace(ws.id):
            bank = Sector.objects.create(name='BANK', position=0, is_active=False)
            called = LeadStatus.objects.create(name='called', color='#000000', sort_order=40)
            busy = LeadAction.objects.create(name='busy', show_on_leads=True)
        b2b.ensure_b2b_setup(ws)
        sectors, stages, outcomes = self.rows(ws)
        self.assertEqual(len(sectors), 16)
        bank.refresh_from_db()
        called.refresh_from_db()
        busy.refresh_from_db()
        self.assertEqual((bank.name, bank.is_active), ('BANK', False))
        self.assertEqual((called.name, called.color, called.sort_order), ('called', '#000000', 40))
        self.assertEqual((busy.name, busy.show_on_leads), ('busy', True))
        self.assertEqual(len(stages), 8)
        self.assertEqual(len(outcomes), 8)

    def test_a_new_workspace_named_b2b_gets_the_setup(self):
        admin = User.objects.create_user(email='admin@setup.test', name='Admin', password='x', is_staff=True)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(admin)}')
        response = self.client.post('/api/workspaces/', {'name': 'B2B'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        ws = Workspace.objects.get(pk=response.data['id'])
        self.assertEqual(ws.slug, 'b2b')
        self.assertEqual([len(part) for part in self.rows(ws)], [16, 8, 8])
        other = Workspace.objects.get(pk=self.client.post('/api/workspaces/', {'name': 'Corporate'}, format='json').data['id'])
        self.assertEqual([len(part) for part in self.rows(other)], [0, 0, 0])

    def test_the_data_migration_sets_up_an_existing_b2b_workspace_and_gives_rights(self):
        migration = importlib.import_module('apps.lead.migrations.0071_b2b_setup')
        state = MigrationExecutor(connection).loader.project_state(('lead', '0071_b2b_setup'))
        ws = Workspace.objects.create(name='B2B', slug='b2b')
        migration.b2b_setup(state.apps, None)
        migration.b2b_setup(state.apps, None)
        self.assertEqual([len(part) for part in self.rows(ws)], [16, 8, 8])
        self.assertEqual(migration.SECTORS, b2b.SECTORS)
        self.assertEqual(migration.STAGES, b2b.STAGES)
        self.assertEqual(migration.OUTCOMES, b2b.OUTCOMES)

        role = Group.objects.create(name='Sources only')
        role.permissions.add(*rights('view_leadsource', 'change_leadsource'))
        migration.give_rights(state.apps, None)
        self.assertEqual(
            set(role.permissions.filter(codename__endswith='_sector').values_list('codename', flat=True)),
            {'view_sector', 'change_sector'},
        )

    def test_copying_a_workspace_setup_copies_its_sectors(self):
        from apps.workspace import manage

        source = Workspace.objects.create(name='B2B', slug='b2b')
        b2b.ensure_b2b_setup(source)
        target = Workspace.objects.create(name='B2B two', slug='b2b-two')
        manage.copy_setup(source, target)
        self.assertEqual(self.rows(target)[0], b2b.SECTORS)
