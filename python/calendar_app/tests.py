"""Tests for the calendar meetings API."""

from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Membership, Team

from .models import Meeting


def make_user(username, **kwargs):
    user = User.objects.create_user(
        username=username, password='pass12345', **kwargs,
    )
    # The creation signal forces a first-login password change; these tests
    # model already-onboarded users (same approach as accounts.onboard).
    profile = user.profile
    profile.must_change_password = False
    profile.save(update_fields=['must_change_password'])
    return user


def results(response):
    data = response.data
    return data['results'] if isinstance(data, dict) and 'results' in data else data


class MeetingApiTests(APITestCase):
    def setUp(self):
        self.alice = make_user('alice')
        self.bob = make_user('bob')
        self.admin = User.objects.create_superuser(
            'root', 'root@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])

        self.team_a = Team.objects.create(name='Team A', created_by=self.admin)
        self.team_b = Team.objects.create(name='Team B', created_by=self.admin)
        Membership.objects.create(team=self.team_a, user=self.alice)
        Membership.objects.create(team=self.team_b, user=self.bob)

        self.councillors = Group.objects.create(name='Councillors')
        self.alice.groups.add(self.councillors)
        view_meetings = Permission.objects.get(codename='view_meetings')
        for user in (self.alice, self.bob):
            user.user_permissions.add(view_meetings)

        now = timezone.now()
        self.global_meeting = Meeting.objects.create(
            title='All-staff briefing', starts_at=now + timedelta(days=1),
            created_by=self.admin,
        )
        self.team_meeting = Meeting.objects.create(
            title='Team A sync', starts_at=now + timedelta(days=2),
            team=self.team_a, created_by=self.admin,
        )
        self.attendee_meeting = Meeting.objects.create(
            title='Bob one-on-one', starts_at=now + timedelta(days=3),
            created_by=self.admin,
        )
        self.attendee_meeting.attendees.add(self.bob)
        self.group_meeting = Meeting.objects.create(
            title='Councillors caucus', starts_at=now + timedelta(days=4),
            created_by=self.admin,
        )
        self.group_meeting.groups.add(self.councillors)
        self.past_meeting = Meeting.objects.create(
            title='Past meeting', starts_at=now - timedelta(days=2),
            created_by=self.admin,
        )

    def titles(self, response):
        return [m['title'] for m in results(response)]

    def test_list_requires_authentication(self):
        self.assertEqual(self.client.get('/api/meetings/').status_code, 401)

    def test_every_calendar_viewer_sees_all_upcoming_meetings(self):
        """The diary is public reading; documents stay behind folder ACLs."""
        expected = {
            'All-staff briefing', 'Team A sync', 'Bob one-on-one',
            'Councillors caucus',
        }
        for user in (self.alice, self.bob):
            self.client.force_authenticate(user)
            titles = set(self.titles(self.client.get('/api/meetings/')))
            self.assertEqual(titles, expected)

    def test_calendar_still_requires_view_meetings_capability(self):
        outsider = make_user('outsider')
        self.client.force_authenticate(outsider)
        self.assertEqual(self.client.get('/api/meetings/').status_code, 403)

    def test_scope_mine_excludes_global_meetings(self):
        self.client.force_authenticate(self.alice)
        titles = self.titles(self.client.get('/api/meetings/?scope=mine'))
        self.assertNotIn('All-staff briefing', titles)
        self.assertIn('Team A sync', titles)
        self.assertIn('Councillors caucus', titles)

    def test_scope_mine_includes_attendee_meetings(self):
        self.client.force_authenticate(self.bob)
        titles = self.titles(self.client.get('/api/meetings/?scope=mine'))
        self.assertEqual(titles, ['Bob one-on-one'])

    def test_upcoming_excludes_past_by_default(self):
        self.client.force_authenticate(self.alice)
        titles = self.titles(self.client.get('/api/meetings/'))
        self.assertNotIn('Past meeting', titles)

        titles = self.titles(self.client.get('/api/meetings/?include_past=1'))
        self.assertIn('Past meeting', titles)

    def test_meetings_are_ordered_by_start(self):
        self.client.force_authenticate(self.alice)
        starts = [m['starts_at'] for m in results(self.client.get('/api/meetings/'))]
        self.assertEqual(starts, sorted(starts))

    def test_is_mine_flag(self):
        self.client.force_authenticate(self.alice)
        by_title = {
            m['title']: m['is_mine']
            for m in results(self.client.get('/api/meetings/?scope=mine'))
        }
        self.assertTrue(by_title['Team A sync'])
        self.assertTrue(by_title['Councillors caucus'])

    def test_regular_user_cannot_create_meeting(self):
        self.client.force_authenticate(self.alice)
        response = self.client.post('/api/meetings/', {
            'title': 'Nope',
            'starts_at': (timezone.now() + timedelta(days=5)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_staff_can_create_meeting(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/meetings/', {
            'title': 'Budget sitting',
            'location': 'Chamber',
            'starts_at': (timezone.now() + timedelta(days=5)).isoformat(),
            'ends_at': (timezone.now() + timedelta(days=5, hours=2)).isoformat(),
            'team': self.team_a.id,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['team_name'], 'Team A')

    def test_end_must_be_after_start(self):
        self.client.force_authenticate(self.admin)
        now = timezone.now() + timedelta(days=5)
        response = self.client.post('/api/meetings/', {
            'title': 'Bad timing',
            'starts_at': now.isoformat(),
            'ends_at': (now - timedelta(hours=1)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_staff_can_delete_meeting(self):
        self.client.force_authenticate(self.admin)
        response = self.client.delete(
            f'/api/meetings/{self.global_meeting.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(
            Meeting.objects.filter(pk=self.global_meeting.pk).exists())

    def test_staff_can_delete_past_meeting(self):
        self.client.force_authenticate(self.admin)
        response = self.client.delete(
            f'/api/meetings/{self.past_meeting.id}/')
        self.assertEqual(response.status_code, 204)

    def test_date_filter_returns_only_that_day(self):
        self.client.force_authenticate(self.alice)
        day = self.team_meeting.starts_at.date().isoformat()
        response = self.client.get(
            f'/api/meetings/?include_past=1&date={day}')
        titles = self.titles(response)
        self.assertEqual(titles, ['Team A sync'])

    def test_invalid_date_filter_is_rejected(self):
        self.client.force_authenticate(self.alice)
        self.assertEqual(
            self.client.get('/api/meetings/?date=not-a-date').status_code, 400)

    def test_related_collection_and_file_are_serialized(self):
        from documents.models import Category, StoredFile

        category = Category.objects.create(title='Agenda', slug='agenda')
        category.access_users.add(self.alice)
        file_obj = StoredFile.objects.create(
            category=category, title='Agenda PDF', slug='agenda-pdf',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/agenda.pdf',
        )
        meeting = Meeting.objects.create(
            title='Linked meeting',
            starts_at=timezone.now() + timedelta(days=6),
            category=category, created_by=self.admin,
        )
        meeting.files.add(file_obj)
        self.client.force_authenticate(self.alice)
        response = self.client.get(f'/api/meetings/{meeting.id}/')
        self.assertEqual(response.data['category_slug'], 'agenda')
        self.assertEqual(response.data['category_title'], 'Agenda')
        # `file` / `file_title` mirror the first attachment so existing
        # consumers keep working now that a meeting holds a set.
        self.assertEqual(response.data['file'], file_obj.id)
        self.assertEqual(response.data['file_title'], 'Agenda PDF')
        self.assertEqual(
            [(a['id'], a['title']) for a in response.data['attachments']],
            [(file_obj.id, 'Agenda PDF')],
        )

    def test_meeting_serializes_multiple_documents(self):
        from documents.models import Category, StoredFile

        category = Category.objects.create(title='Pack', slug='pack')
        # Folders are denied by default; name the reader this test relies on.
        category.access_users.add(self.alice)
        agenda = StoredFile.objects.create(
            category=category, title='Agenda', slug='agenda-2',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/agenda.pdf',
        )
        minutes = StoredFile.objects.create(
            category=category, title='Minutes', slug='minutes',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/minutes.pdf',
        )
        meeting = Meeting.objects.create(
            title='Full pack',
            starts_at=timezone.now() + timedelta(days=6),
            created_by=self.admin,
        )
        meeting.files.set([agenda, minutes])

        self.client.force_authenticate(self.alice)
        response = self.client.get(f'/api/meetings/{meeting.id}/')

        titles = [a['title'] for a in response.data['attachments']]
        self.assertEqual(titles, ['Agenda', 'Minutes'])
        # Deterministic: the oldest attachment is the one the link follows.
        self.assertEqual(response.data['file'], agenda.id)
        self.assertEqual(response.data['file_title'], 'Agenda')
        self.assertEqual(response.data['folder_slug'], 'pack')
        self.assertEqual(response.data['folder_title'], 'Pack')
        self.assertTrue(response.data['can_open_folder'])

    # --- Document ACL: a visible meeting never leaks its records ------------

    def make_scoped_meeting(self, owner_team):
        """A global meeting whose folder belongs to `owner_team` only."""
        from documents.models import Category, StoredFile

        category = Category.objects.create(
            title='Executive Session', slug='executive-session',
            team=owner_team,
        )
        stored = StoredFile.objects.create(
            category=category, title='Closed minutes', slug='closed-minutes',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/closed.pdf',
        )
        meeting = Meeting.objects.create(
            title='Executive session',
            starts_at=timezone.now() + timedelta(days=7),
            category=category, created_by=self.admin,
        )
        meeting.files.add(stored)
        return meeting

    def test_locked_folder_withholds_records_but_keeps_the_slot(self):
        meeting = self.make_scoped_meeting(self.team_b)

        self.client.force_authenticate(self.alice)
        response = self.client.get(f'/api/meetings/{meeting.id}/')

        self.assertEqual(response.status_code, 200)
        # The date and time stay so the diary remains truthful.
        self.assertEqual(response.data['title'], 'Executive session')
        self.assertIsNotNone(response.data['starts_at'])
        # The route into the records does not.
        self.assertFalse(response.data['can_open_folder'])
        self.assertEqual(response.data['attachments'], [])
        self.assertIsNone(response.data['file'])
        self.assertIsNone(response.data['file_title'])

    def test_member_sees_the_folder_and_its_attachments(self):
        meeting = self.make_scoped_meeting(self.team_a)

        self.client.force_authenticate(self.alice)
        response = self.client.get(f'/api/meetings/{meeting.id}/')

        self.assertTrue(response.data['can_open_folder'])
        self.assertEqual(
            [a['title'] for a in response.data['attachments']],
            ['Closed minutes'],
        )

    def test_superuser_always_opens_the_folder(self):
        meeting = self.make_scoped_meeting(self.team_b)

        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/meetings/{meeting.id}/')

        self.assertTrue(response.data['can_open_folder'])
        self.assertEqual(len(response.data['attachments']), 1)

    def test_regular_user_cannot_delete_meeting(self):
        self.client.force_authenticate(self.alice)
        response = self.client.delete(
            f'/api/meetings/{self.global_meeting.id}/')
        self.assertEqual(response.status_code, 403)
