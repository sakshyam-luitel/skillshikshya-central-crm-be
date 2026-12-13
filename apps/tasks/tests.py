"""The Bucket list: tasks shared by every workspace."""
import contextlib
import shutil
import tempfile
from datetime import date, datetime, time, timedelta
from unittest import mock

from django.core import mail
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from apps.global_config.testing import give_rights
from apps.lead.followup_time import NEPAL
from apps.lead.models import Notification
from apps.lead.test_flow_leads import FlowTestCase
from apps.lead.timeline import lead_timeline
from apps.live import events
from apps.tasks import rights, services
from apps.tasks import tasks as jobs
from apps.tasks.models import Task, TaskAssignee, TaskAttachment, TaskBucket, TaskEvent, TaskLabel, TaskPrefs
from apps.workspace.models import Workspace

Kind = TaskEvent.Kind
FAR = date(2027, 1, 15)  # a Friday, well ahead


def _at(day, hour, minute=0):
    """A Nepal moment, for patching timezone.now."""
    return datetime.combine(day, time(hour, minute), tzinfo=NEPAL)


class TaskTestCase(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.boss = self._user(name='Boss')
        self.mina = self._user(name='Mina')
        self.sita = self._user(name='Sita')
        self.ram = self._user(name='Ram')
        self.sent = []
        patcher = mock.patch.object(
            events, '_group_send', side_effect=lambda group, kind, data: self.sent.append((group, kind, data)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _task(self, creator=None, *, assignees=(), watchers=(), checklist=(), **fields):
        fields.setdefault('title', 'Call the Ilam college')
        data = {**fields, 'assignees': [u.pk for u in assignees], 'watchers': [u.pk for u in watchers]}
        return services.create_task(data, creator or self.boss, checklist=checklist)

    def _notes(self, user, kind=None):
        rows = Notification._base_manager.filter(recipient=user)
        return list(rows.filter(kind=kind) if kind else rows)

    def _patch(self, task, data, user):
        self._as(user)
        return self.client.patch(f'/api/tasks/{task.pk}/', data, format='json')

    @contextlib.contextmanager
    def _emails(self):
        """Run what waits for the commit, and send queued emails at once (locmem)."""
        with mock.patch.object(jobs.send_task_email_task, 'delay', side_effect=jobs.send_task_email_task):
            with self.captureOnCommitCallbacks(execute=True):
                yield


class VisibilityTests(TaskTestCase):
    def test_creator_assignee_and_watcher_see_it_others_do_not(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        for user in (self.boss, self.mina, self.sita):
            self._as(user)
            self.assertEqual(self.client.get(f'/api/tasks/{task.pk}/').status_code, 200, user.name)
            ids = [r['id'] for r in self.client.get('/api/tasks/?view=all').data['results']]
            self.assertIn(task.pk, ids)
        self._as(self.ram)
        self.assertEqual(self.client.get(f'/api/tasks/{task.pk}/').status_code, 404)
        self.assertEqual(self.client.get('/api/tasks/?view=all').data['count'], 0)
        self.assertEqual(self._patch(task, {'status': 'done'}, self.ram).status_code, 404)

    def test_view_all_tasks_sees_every_task_and_change_all_tasks_edits_it(self):
        task = self._task(assignees=[self.mina])
        viewer = give_rights(self.ram, 'tasks.view_all_tasks')
        self.client.force_authenticate(viewer)
        response = self.client.get(f'/api/tasks/{task.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['my_role'], 'manager')
        self.assertFalse(response.data['can_edit'])
        self.assertEqual(self.client.patch(f'/api/tasks/{task.pk}/', {'title': 'X'}, format='json').status_code, 403)

        editor = give_rights(self.sita, 'tasks.change_all_tasks')
        self.client.force_authenticate(editor)
        response = self.client.patch(f'/api/tasks/{task.pk}/', {'title': 'New title'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['can_edit'])
        self.assertEqual(self.client.delete(f'/api/tasks/{task.pk}/').status_code, 204)

    def test_only_full_edit_deletes(self):
        task = self._task(assignees=[self.mina])
        self._as(self.mina)
        self.assertEqual(self.client.delete(f'/api/tasks/{task.pk}/').status_code, 403)
        self._as(self.boss)
        self.assertEqual(self.client.delete(f'/api/tasks/{task.pk}/').status_code, 204)
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

    def test_staff_see_and_edit_everything(self):
        task = self._task(assignees=[self.mina])
        self._as(self.admin)
        response = self.client.get(f'/api/tasks/{task.pk}/')
        self.assertEqual(response.data['my_role'], 'manager')
        self.assertTrue(response.data['can_edit'])

    def test_the_views(self):
        mine = self._task(self.mina, title='Personal')                       # mine: no assignees
        given = self._task(self.boss, title='Given', assignees=[self.mina])  # mine: assigned
        gave = self._task(self.mina, title='Gave', assignees=[self.sita])    # created
        both = self._task(self.mina, title='Both', assignees=[self.mina, self.sita])
        watching = self._task(self.boss, title='Watching', watchers=[self.mina])
        self._as(self.mina)

        def ids(view):
            return {r['id'] for r in self.client.get(f'/api/tasks/?view={view}&page_size=100').data['results']}

        self.assertEqual(ids('mine'), {mine.pk, given.pk, both.pk})
        self.assertEqual({r['id'] for r in self.client.get('/api/tasks/').data['results']}, ids('mine'))
        self.assertEqual(ids('created'), {gave.pk, both.pk})
        self.assertEqual(ids('watching'), {watching.pk})
        self.assertEqual(ids('all'), {mine.pk, given.pk, gave.pk, both.pk, watching.pk})
        self.assertEqual(self.client.get('/api/tasks/?view=nope').status_code, 400)

    def test_filters_search_and_smart_order(self):
        today = services.nepal_today()
        late = self._task(title='Late one', due_date=today - timedelta(days=2), priority='low')
        urgent = self._task(title='Urgent soon', due_date=today + timedelta(days=3), priority='urgent')
        normal = self._task(title='Normal soon', due_date=today + timedelta(days=3))
        undated = self._task(title='No date', checklist=['Book the hall'])
        done = self._task(title='Finished', status='done', due_date=today - timedelta(days=5))
        self._as(self.boss)
        rows = self.client.get('/api/tasks/?page_size=100').data['results']
        self.assertEqual([r['id'] for r in rows], [late.pk, urgent.pk, normal.pk, undated.pk, done.pk])
        self.assertTrue(rows[0]['is_overdue'])
        self.assertFalse(rows[-1]['is_overdue'])

        def ids(query):
            return [r['id'] for r in self.client.get(f'/api/tasks/?page_size=100&{query}').data['results']]

        self.assertEqual(ids('due=overdue'), [late.pk])
        self.assertEqual(set(ids('due=week')), {urgent.pk, normal.pk})
        self.assertEqual(ids('due=none'), [undated.pk])
        self.assertEqual(ids('open=false'), [done.pk])
        self.assertEqual(ids('priority__in=urgent,low'), [late.pk, urgent.pk])
        self.assertEqual(ids('search=hall'), [undated.pk])
        self.assertEqual(ids('ordering=priority')[0], urgent.pk)


class AssigneeLimitTests(TaskTestCase):
    def test_an_assignee_changes_the_status_and_progress_not_the_rest(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        response = self._patch(task, {'status': 'in_progress', 'progress': 30}, self.mina)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['my_role'], 'assignee')
        self.assertTrue(response.data['can_update'])
        self.assertFalse(response.data['can_edit'])
        for data in ({'title': 'Mine now'}, {'due_date': '2027-02-01'}, {'priority': 'urgent'},
                     {'assignees': [self.mina.pk, self.ram.pk]}):
            response = self._patch(task, data, self.mina)
            self.assertEqual(response.status_code, 403, data)
            self.assertEqual(response.data['detail'], rights.NOT_YOURS)
        # The same value sent back is no change.
        self.assertEqual(self._patch(task, {'title': task.title, 'status': 'waiting'}, self.mina).status_code, 200)

    def test_an_assignee_adds_watchers_but_takes_off_only_themselves(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        response = self._patch(task, {'watchers': [self.sita.pk, self.ram.pk]}, self.mina)
        self.assertEqual(response.status_code, 200, response.data)
        response = self._patch(task, {'watchers': [self.ram.pk]}, self.mina)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['detail'], 'You can add watchers, or take yourself off.')

    def test_a_watcher_only_comments_adds_files_and_leaves(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita, self.ram])
        self.assertEqual(self._patch(task, {'status': 'done'}, self.sita).status_code, 403)
        response = self._patch(task, {'watchers': [self.sita.pk]}, self.sita)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['detail'], 'You can only take yourself off the watchers.')
        self._as(self.sita)
        self.assertEqual(self.client.post(f'/api/tasks/{task.pk}/checklist/', {'text': 'x'}).status_code, 403)
        self.assertEqual(self.client.post(f'/api/tasks/{task.pk}/comments/', {'body': 'Noted'}).status_code, 201)
        self.assertEqual(self._patch(task, {'watchers': [self.ram.pk]}, self.sita).status_code, 200)
        self._as(self.sita)
        self.assertEqual(self.client.get(f'/api/tasks/{task.pk}/').status_code, 404)

    def test_comments_are_changed_by_their_author_and_deleted_by_full_edit(self):
        task = self._task(assignees=[self.mina])
        self._as(self.mina)
        comment = self.client.post(f'/api/tasks/{task.pk}/comments/', {'body': 'On it'}, format='json').data
        url = f'/api/tasks/{task.pk}/comments/{comment["id"]}/'
        self._as(self.boss)
        self.assertEqual(self.client.patch(url, {'body': 'Not yours'}, format='json').status_code, 403)
        self._as(self.mina)
        response = self.client.patch(url, {'body': 'On it today'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.data['edited_at'])
        self._as(self.boss)
        self.assertEqual(self.client.delete(url).status_code, 204)
        kinds = list(task.events.values_list('kind', flat=True))
        self.assertIn(Kind.COMMENT_EDITED, kinds)
        self.assertIn(Kind.COMMENT_DELETED, kinds)


class WritingTests(TaskTestCase):
    def test_create_through_the_api_with_a_checklist_and_history(self):
        label = TaskLabel.objects.create(name='Trip')
        bucket = TaskBucket.objects.create(name='Ilam trip')
        self._as(self.boss)
        response = self.client.post('/api/tasks/', {
            'title': 'Book the bus', 'priority': 'high', 'due_date': '2027-01-15', 'due_time': '15:00',
            'assignees': [self.mina.pk, self.sita.pk], 'labels': [label.pk], 'bucket': bucket.pk,
            'checklist': ['Call two companies', '', 'Pay the advance'],
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertEqual(data['checklist_total'], 2)
        self.assertEqual(data['bucket_name'], 'Ilam trip')
        self.assertEqual(data['labels'], [{'id': label.pk, 'name': 'Trip', 'color': 'slate'}])
        self.assertEqual({a['name'] for a in data['assignees']}, {'Mina', 'Sita'})
        self.assertEqual(data['created_by_name'], 'Boss')
        self.assertEqual(data['my_role'], 'creator')
        history = self.client.get(f'/api/tasks/{data["id"]}/history/').data
        kinds = [h['kind'] for h in history]
        self.assertIn('created', kinds)
        self.assertEqual(sorted(h['after'] for h in history if h['kind'] == 'assigned'), ['Mina', 'Sita'])
        self.assertIn('label_added', kinds)

    def test_every_change_is_one_event_with_readable_text(self):
        task = self._task(assignees=[self.mina])
        response = self._patch(task, {
            'priority': 'high', 'due_date': '2027-01-15', 'due_time': '15:00', 'assignees': [self.sita.pk],
        }, self.boss)
        self.assertEqual(response.status_code, 200, response.data)
        history = self.client.get(f'/api/tasks/{task.pk}/history/').data
        self.assertEqual(history[0]['actor_name'], 'Boss')  # newest first
        self.assertEqual(history[-1]['kind'], 'created')
        by_kind = {}
        for h in history:
            by_kind.setdefault(h['kind'], h)
        self.assertEqual((by_kind['priority']['before'], by_kind['priority']['after']), ('Normal', 'High'))
        self.assertEqual(by_kind['due']['after'], '15 Jan 2027 3:00 PM')
        self.assertEqual(by_kind['unassigned']['before'], 'Mina')
        self.assertEqual(by_kind['assigned']['after'], 'Sita')

    def test_due_time_needs_a_date_and_a_reminder_must_be_ahead(self):
        self._as(self.boss)
        response = self.client.post('/api/tasks/', {'title': 'X', 'due_time': '10:00'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['due_time'], ['Pick the date first.'])
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        response = self.client.post('/api/tasks/', {'title': 'X', 'remind_at': past}, format='json')
        self.assertEqual(response.data['remind_at'], ['Pick a time ahead.'])

    def test_changing_the_deadline_or_reminder_clears_what_was_sent(self):
        task = self._task(due_date=FAR, remind_at=timezone.now() + timedelta(days=1))
        Task.objects.filter(pk=task.pk).update(overdue_notified_at=timezone.now(), reminded_at=timezone.now())
        self._patch(task, {'due_date': '2027-01-16', 'remind_at': (timezone.now() + timedelta(days=2)).isoformat()},
                    self.boss)
        task.refresh_from_db()
        self.assertIsNone(task.overdue_notified_at)
        self.assertIsNone(task.reminded_at)

    def test_seen_duplicate_people_and_prefs(self):
        task = self._task(assignees=[self.mina], checklist=['One'])
        task.checklist.update(is_done=True)
        self._as(self.mina)
        self.assertEqual(self.client.get('/api/tasks/badge/').data['new'], 1)
        self.assertTrue(self.client.get('/api/tasks/').data['results'][0]['is_new'])
        self.assertFalse(self.client.get(f'/api/tasks/{task.pk}/').data['is_new'])
        self.assertEqual(self.client.get('/api/tasks/badge/').data['new'], 0)
        self.assertEqual(self.client.post(f'/api/tasks/{task.pk}/seen/').status_code, 204)

        response = self.client.post(f'/api/tasks/{task.pk}/duplicate/')
        self.assertEqual(response.status_code, 201)
        copy = Task.objects.get(pk=response.data['id'])
        self.assertEqual(copy.created_by, self.mina)
        self.assertEqual(copy.status, 'todo')
        self.assertEqual(list(copy.checklist.values_list('text', 'is_done')), [('One', False)])

        self.ram.is_active = False
        self.ram.save()
        names = [p['name'] for p in self.client.get('/api/tasks/people/').data]
        self.assertIn('Mina', names)
        self.assertNotIn('Ram', names)
        self.assertEqual(names, sorted(names))

        self.assertEqual(self.client.get('/api/tasks/prefs/').data, {
            'email_on_assign': True, 'email_on_due': True, 'daily_summary': True,
        })
        self.client.patch('/api/tasks/prefs/', {'daily_summary': False}, format='json')
        self.assertFalse(TaskPrefs.objects.get(user=self.mina).daily_summary)

    def test_a_lead_must_be_in_a_workspace_you_can_open(self):
        lead = self._lead(self.ktm, full_name='Hari')
        self.mina.workspaces.set(Workspace.objects.filter(slug='masterclass'))
        self._as(self.mina)
        response = self.client.post('/api/tasks/', {'title': 'X', 'lead': lead.pk}, format='json',
                                    HTTP_X_WORKSPACE='masterclass')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['lead'], ["You can't open this lead's workspace."])
        self._as(self.boss)
        response = self.client.post('/api/tasks/', {'title': 'X', 'lead': lead.pk}, format='json',
                                    HTTP_X_WORKSPACE='masterclass')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['lead_name'], 'Hari')
        self.assertEqual(response.data['lead_workspace'], 'b2c')


class NotificationTests(TaskTestCase):
    def test_assigning_tells_each_new_assignee_but_not_the_actor(self):
        self._as(self.boss)
        self.client.post('/api/tasks/', {
            'title': 'Book the bus', 'due_date': '2027-01-15', 'assignees': [self.boss.pk, self.mina.pk],
        }, format='json')
        note, = self._notes(self.mina)
        self.assertEqual(note.kind, 'task_assigned')
        self.assertEqual(note.title, 'Boss gave you a task')
        self.assertEqual(note.message, 'Book the bus · due 15 Jan 2027')
        self.assertIsNone(note.workspace_id)
        self.assertTrue(note.link.startswith('/tasks?task='))
        self.assertEqual(self._notes(self.boss), [])

    def test_status_changes(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        self._patch(task, {'status': 'in_progress'}, self.mina)
        self.assertEqual(self._notes(self.boss, 'task_status')[0].title, 'Mina moved a task to In progress')
        self.assertEqual(len(self._notes(self.sita, 'task_status')), 1)
        self.assertEqual(self._notes(self.mina, 'task_status'), [])

        self._patch(task, {'status': 'done'}, self.mina)
        self.assertEqual(self._notes(self.boss, 'task_done')[0].title, 'Mina finished a task')
        self.assertEqual(len(self._notes(self.sita, 'task_done')), 1)
        self.assertEqual(self._notes(self.mina, 'task_done'), [])

        self._patch(task, {'status': 'todo'}, self.boss)
        self.assertEqual(self._notes(self.mina, 'task_reopened')[0].title, 'Boss reopened a task')
        self.assertEqual(len(self._notes(self.sita, 'task_reopened')), 1)
        self.assertEqual(self._notes(self.boss, 'task_reopened'), [])

        # The creator moving their own task tells nobody.
        self._patch(task, {'status': 'waiting'}, self.boss)
        self.assertEqual(len(self._notes(self.sita, 'task_status')), 1)

    def test_deadline_changed_tells_the_assignees(self):
        task = self._task(assignees=[self.mina], due_date=FAR)
        self._patch(task, {'due_date': '2027-01-20', 'due_time': '09:30'}, self.boss)
        note, = self._notes(self.mina, 'task_due_changed')
        self.assertEqual((note.title, note.message), ('Deadline changed', 'Call the Ilam college: 20 Jan 2027 9:30 AM'))
        self.assertEqual(self._notes(self.boss, 'task_due_changed'), [])

    def test_comments_and_mentions(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        self._as(self.mina)
        response = self.client.post(f'/api/tasks/{task.pk}/comments/', {
            'body': 'Bus booked, Ram please pay', 'mentions': [self.ram.pk, self.sita.pk],
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual({m['name'] for m in response.data['mentions']}, {'Ram', 'Sita'})
        self.assertEqual(self._notes(self.ram, 'task_mentioned')[0].title, 'Mina mentioned you')
        self.assertEqual(self._notes(self.ram, 'task_mentioned')[0].message,
                         'Call the Ilam college: Bus booked, Ram please pay')
        self.assertEqual(len(self._notes(self.sita, 'task_mentioned')), 1)
        self.assertEqual(self._notes(self.sita, 'task_comment'), [])  # told once, as mentioned
        self.assertEqual(self._notes(self.boss, 'task_comment')[0].message, 'Mina: Bus booked, Ram please pay')
        self.assertEqual(self._notes(self.mina, 'task_comment') + self._notes(self.mina, 'task_mentioned'), [])
        # Ram was not on the task: he watches it now, so he can open it.
        self.assertIn(self.ram, task.watchers.all())
        self._as(self.ram)
        self.assertEqual(self.client.get(f'/api/tasks/{task.pk}/').status_code, 200)

    def test_a_task_notification_shows_in_every_workspaces_bell(self):
        self._task(assignees=[self.mina])
        b2c_only = Notification.objects.create(
            workspace=Workspace.objects.get(slug='b2c'), recipient=self.mina, title='B2C', message='-',
        )
        # Signed in for real: the request picks its workspace (X-Workspace).
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.mina)}')
        for slug in ('b2c', 'masterclass'):
            rows = self.client.get('/api/notifications/', HTTP_X_WORKSPACE=slug).data['results']
            self.assertIn('task_assigned', [r['kind'] for r in rows], slug)
        rows = self.client.get('/api/notifications/', HTTP_X_WORKSPACE='masterclass').data['results']
        self.assertNotIn(b2c_only.pk, [r['id'] for r in rows])
        count = self.client.get('/api/notifications/unread_count/', HTTP_X_WORKSPACE='masterclass').data
        self.assertEqual(count, {'unread_count': 1})
        self.client.post('/api/notifications/mark_all_read/', HTTP_X_WORKSPACE='masterclass')
        self.assertTrue(self._notes(self.mina, 'task_assigned')[0].is_read)
        self.assertFalse(Notification._base_manager.get(pk=b2c_only.pk).is_read)
        note = self._notes(self.mina, 'task_assigned')[0]
        note.is_read = False
        note.save()
        response = self.client.post(f'/api/notifications/{note.pk}/mark_read/', HTTP_X_WORKSPACE='b2c')
        self.assertEqual(response.status_code, 200)

    def test_a_task_notification_is_live_in_every_workspace(self):
        with self.captureOnCommitCallbacks(execute=True):
            task = self._task(assignees=[self.mina])
        notes = [(group, data) for group, kind, data in self.sent if kind == 'live.notify']
        self.assertEqual([g for g, _ in notes], [f'live.user.{self.mina.pk}'])
        changes = [(group, data) for group, kind, data in self.sent if kind == 'live.changes']
        self.assertTrue(changes)
        self.assertTrue(all(group == events.ALL_GROUP for group, _ in changes))
        self.assertIn(task.pk, [i['id'] for _, data in changes for i in data['items'] if i['kind'] == 'task'])

        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            TaskBucket.objects.create(name='Marketing')
        self.assertEqual(self.sent[0][2]['items'][0]['kind'], 'task_config')

    def test_the_bell_queries_a_workspace_note_in_its_own_workspace_only(self):
        self.assertEqual(events.user_all_group(5), 'live.user.5')
        with self.captureOnCommitCallbacks(execute=True):
            events.notify_user(5, 7, {'t': 'notify'})
            events.notify_user(5, None, {'t': 'notify'})
        self.assertEqual([g for g, _, _ in self.sent], ['live.user.5.ws.7', 'live.user.5'])


class RepeatTests(TaskTestCase):
    def test_done_makes_the_next_occurrence(self):
        label = TaskLabel.objects.create(name='Weekly')
        remind = datetime.combine(FAR, time(9), tzinfo=NEPAL)
        task = self._task(
            assignees=[self.mina], watchers=[self.sita], checklist=['Count the stock'], repeat='weekly',
            due_date=FAR, start_date=FAR - timedelta(days=1), remind_at=remind, priority='high',
        )
        task.labels.add(label)
        task.checklist.update(is_done=True)
        response = self._patch(task, {'status': 'done'}, self.mina)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'done')
        nxt = Task.objects.get(pk=response.data['next_task'])
        self.assertEqual(nxt.repeated_from, task)
        self.assertEqual(nxt.status, 'todo')
        self.assertEqual(nxt.created_by, self.boss)
        self.assertEqual(nxt.due_date, FAR + timedelta(days=7))
        self.assertEqual(nxt.start_date, FAR + timedelta(days=6))
        self.assertEqual(nxt.remind_at, remind + timedelta(days=7))
        self.assertEqual(nxt.priority, 'high')
        self.assertEqual(list(nxt.assignments.values_list('user', flat=True)), [self.mina.pk])
        self.assertEqual(list(nxt.watchers.all()), [self.sita])
        self.assertEqual(list(nxt.labels.all()), [label])
        self.assertEqual(list(nxt.checklist.values_list('text', 'is_done')), [('Count the stock', False)])
        self.assertEqual(nxt.progress, 0)
        self.assertTrue(task.events.filter(kind=Kind.REPEATED, note=f'Next task #{nxt.pk}').exists())
        self.assertTrue(nxt.events.filter(kind=Kind.REPEATED, note=f'Repeats task #{task.pk}').exists())
        # Reopened and done again: the next one is already there.
        self._patch(task, {'status': 'todo'}, self.boss)
        response = self._patch(task, {'status': 'done'}, self.boss)
        self.assertNotIn('next_task', response.data)
        self.assertEqual(task.repeats.count(), 1)

    def test_the_steps(self):
        self.assertEqual(services.next_day(FAR, 'daily'), date(2027, 1, 16))
        self.assertEqual(services.next_day(FAR, 'weekdays'), date(2027, 1, 17))  # Saturday is the day off
        self.assertEqual(services.next_day(date(2027, 1, 14), 'weekdays'), FAR)
        self.assertEqual(services.next_day(date(2027, 1, 31), 'monthly'), date(2027, 2, 28))
        self.assertEqual(services.next_day(date(2027, 12, 15), 'monthly'), date(2028, 1, 15))

    def test_with_no_deadline_the_step_counts_from_today(self):
        task = self._task(repeat='daily')
        nxt = Task.objects.get(pk=self._patch(task, {'status': 'done'}, self.boss).data['next_task'])
        self.assertEqual(nxt.due_date, services.nepal_today() + timedelta(days=1))

    def test_a_task_that_does_not_repeat_makes_nothing(self):
        task = self._task()
        response = self._patch(task, {'status': 'done'}, self.boss)
        self.assertNotIn('next_task', response.data)
        self.assertEqual(Task.objects.count(), 1)


class ProgressTests(TaskTestCase):
    def test_the_checklist_drives_progress(self):
        task = self._task(assignees=[self.mina], checklist=['a', 'b', 'c', 'd'])
        self._as(self.mina)
        items = self.client.get(f'/api/tasks/{task.pk}/checklist/').data
        self.assertEqual([i['text'] for i in items], ['a', 'b', 'c', 'd'])
        response = self.client.patch(f'/api/tasks/{task.pk}/checklist/{items[0]["id"]}/', {'is_done': True},
                                     format='json')
        self.assertEqual(response.data['done_by_name'], 'Mina')
        task.refresh_from_db()
        self.assertEqual(task.progress, 25)
        response = self._patch(task, {'progress': 80}, self.mina)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['progress'], ['Progress follows the checklist.'])

        self._as(self.mina)
        self.client.post(f'/api/tasks/{task.pk}/checklist/', {'text': 'e'}, format='json')
        task.refresh_from_db()
        self.assertEqual(task.progress, 20)
        self.client.delete(f'/api/tasks/{task.pk}/checklist/{items[3]["id"]}/')
        task.refresh_from_db()
        self.assertEqual(task.progress, 25)

        self.assertEqual(self._patch(task, {'status': 'done'}, self.mina).data['progress'], 100)
        self._as(self.mina)
        self.client.patch(f'/api/tasks/{task.pk}/checklist/{items[1]["id"]}/', {'is_done': True}, format='json')
        task.refresh_from_db()
        self.assertEqual(task.progress, 100)  # a done task stays at 100
        self.assertEqual(self._patch(task, {'status': 'in_progress'}, self.mina).data['progress'], 50)
        kinds = list(task.events.values_list('kind', flat=True))
        self.assertIn(Kind.CHECKLIST_DONE, kinds)
        self.assertIn(Kind.CHECKLIST_ADDED, kinds)
        self.assertIn(Kind.CHECKLIST_REMOVED, kinds)
        self.assertIn(Kind.REOPENED, kinds)

    def test_without_a_checklist_reopening_brings_back_the_progress_set(self):
        task = self._task(assignees=[self.mina])
        self._patch(task, {'progress': 40}, self.mina)
        self.assertEqual(self._patch(task, {'status': 'done'}, self.mina).data['progress'], 100)
        task.refresh_from_db()
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(task.completed_by, self.mina)
        response = self._patch(task, {'status': 'todo'}, self.boss)
        self.assertEqual(response.data['progress'], 40)
        self.assertIsNone(response.data['completed_at'])

    def test_reorder(self):
        task = self._task(assignees=[self.mina], checklist=['a', 'b', 'c'])
        ids = list(task.checklist.values_list('pk', flat=True))
        self._as(self.mina)
        url = f'/api/tasks/{task.pk}/checklist/reorder/'
        response = self.client.post(url, {'ids': ids[::-1]}, format='json')
        self.assertEqual([i['text'] for i in response.data], ['c', 'b', 'a'])
        self.assertEqual(self.client.post(url, {'ids': ids[:2]}, format='json').status_code, 400)


class ReminderTests(TaskTestCase):
    NOW = _at(date(2027, 3, 10), 10)  # a Wednesday, 10 AM in Nepal

    def _run(self, now=None):
        with mock.patch('django.utils.timezone.now', return_value=now or self.NOW):
            return jobs.send_task_reminders_task()

    def test_a_reminder_is_sent_once_to_the_assignees_else_the_creator(self):
        given = self._task(assignees=[self.mina])
        mine = self._task(self.sita)
        later = self._task(assignees=[self.mina])
        Task.objects.filter(pk__in=[given.pk, mine.pk]).update(remind_at=self.NOW - timedelta(minutes=2))
        Task.objects.filter(pk=later.pk).update(remind_at=self.NOW + timedelta(minutes=2))
        self.assertEqual(self._run()['reminders'], 2)
        self.assertEqual(self._run()['reminders'], 0)
        self.assertEqual(len(self._notes(self.mina, 'task_reminder')), 1)
        self.assertEqual(len(self._notes(self.sita, 'task_reminder')), 1)
        self.assertEqual(self._notes(self.boss, 'task_reminder'), [])
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), sorted([self.mina.email, self.sita.email]))
        self.assertIn('/tasks?task=', mail.outbox[0].body)

    def test_a_done_task_gets_no_reminder(self):
        task = self._task(assignees=[self.mina], status='done')
        Task.objects.filter(pk=task.pk).update(remind_at=self.NOW - timedelta(minutes=2))
        self.assertEqual(self._run()['reminders'], 0)

    def test_overdue_once_for_timed_tasks_and_from_the_next_day_for_date_only(self):
        today = self.NOW.date()
        timed = self._task(assignees=[self.mina], due_date=today, due_time=time(9, 30))
        timed_later = self._task(assignees=[self.mina], due_date=today, due_time=time(11))
        date_only_today = self._task(assignees=[self.mina], due_date=today)
        date_only_yesterday = self._task(assignees=[self.mina], due_date=today - timedelta(days=1))
        done = self._task(assignees=[self.mina], due_date=today - timedelta(days=1), status='done')
        self.assertEqual(self._run()['overdue'], 2)
        self.assertEqual(self._run()['overdue'], 0)
        told = {n.message for n in self._notes(self.mina, 'task_overdue')}
        self.assertEqual(len(self._notes(self.mina, 'task_overdue')), 2)
        self.assertEqual(len(self._notes(self.boss, 'task_overdue')), 2)
        self.assertEqual(told, {timed.title})
        notified = set(Task.objects.filter(overdue_notified_at__isnull=False).values_list('pk', flat=True))
        self.assertEqual(notified, {timed.pk, date_only_yesterday.pk})
        self.assertNotIn(timed_later.pk, notified)
        self.assertNotIn(date_only_today.pk, notified)
        self.assertNotIn(done.pk, notified)
        # Moving the deadline gives a new notice once it passes again.
        self._patch(timed, {'due_time': '09:45'}, self.boss)
        self.assertEqual(self._run()['overdue'], 1)

    def test_turned_off_due_emails(self):
        TaskPrefs.objects.create(user=self.mina, email_on_due=False)
        task = self._task(assignees=[self.mina, self.sita])
        Task.objects.filter(pk=task.pk).update(remind_at=self.NOW - timedelta(minutes=1))
        self._run()
        self.assertEqual(len(self._notes(self.mina, 'task_reminder')), 1)  # the bell still rings
        self.assertEqual([m.to for m in mail.outbox], [[self.sita.email]])


class SummaryTests(TaskTestCase):
    NOW = _at(date(2027, 3, 10), 9)

    def _run(self):
        with mock.patch('django.utils.timezone.now', return_value=self.NOW):
            return jobs.send_task_summary_task()

    def test_the_morning_summary(self):
        today = self.NOW.date()
        self._task(assignees=[self.mina], due_date=today)
        self._task(assignees=[self.mina], due_date=today - timedelta(days=2))
        self._task(assignees=[self.mina], due_date=today - timedelta(days=2), status='done')
        self._task(self.ram, due_date=today)  # Ram's own task
        self._task(assignees=[self.sita], due_date=today)
        TaskPrefs.objects.create(user=self.sita, daily_summary=False)
        self._task(assignees=[self.boss], due_date=today + timedelta(days=1))
        self.assertEqual(self._run(), 2)
        note, = self._notes(self.mina, 'task_summary')
        self.assertEqual((note.title, note.message, note.link), ('Your tasks today', '1 due today · 1 overdue', '/tasks'))
        self.assertEqual(self._notes(self.ram, 'task_summary')[0].message, '1 due today')
        self.assertEqual(self._notes(self.sita, 'task_summary'), [])
        self.assertEqual(self._notes(self.boss, 'task_summary'), [])
        self.assertEqual(self._run(), 0)  # once a morning


class CountTests(TaskTestCase):
    def test_counts_ignore_their_own_filter_and_the_badge(self):
        today = services.nepal_today()
        self._task(assignees=[self.mina], due_date=today - timedelta(days=1), priority='urgent')
        self._task(assignees=[self.mina], due_date=today, status='in_progress')
        self._task(assignees=[self.mina], due_date=today + timedelta(days=1))
        self._task(assignees=[self.mina], status='done')
        self._task(assignees=[self.sita])
        self._as(self.mina)
        counts = self.client.get('/api/tasks/counts/?status=todo&due=overdue').data
        self.assertEqual(counts['total'], 1)
        self.assertEqual(counts['by_status'], {'todo': 1, 'in_progress': 0, 'waiting': 0, 'done': 0, 'cancelled': 0})
        self.assertEqual(counts['by_due'], {'overdue': 1, 'today': 0, 'tomorrow': 1, 'week': 1, 'later': 0, 'none': 0})
        self.assertEqual(counts['by_priority'], {'urgent': 1, 'high': 0, 'normal': 0, 'low': 0})
        counts = self.client.get('/api/tasks/counts/').data
        self.assertEqual(counts['total'], 4)
        self.assertEqual(counts['by_status']['done'], 1)
        self.assertEqual(counts['by_due']['none'], 1)
        badge = self.client.get('/api/tasks/badge/').data
        self.assertEqual(badge, {'open': 3, 'overdue': 1, 'today': 1, 'new': 3})


class BucketTests(TaskTestCase):
    def test_buckets_count_my_tasks_and_hide_archived(self):
        self._as(self.mina)
        response = self.client.post('/api/task-buckets/', {'name': 'Ilam trip', 'color': 'green'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        bucket = TaskBucket.objects.get(pk=response.data['id'])
        self.assertEqual(self.client.post('/api/task-buckets/', {'name': 'ilam TRIP'}, format='json').data['name'],
                         ['A bucket with this name exists.'])
        self._task(self.mina, bucket=bucket)
        self._task(self.mina, bucket=bucket, status='done')
        self._task(self.sita, bucket=bucket)  # not Mina's to see
        row, = self.client.get('/api/task-buckets/').data
        self.assertEqual((row['open_count'], row['done_count'], row['can_edit']), (1, 1, True))
        self._as(self.sita)
        self.assertEqual(self.client.patch(f'/api/task-buckets/{bucket.pk}/', {'name': 'Mine'}, format='json').status_code, 403)
        self.assertFalse(self.client.get('/api/task-buckets/').data[0]['can_edit'])
        self._as(self.mina)
        self.client.patch(f'/api/task-buckets/{bucket.pk}/', {'is_archived': True}, format='json')
        self.assertEqual(self.client.get('/api/task-buckets/').data, [])
        self.assertEqual(len(self.client.get('/api/task-buckets/?archived=true').data), 1)

    def test_labels(self):
        self._as(self.mina)
        response = self.client.post('/api/task-labels/', {'name': 'Trip', 'color': 'red'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.client.post('/api/task-labels/', {'name': 'trip'}, format='json').data['name'],
                         ['A label with this name exists.'])
        editor = give_rights(self.sita, 'tasks.change_all_tasks')
        self.client.force_authenticate(editor)
        self.assertEqual(self.client.delete(f'/api/task-labels/{response.data["id"]}/').status_code, 204)


class LeadTimelineTests(TaskTestCase):
    def test_a_task_on_a_lead_shows_in_its_timeline_to_who_can_see_it(self):
        lead = self._lead(self.ktm, full_name='Hari')
        task = self._task(assignees=[self.mina], lead=lead, due_date=FAR, title='Send the brochure')
        self._patch(task, {'status': 'done'}, self.mina)
        self._as(self.admin)
        items = [i for i in self.client.get(f'/api/leads/{lead.pk}/timeline/').data['results'] if i['kind'] == 'task']
        self.assertEqual([i['title'] for i in items], ['Task done', 'Task added'])
        self.assertEqual(items[1]['after'], {'Title': 'Send the brochure', 'Assigned to': 'Mina', 'Due': '15 Jan 2027'})
        self.assertEqual(items[0]['by'], 'Mina')
        self.assertEqual(len([i for i in lead_timeline(lead, self.mina) if i['kind'] == 'task']), 2)
        self.assertEqual([i for i in lead_timeline(lead, self.ram) if i['kind'] == 'task'], [])


class EmailPrefTests(TaskTestCase):
    def test_prefs_turn_the_assigned_email_off(self):
        TaskPrefs.objects.create(user=self.mina, email_on_assign=False)
        self._as(self.boss)
        with self._emails():
            response = self.client.post('/api/tasks/', {
                'title': 'Book the bus', 'assignees': [self.mina.pk, self.sita.pk, self.boss.pk],
            }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(self._notes(self.mina, 'task_assigned')), 1)
        self.assertEqual([m.to for m in mail.outbox], [[self.sita.email]])
        self.assertEqual(mail.outbox[0].subject, 'New task: Book the bus')
        self.assertIn(f'/tasks?task={response.data["id"]}', mail.outbox[0].body)


class AttachmentTests(TaskTestCase):
    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def _upload(self, task, user, name='Quote.pdf', body=b'hello', content_type='application/pdf'):
        self._as(user)
        file = SimpleUploadedFile(name, body, content_type=content_type)
        return self.client.post(f'/api/tasks/{task.pk}/attachments/', {'file': file}, format='multipart')

    def _get(self, url):
        """The reply, with the file read to the end (the test client then closes it)."""
        reply = self.client.get(url)
        reply.body = b''.join(reply.streaming_content) if reply.streaming else reply.content
        return reply

    def test_a_file_too_large_is_refused(self):
        task = self._task(assignees=[self.mina])
        response = self._upload(task, self.mina, 'big.pdf', b'x' * (15 * 1024 * 1024 + 1))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['file'], ['The file is larger than 15 MB.'])
        self.assertFalse(TaskAttachment.objects.exists())
        self.assertFalse(default_storage.exists('tasks'))

    def test_a_web_page_cannot_be_added(self):
        task = self._task(assignees=[self.mina])
        response = self._upload(task, self.mina, 'page.html', b'<script>alert(1)</script>', 'text/html')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['file'], ['This kind of file cannot be added.'])

    def test_a_file_is_kept_and_served_only_to_who_sees_the_task(self):
        task = self._task(assignees=[self.mina], watchers=[self.sita])
        response = self._upload(task, self.sita)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['name'], 'Quote.pdf')
        self.assertEqual(response.data['uploaded_by'], self.sita.pk)
        self.assertEqual(response.data['uploaded_by_name'], 'Sita')
        url = f'/api/tasks/{task.pk}/attachments/{response.data["id"]}/download/'
        self.assertEqual(response.data['url'], f'http://testserver{url}')
        key = TaskAttachment.objects.get(pk=response.data['id']).file
        self.assertTrue(key.startswith(f'tasks/{task.pk}/') and key.endswith('.pdf'), key)
        self.assertTrue(default_storage.exists(key))

        self._as(self.boss)
        reply = self._get(url)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.body, b'hello')
        self.assertEqual(reply['Content-Type'], 'application/pdf')
        self.assertTrue(reply['Content-Disposition'].startswith('inline'), reply['Content-Disposition'])
        self.assertIn('Quote.pdf', reply['Content-Disposition'])
        self.assertEqual(reply['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(self._get(f'{url}?download=1')['Content-Disposition'].startswith('attachment'))
        self._as(self.ram)
        self.assertEqual(self.client.get(url).status_code, 404)

        row = f'/api/tasks/{task.pk}/attachments/{response.data["id"]}/'
        self._as(self.mina)
        self.assertEqual(self.client.delete(row).status_code, 403)
        self._as(self.boss)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(row).status_code, 204)
        self.assertFalse(default_storage.exists(key))

    def test_other_kinds_are_always_downloaded(self):
        task = self._task(assignees=[self.mina])
        response = self._upload(task, self.mina, 'list.zip', b'PK', 'application/zip')
        self.assertEqual(response.status_code, 201, response.data)
        reply = self._get(f'/api/tasks/{task.pk}/attachments/{response.data["id"]}/download/')
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply['Content-Type'], 'application/octet-stream')
        self.assertTrue(reply['Content-Disposition'].startswith('attachment'))
        self.assertEqual(reply['Content-Security-Policy'], 'sandbox')

    def test_deleting_the_task_removes_its_files(self):
        task = self._task(assignees=[self.mina])
        response = self._upload(task, self.mina)
        key = TaskAttachment.objects.get(pk=response.data['id']).file
        self._as(self.boss)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(f'/api/tasks/{task.pk}/').status_code, 204)
        self.assertFalse(default_storage.exists(key))

    def test_a_file_that_is_gone_is_a_404(self):
        task = self._task(assignees=[self.mina])
        response = self._upload(task, self.mina)
        default_storage.delete(TaskAttachment.objects.get(pk=response.data['id']).file)
        reply = self.client.get(f'/api/tasks/{task.pk}/attachments/{response.data["id"]}/download/')
        self.assertEqual(reply.status_code, 404)
        self.assertEqual(reply.data['detail'], 'This file is gone.')


class AssigneeRowTests(TaskTestCase):
    def test_assigning_yourself_counts_as_seen(self):
        task = self._task(assignees=[self.boss, self.mina])
        seen = dict(TaskAssignee.objects.filter(task=task).values_list('user', 'seen_at'))
        self.assertIsNotNone(seen[self.boss.pk])
        self.assertIsNone(seen[self.mina.pk])
