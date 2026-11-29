"""Tests for the Document Management health report.

Document Management is the core of ECoP and complaints are an integration on
top, so these tests assert the report reads only documents, folders, and
meetings — and that every figure means what its name says.
"""

import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Membership, Team
from calendar_app.models import Meeting

from .health import (
    category_file_totals, document_health, duplicate_category_groups,
    meetings_without_records, normalise_title,
)
from .models import Category, StoredFile

TEST_MEDIA_ROOT = tempfile.mkdtemp()


def make_user(username, **kwargs):
    user = User.objects.create_user(
        username=username, password='pass12345', **kwargs,
    )
    profile = user.profile
    profile.must_change_password = False
    profile.save(update_fields=['must_change_password'])
    return user


def make_file(category, title, published=True):
    return StoredFile.objects.create(
        title=title,
        slug=title.lower().replace(' ', '-'),
        category=category,
        is_published=published,
        local_file=SimpleUploadedFile(
            f'{title}.pdf', b'%PDF-1.4', content_type='application/pdf',
        ),
    )


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class HealthReportTests(APITestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def test_normalise_title_collapses_case_and_whitespace(self):
        self.assertEqual(
            normalise_title('  Technical   Services '),
            normalise_title('technical services'),
        )

    def test_subtree_totals_sum_children(self):
        """A folder's figure must include everything beneath it."""
        root = Category.objects.create(title='Section 79', slug='sec-79')
        leaf = Category.objects.create(
            title='Technical Services', slug='ts', parent=root,
        )
        grandchild = Category.objects.create(
            title='Water', slug='water', parent=leaf,
        )
        make_file(leaf, 'Leaf Doc')
        make_file(grandchild, 'Deep Doc')
        make_file(grandchild, 'Deep Draft', published=False)

        totals = category_file_totals()

        self.assertEqual(totals[grandchild.id], 1)  # drafts excluded
        self.assertEqual(totals[leaf.id], 2)
        self.assertEqual(totals[root.id], 2)

    def test_same_folder_name_under_different_parents_is_not_a_duplicate(self):
        """SECTION 79 and SECTION 80 both hold a "Technical Services" folder.

        That mirror is deliberate domain structure, not duplication, so the
        report must stay quiet about it.
        """
        sec79 = Category.objects.create(title='Section 79', slug='sec79')
        sec80 = Category.objects.create(title='Section 80', slug='sec80')
        Category.objects.create(
            title='Technical Services', slug='ts79', parent=sec79)
        Category.objects.create(
            title='Technical Services', slug='ts80', parent=sec80)
        Category.objects.create(
            title='Technical services', slug='ts79b', parent=sec79)

        groups = duplicate_category_groups()

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['parent'], sec79.id)
        self.assertEqual(len(groups[0]['members']), 2)

    def test_future_meetings_are_not_counted_as_missing_records(self):
        future = Meeting.objects.create(
            title='Upcoming', starts_at=timezone.now() + timedelta(days=3))
        past = Meeting.objects.create(
            title='Past', starts_at=timezone.now() - timedelta(days=3))

        missing = meetings_without_records({})
        titles = [meeting.title for meeting in missing]

        self.assertIn('Past', titles)
        self.assertNotIn('Upcoming', titles)
        self.assertEqual(future.file_id, None)
        self.assertEqual(past.file_id, None)

    def test_meeting_with_a_linked_document_is_not_missing(self):
        category = Category.objects.create(title='Pack', slug='pack')
        document = make_file(category, 'Minutes')
        Meeting.objects.create(
            title='Has pack', starts_at=timezone.now() - timedelta(days=1),
            file=document,
        )

        self.assertEqual(meetings_without_records({}), [])

    def test_meeting_with_a_populated_folder_is_not_missing(self):
        category = Category.objects.create(title='Pack', slug='pack')
        make_file(category, 'Minutes')
        Meeting.objects.create(
            title='Folder only', starts_at=timezone.now() - timedelta(days=1),
            category=category,
        )

        totals = category_file_totals()
        self.assertEqual(meetings_without_records(totals), [])

    def test_unfiled_and_never_downloaded_are_counted(self):
        category = Category.objects.create(title='Filled', slug='filled')
        make_file(category, 'Filed')
        make_file(None, 'Loose')

        payload = document_health()

        self.assertEqual(payload['totals']['documents'], 2)
        self.assertEqual(payload['health']['unfiled_documents'], 1)
        self.assertEqual(payload['health']['never_downloaded'], 2)

    def test_empty_categories_exclude_populated_ones(self):
        empty = Category.objects.create(title='Empty', slug='empty')
        filled = Category.objects.create(title='Filled', slug='filled')
        make_file(filled, 'Doc')

        payload = document_health()

        self.assertEqual(payload['health']['empty_categories'], 1)
        empty.refresh_from_db()
        self.assertEqual(empty.files.count(), 0)

    def test_download_history_is_none_when_never_used(self):
        """The UI captions "never downloaded" from this date; a fresh portal
        must be able to distinguish "no downloads" from "no history"."""
        payload = document_health()
        self.assertIsNone(payload['download_history_since'])

    def test_report_contains_no_complaint_data(self):
        """Document Management is the core; complaints are an integration.
        The dashboard must never pull CMS figures."""
        text = str(document_health()).lower()
        for forbidden in ('complaint', 'ward_number', 'crm-', 'crw-'):
            self.assertNotIn(forbidden, text)

    def test_coverage_uses_annotations_without_name_clashes(self):
        team = Team.objects.create(name='COUNCIL', slug='council')
        category = Category.objects.create(
            title='Council', slug='council-cat', team=team)
        make_file(category, 'Agenda')
        Meeting.objects.create(
            title='Sitting', starts_at=timezone.now(), team=team)

        payload = document_health()
        row = next(
            (r for r in payload['coverage'] if r['team_slug'] == 'council'),
            None,
        )

        self.assertIsNotNone(row)
        self.assertEqual(row['documents'], 1)
        self.assertEqual(row['categories'], 1)
        self.assertEqual(row['meetings'], 1)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class DocumentHealthEndpointTests(APITestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.admin = make_user('admin', is_staff=True, is_superuser=True)
        self.alice = make_user('alice')

    def test_requires_authentication(self):
        response = self.client.get('/api/admin/stats/document-health/')
        self.assertEqual(response.status_code, 401)

    def test_rejects_non_staff(self):
        self.client.force_authenticate(self.alice)
        response = self.client.get('/api/admin/stats/document-health/')
        self.assertEqual(response.status_code, 403)

    def test_staff_receives_the_report(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get('/api/admin/stats/document-health/')

        self.assertEqual(response.status_code, 200)
        for key in ('totals', 'health', 'coverage', 'recent_uploads',
                    'unassigned', 'download_history_since'):
            self.assertIn(key, response.data)

    def test_report_never_leaks_cms_credentials(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get('/api/admin/stats/document-health/')
        self.assertNotIn(b'supabase', response.content.lower())
