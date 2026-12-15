"""Tests for meeting archive v1: hidden pre-meeting, sealed retention."""

from datetime import timedelta

from django.contrib.auth.models import Group, Permission, User
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Membership, Team
from calendar_app.archive import (
    create_archive_for_meeting, seal_archive_for_meeting,
)
from calendar_app.models import Meeting
from documents.models import Category, StoredFile


def make_user(username, **kwargs):
    user = User.objects.create_user(
        username=username, password='pass12345', **kwargs,
    )
    profile = user.profile
    profile.must_change_password = False
    profile.save(update_fields=['must_change_password'])
    return user


class MeetingArchiveTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            'root', 'root@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])
        self.member = make_user('member')
        self.view_meetings = Permission.objects.get(codename='view_meetings')
        self.manage_meetings = Permission.objects.get(
            codename='manage_meetings')
        self.member.user_permissions.add(self.view_meetings)
        self.team = Team.objects.create(name='MAYCO', created_by=self.admin)
        Membership.objects.create(team=self.team, user=self.member)
        self.admin.is_staff = True
        self.admin.save()

    def make_meeting(self, **kwargs):
        defaults = {
            'title': 'Mayoral Committee',
            'starts_at': timezone.now() + timedelta(days=5),
            'team': self.team,
            'created_by': self.admin,
        }
        defaults.update(kwargs)
        return Meeting.objects.create(**defaults)

    def test_create_meeting_defers_archive(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/meetings/', {
            'title': 'Mayoral Committee',
            'starts_at': (timezone.now() + timedelta(days=5)).isoformat(),
            'team': self.team.id,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        meeting = Meeting.objects.get(pk=response.data['id'])
        # The pack is staged in the committee folder, not hidden away early.
        self.assertIsNone(meeting.archive_category)

    def test_upcoming_pack_stays_in_committee_folder(self):
        from calendar_app.archive import archive_due_meetings

        root = Category.objects.create(
            title='COUNCIL', slug='council', team=self.team,
        )
        agenda = StoredFile.objects.create(
            category=root, title='2nd Council Agenda', slug='council-agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/agenda.pdf',
        )
        meeting = self.make_meeting(ends_at=timezone.now() + timedelta(days=4))
        meeting.files.add(agenda)

        archive_due_meetings(now=timezone.now() + timedelta(hours=23))

        meeting.refresh_from_db()
        agenda.refresh_from_db()
        self.assertIsNone(meeting.archive_category)
        self.assertEqual(agenda.category_id, root.id)

    def test_pack_moves_to_archive_24_hours_after_meeting(self):
        from calendar_app.archive import archive_due_meetings

        root = Category.objects.create(
            title='COUNCIL', slug='council', team=self.team,
        )
        annexures = Category.objects.create(
            title='Annexures', slug='annexures', parent=root,
        )
        agenda = StoredFile.objects.create(
            category=root, title='Agenda', slug='archive-agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/a.pdf',
        )
        annexure = StoredFile.objects.create(
            category=annexures, title='Annexure A', slug='archive-annexure',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/b.pdf',
        )
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(hours=30),
            ends_at=timezone.now() - timedelta(hours=26),
        )
        meeting.files.add(agenda, annexure)

        archived = archive_due_meetings(now=timezone.now())

        meeting.refresh_from_db()
        agenda.refresh_from_db()
        annexure.refresh_from_db()
        self.assertEqual(len(archived), 1)
        self.assertIsNotNone(meeting.archive_category)
        self.assertTrue(meeting.archive_category.is_sealed)
        self.assertEqual(agenda.category_id, meeting.archive_category.id)
        self.assertEqual(annexure.category.title, 'Annexures')
        self.assertEqual(
            annexure.category.parent_id, meeting.archive_category.id,
        )

    def test_upcoming_meeting_offers_committee_folder(self):
        Category.objects.create(
            title='COUNCIL', slug='council', team=self.team,
        )
        meeting = self.make_meeting()
        self.client.force_authenticate(self.member)
        response = self.client.get(f'/api/meetings/{meeting.id}/')
        self.assertEqual(response.data['folder_slug'], 'council')
        self.assertEqual(response.data['folder_title'], 'COUNCIL')
        self.assertTrue(response.data['can_open_folder'])

    def test_pre_meeting_folder_hidden_from_ordinary_members(self):
        meeting = self.make_meeting()
        create_archive_for_meeting(meeting)
        self.client.force_authenticate(self.member)
        response = self.client.get(f'/api/meetings/{meeting.id}/')
        self.assertIsNone(response.data['archive_slug'])
        self.assertEqual(response.data['archive_file_count'], 0)

    def test_staff_sees_pre_meeting_archive(self):
        meeting = self.make_meeting()
        create_archive_for_meeting(meeting)
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/meetings/{meeting.id}/')
        self.assertIsNotNone(response.data['archive_slug'])
        self.assertTrue(
            response.data['archive_slug'].startswith(f'mtg-{meeting.pk}-'))

    def test_sealed_archive_visible_to_members(self):
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(days=2),
            ends_at=timezone.now() - timedelta(days=1),
        )
        folder = create_archive_for_meeting(meeting)
        self.assertTrue(seal_archive_for_meeting(meeting))
        folder.refresh_from_db()
        self.assertTrue(folder.is_sealed)
        self.assertIsNotNone(folder.retain_until)
        self.client.force_authenticate(self.member)
        response = self.client.get(
            f'/api/meetings/{meeting.id}/?include_past=1')
        self.assertIsNotNone(response.data['archive_slug'])
        self.assertIsNotNone(response.data['archived_at'])

    def test_ending_meeting_archives_after_delay(self):
        meeting = self.make_meeting()
        create_archive_for_meeting(meeting)
        self.client.force_authenticate(self.admin)
        past_start = timezone.now() - timedelta(hours=28)
        past_end = timezone.now() - timedelta(hours=26)
        response = self.client.patch(f'/api/meetings/{meeting.id}/', {
            'starts_at': past_start.isoformat(),
            'ends_at': past_end.isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 200)
        meeting.refresh_from_db()
        self.assertTrue(meeting.archive_category.is_sealed)

    def test_sealed_folder_refuses_delete(self):
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(days=2))
        folder = create_archive_for_meeting(meeting)
        seal_archive_for_meeting(meeting)
        self.client.force_authenticate(self.admin)
        response = self.client.delete(
            f'/api/categories/{folder.slug}/')
        self.assertEqual(response.status_code, 403)

    def test_sealed_file_refuses_delete_and_replace(self):
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(days=2))
        folder = create_archive_for_meeting(meeting)
        stored = StoredFile.objects.create(
            category=folder, title='Agenda', slug='sealed-agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/a.pdf',
        )
        seal_archive_for_meeting(meeting)
        self.client.force_authenticate(self.admin)
        self.assertEqual(
            self.client.delete(f'/api/files/{stored.pk}/').status_code, 403)
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile('a.pdf', b'data',
                                    content_type='application/pdf')
        self.assertEqual(
            self.client.post(f'/api/files/{stored.pk}/replace/',
                             {'file': upload}).status_code, 403)

    def test_sealed_archive_subfolder_refuses_delete(self):
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(days=2))
        folder = create_archive_for_meeting(meeting)
        annexures = Category.objects.create(
            title='Annexures', slug='sealed-annexures', parent=folder,
        )
        seal_archive_for_meeting(meeting)
        self.client.force_authenticate(self.admin)
        self.assertEqual(
            self.client.delete(
                f'/api/categories/{annexures.slug}/').status_code, 403)

    def test_sealed_packs_stay_searchable(self):
        meeting = self.make_meeting(
            starts_at=timezone.now() - timedelta(days=2))
        folder = create_archive_for_meeting(meeting)
        StoredFile.objects.create(
            category=folder, title='Mayoral Budget Resolution',
            slug='mayoral-budget-resolution',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/b.pdf',
        )
        seal_archive_for_meeting(meeting)
        self.client.force_authenticate(self.member)
        response = self.client.get('/api/files/?q=Mayoral+Budget')
        titles = [f['title'] for f in (
            response.data['results']
            if isinstance(response.data, dict) and 'results' in response.data
            else response.data)]
        self.assertIn('Mayoral Budget Resolution', titles)

    def test_group_acl_copied_to_archive(self):
        group = Group.objects.create(name='Councillors')
        meeting = self.make_meeting()
        meeting.groups.add(group)
        folder = create_archive_for_meeting(meeting)
        self.assertIn(group, folder.access_groups.all())


class MeetingAttachTests(APITestCase):
    """Staff attach staged files to a meeting without leaving the portal."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            'root2', 'root2@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])
        self.admin.is_staff = True
        self.admin.save()
        self.clerk = make_user('clerk')
        self.clerk.user_permissions.add(
            Permission.objects.get(codename='view_meetings'),
            Permission.objects.get(codename='manage_meetings'),
        )
        self.outsider = make_user('outsider')
        self.outsider.user_permissions.add(
            Permission.objects.get(codename='view_meetings'),
            Permission.objects.get(codename='manage_meetings'),
        )
        self.team = Team.objects.create(name='COUNCIL', created_by=self.admin)
        Membership.objects.create(team=self.team, user=self.clerk)
        self.folder = Category.objects.create(
            title='Pack', slug='attach-pack', team=self.team,
        )
        self.agenda = StoredFile.objects.create(
            category=self.folder, title='Agenda', slug='attach-agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/a.pdf',
        )
        self.annexure = StoredFile.objects.create(
            category=self.folder, title='Annexure A', slug='attach-annexure',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/b.pdf',
        )
        self.meeting = Meeting.objects.create(
            title='Special Council', team=self.team,
            starts_at=timezone.now() + timedelta(days=3),
            created_by=self.admin,
        )

    def test_staff_attaches_visible_files(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(f'/api/meetings/{self.meeting.id}/', {
            'file_ids': [self.agenda.id, self.annexure.id],
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.meeting.refresh_from_db()
        self.assertEqual(
            set(self.meeting.files.values_list('id', flat=True)),
            {self.agenda.id, self.annexure.id},
        )

    def test_attach_rejects_invisible_file(self):
        # Global meeting the outsider may manage, holding a file scoped to
        # a team they are not in: the meeting opens, the file must not.
        self.meeting.team = None
        self.meeting.save(update_fields=['team'])
        self.client.force_authenticate(self.outsider)
        response = self.client.patch(f'/api/meetings/{self.meeting.id}/', {
            'file_ids': [self.agenda.id],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('file_ids', response.data)
        self.assertFalse(self.meeting.files.exists())

    def test_attach_rejects_unknown_file(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(f'/api/meetings/{self.meeting.id}/', {
            'file_ids': [999999],
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_attach_dedupes_and_detaches(self):
        self.client.force_authenticate(self.admin)
        self.client.patch(f'/api/meetings/{self.meeting.id}/', {
            'file_ids': [self.agenda.id, self.agenda.id, self.annexure.id],
        }, format='json')
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.files.count(), 2)
        self.client.patch(f'/api/meetings/{self.meeting.id}/', {
            'file_ids': [],
        }, format='json')
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.files.count(), 0)


class SealedUploadGuardTests(APITestCase):
    """Uploads into a sealed archive refuse — the record stays frozen."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            'root3', 'root3@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])
        self.admin.is_staff = True
        self.admin.save()
        self.meeting = Meeting.objects.create(
            title='Sealed Sitting',
            starts_at=timezone.now() - timedelta(days=2),
            created_by=self.admin,
        )
        self.folder = create_archive_for_meeting(self.meeting)
        seal_archive_for_meeting(self.meeting)

    def test_upload_into_sealed_archive_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_authenticate(self.admin)
        upload = SimpleUploadedFile('late.pdf', b'data',
                                    content_type='application/pdf')
        response = self.client.post('/api/files/upload/', {
            'file': upload, 'category': self.folder.slug,
        })
        self.assertEqual(response.status_code, 403)
        self.assertIn('sealed', response.data['error'])


class ArchiveVisibilityTests(APITestCase):
    """Root and year buckets browse; per-meeting folders gate themselves."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            'root4', 'root4@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])
        self.admin.is_staff = True
        self.admin.save()
        self.member = make_user('archive_member')
        self.member.user_permissions.add(
            Permission.objects.get(codename='view_meetings'))
        self.team = Team.objects.create(name='ARCH', created_by=self.admin)
        Membership.objects.create(team=self.team, user=self.member)
        self.future = Meeting.objects.create(
            title='Upcoming', team=self.team,
            starts_at=timezone.now() + timedelta(days=5),
            created_by=self.admin,
        )
        from calendar_app.archive import create_archive_for_meeting

        create_archive_for_meeting(self.future)

    def test_member_browses_root_and_bucket_but_not_pre_meeting(self):
        from documents.models import Category

        self.client.force_authenticate(self.member)
        root = Category.objects.get(slug='meeting-archive')
        bucket = Category.objects.get(slug='meeting-archive-2026')
        self.assertTrue(root.can_view(self.member))
        self.assertTrue(bucket.can_view(self.member))
        self.assertFalse(self.future.archive_category.can_view(self.member))

    def test_staff_sees_pre_meeting_folder(self):
        self.client.force_authenticate(self.admin)
        self.assertTrue(
            self.future.archive_category.can_view(self.admin))


class MeetingAttachmentVisibilityTests(APITestCase):
    """Staged agendas show to the meeting audience before the seal."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            'root5', 'root5@example.com', 'pass12345',
        )
        self.admin.profile.must_change_password = False
        self.admin.profile.save(update_fields=['must_change_password'])
        self.admin.is_staff = True
        self.admin.save()
        self.member = make_user('stage_member')
        self.member.user_permissions.add(
            Permission.objects.get(codename='view_meetings'))
        self.team = Team.objects.create(name='STAGE', created_by=self.admin)
        Membership.objects.create(team=self.team, user=self.member)
        self.stranger = make_user('stage_stranger')
        self.stranger.user_permissions.add(
            Permission.objects.get(codename='view_meetings'))
        self.meeting = Meeting.objects.create(
            title='Upcoming', team=self.team,
            starts_at=timezone.now() + timedelta(days=5),
            created_by=self.admin,
        )
        from calendar_app.archive import create_archive_for_meeting

        self.folder = create_archive_for_meeting(self.meeting)
        self.agenda = StoredFile.objects.create(
            category=self.folder, title='Staged Agenda', slug='staged-agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/s.pdf',
        )
        self.meeting.files.add(self.agenda)

    def test_member_sees_staged_agenda_before_seal(self):
        self.client.force_authenticate(self.member)
        response = self.client.get(f'/api/meetings/{self.meeting.id}/')
        self.assertEqual(
            [(a['id'], a['title']) for a in response.data['attachments']],
            [(self.agenda.id, 'Staged Agenda')],
        )

    def test_stranger_sees_the_meeting_but_not_its_agenda(self):
        """Dates are public reading; the staged agenda stays in the folder."""
        self.client.force_authenticate(self.stranger)
        response = self.client.get(f'/api/meetings/{self.meeting.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['attachments'], [])

