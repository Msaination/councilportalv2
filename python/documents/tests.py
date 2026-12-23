"""
Tests for the documents app: ACL rules, category/file API, uploads,
downloads, comments, ratings, and client share links.

Run with: docker compose exec web python manage.py test documents
"""

import os
import shutil
import tempfile
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from .admin import StoredFileAdminForm
from accounts.models import Membership, Team
from .models import (
    Category, StoredFile, SharedLink, Comment, Rating, DownloadLog, UploadLog,
)
from .views import StoredFileViewSet

TEST_MEDIA_ROOT = tempfile.mkdtemp()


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
    """Unwrap DRF paginated list responses."""
    data = response.data
    return data['results'] if isinstance(data, dict) and 'results' in data else data


def grant(user, codename):
    user.user_permissions.add(Permission.objects.get(codename=codename))


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class PortalTestCase(APITestCase):
    """Shared fixtures: users, groups, ACL categories, and files."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.admin = make_user('admin', is_staff=True, is_superuser=True)
        self.alice = make_user('alice')
        self.bob = make_user('bob')
        # Belongs to nothing and is named by nothing: the default-deny benchmark.
        self.outsider = make_user('outsider')
        self.council_group = Group.objects.create(name='Councillors')
        self.alice.groups.add(self.council_group)
        # Access is denied by default, so even the "public" shelf has to name
        # who may read it. This group is that grant.
        self.members_group = Group.objects.create(name='Portal members')
        self.alice.groups.add(self.members_group)
        self.bob.groups.add(self.members_group)

        self.public_cat = Category.objects.create(title='Public', slug='public')
        self.public_cat.access_groups.add(self.members_group)
        self.restricted_cat = Category.objects.create(
            title='Restricted', slug='restricted',
        )
        self.restricted_cat.access_groups.add(self.council_group)

        self.public_file = self.make_file(self.public_cat, 'public-file')
        self.restricted_file = self.make_file(
            self.restricted_cat, 'restricted-file',
        )
        self.unpublished_file = self.make_file(
            self.public_cat, 'draft-file', published=False,
        )

    def make_file(self, category, title, published=True, external=False):
        kwargs = {
            'title': title,
            'slug': title,
            'category': category,
            'is_published': published,
        }
        if external:
            kwargs.update(storage=StoredFile.StorageKind.EXTERNAL,
                          external_url='https://example.com/file.pdf')
        else:
            kwargs['local_file'] = SimpleUploadedFile(
                f'{title}.txt', b'hello world', content_type='text/plain',
            )
        return StoredFile.objects.create(**kwargs)


class AclRuleTests(PortalTestCase):
    def test_folder_naming_nobody_is_denied_by_default(self):
        """Least privilege: silence is not consent."""
        ungranted = Category.objects.create(
            title='Ungranted', slug='ungranted')
        self.assertFalse(ungranted.can_view(self.bob))
        self.assertFalse(ungranted.can_view(self.alice))
        self.assertTrue(ungranted.can_view(self.admin))

    def test_file_in_an_ungranted_folder_is_denied(self):
        ungranted = Category.objects.create(
            title='Ungranted', slug='ungranted-2')
        document = self.make_file(ungranted, 'ungranted-doc')
        self.assertFalse(document.can_view(self.bob))

    def test_naming_a_group_opens_the_folder(self):
        self.assertTrue(self.public_file.can_view(self.bob))

    def test_unpublished_object_is_hidden_except_from_superuser(self):
        self.assertFalse(self.unpublished_file.can_view(self.bob))
        self.assertTrue(self.unpublished_file.can_view(self.admin))

    def test_group_restriction_allows_members_only(self):
        self.assertTrue(self.restricted_file.can_view(self.alice))
        self.assertFalse(self.restricted_file.can_view(self.bob))

    def test_user_whitelist_grants_access(self):
        self.restricted_file.access_users.add(self.bob)
        self.restricted_cat.access_users.add(self.bob)
        self.assertTrue(self.restricted_file.can_view(self.bob))

    def test_category_acl_cascades_to_files(self):
        self.assertFalse(self.restricted_cat.can_view(self.bob))
        self.assertFalse(self.restricted_file.can_view(self.bob))

    def test_unfiled_document_is_denied_by_default(self):
        root_file = self.make_file(None, 'root-file')
        self.assertFalse(root_file.can_view(self.bob))
        self.assertTrue(root_file.can_view(self.admin))
        self.assertIsNone(root_file.category)

    def test_unfiled_document_naming_a_group_is_visible_to_it(self):
        root_file = self.make_file(None, 'root-file-2')
        root_file.access_groups.add(self.members_group)
        self.assertTrue(root_file.can_view(self.bob))
        self.assertFalse(root_file.can_view(self.outsider))

    def test_deleting_category_detaches_files_instead_of_deleting(self):
        self.restricted_cat.delete()
        self.restricted_file.refresh_from_db()
        self.assertIsNone(self.restricted_file.category)


class CommitteeFolderIsolationTests(PortalTestCase):
    """A committee's folder is private to that committee.

    Folder scoping is inherited: a subfolder of a locked committee folder is
    locked too, even without a team of its own. Without that, anyone could
    reach `SECTION 79 / Technical Services` directly while the parent was
    denied.
    """

    def setUp(self):
        super().setUp()
        self.council_team = Team.objects.create(name='COUNCIL', slug='council')
        self.ethics_team = Team.objects.create(name='ETHICS', slug='ethics')

        self.member = make_user('councillor_member')
        Membership.objects.create(
            team=self.council_team, user=self.member,
            role=Membership.Role.MEMBER,
        )
        self.outsider = make_user('councillor_outside')

        self.council_folder = Category.objects.create(
            title='COUNCIL', slug='council-folder', team=self.council_team)
        self.ethics_folder = Category.objects.create(
            title='ETHICS', slug='ethics-folder', team=self.ethics_team)
        self.library = Category.objects.create(
            title='LIBRARY', slug='library')
        self.ethics_child = Category.objects.create(
            title='Technical Services', slug='ethics-ts',
            parent=self.ethics_folder)

    def test_member_can_open_their_committee_folder(self):
        self.assertTrue(self.council_folder.can_view(self.member))

    def test_non_member_cannot_open_another_committee_folder(self):
        self.assertFalse(self.ethics_folder.can_view(self.outsider))

    def test_child_folder_inherits_parent_committee(self):
        self.assertIsNone(self.ethics_child.team_id)
        self.assertFalse(self.ethics_child.can_view(self.outsider))
        self.assertTrue(self.ethics_child.can_view(self.admin))

    def test_file_in_locked_folder_is_denied(self):
        document = self.make_file(self.ethics_folder, 'ethics-minutes')
        self.assertFalse(document.can_view(self.outsider))

    def test_file_in_nested_locked_folder_is_denied(self):
        document = self.make_file(self.ethics_child, 'nested-minutes')
        self.assertFalse(document.can_view(self.outsider))

    def test_unscoped_folder_is_denied_by_default(self):
        """LIBRARY has neither a committee nor an allowlist, so under least
        privilege it is closed until an administrator names its audience."""
        self.assertFalse(self.library.can_view(self.outsider))
        self.assertFalse(self.library.can_view(self.member))

    def test_locked_folder_404s_for_a_non_member(self):
        self.client.force_authenticate(self.outsider)
        self.assertEqual(
            self.client.get('/api/categories/ethics-folder/').status_code, 404)

    def test_member_still_reaches_their_own_folder(self):
        self.client.force_authenticate(self.member)
        self.assertEqual(
            self.client.get('/api/categories/council-folder/').status_code, 200)

    def test_locked_folder_reports_zero_files(self):
        self.make_file(self.ethics_folder, 'ethics-minutes')
        self.client.force_authenticate(self.outsider)
        response = self.client.get('/api/categories/?include_locked=1')
        row = next(c for c in results(response)
                   if c['slug'] == 'ethics-folder')

        self.assertFalse(row['can_view'])
        self.assertEqual(row['file_count'], 0)
        self.assertEqual(row['total_file_count'], 0)


class SectionFolderAclTests(PortalTestCase):
    """Fine-grained ACL on subfolders — SECTION 79 against SECTION 80.

    A subfolder inherits the committee of the folder around it, but a
    subfolder that names its own team replaces that inheritance instead of
    adding to it. That is what makes a single branch reassignable: giving
    SECTION 79 / Handover to SECTION 80 must take it away from SECTION 79
    while leaving the rest of SECTION 79 intact.
    """

    def setUp(self):
        super().setUp()
        self.section_79 = Team.objects.create(name='SECTION 79')
        self.section_80 = Team.objects.create(name='SECTION 80')

        self.member_79 = make_user('member79')
        Membership.objects.create(team=self.section_79, user=self.member_79)
        self.member_80 = make_user('member80')
        Membership.objects.create(team=self.section_80, user=self.member_80)

        self.root = Category.objects.create(
            title='SECTION 79', slug='section-79', team=self.section_79)
        self.services = Category.objects.create(
            title='Technical Services', slug='technical-services',
            parent=self.root)
        self.handover = Category.objects.create(
            title='Handover', slug='handover',
            parent=self.root, team=self.section_80)

    def test_subfolder_without_a_team_inherits_the_section(self):
        self.assertIsNone(self.services.team_id)
        self.assertTrue(self.services.can_view(self.member_79))
        self.assertFalse(self.services.can_view(self.member_80))

    def test_subfolder_with_its_own_team_leaves_the_parent_section(self):
        self.assertTrue(self.handover.can_view(self.member_80))
        self.assertFalse(self.handover.can_view(self.member_79))

    def test_reassigning_a_branch_leaves_the_root_alone(self):
        self.assertTrue(self.root.can_view(self.member_79))
        self.assertFalse(self.root.can_view(self.member_80))

    def test_file_in_a_reassigned_branch_follows_the_branch(self):
        document = self.make_file(self.handover, 'handover-pack')
        self.assertTrue(document.can_view(self.member_80))
        self.assertFalse(document.can_view(self.member_79))

    def test_group_restriction_narrows_a_subfolder_and_keeps_its_committee(self):
        """A group allowlist stacks on top of the inherited committee."""
        self.services.access_groups.add(self.council_group)

        # Member of SECTION 79 but not of the named group: denied.
        self.assertFalse(self.services.can_view(self.member_79))
        self.member_79.groups.add(self.council_group)
        self.assertTrue(self.services.can_view(self.member_79))
        # In the group but not in the committee: still denied.
        self.member_80.groups.add(self.council_group)
        self.assertFalse(self.services.can_view(self.member_80))

    def test_group_restriction_on_a_parent_covers_its_children(self):
        self.root.access_groups.add(self.council_group)
        self.assertFalse(self.services.can_view(self.member_79))
        self.member_79.groups.add(self.council_group)
        self.assertTrue(self.services.can_view(self.member_79))

    def test_naming_users_narrows_a_subfolder_to_those_users(self):
        """`Corporate Services` names its own staff; committee is not enough.

        Being a SECTION 79 member grants the section, not a subfolder that
        took the trouble to list who may enter it.
        """
        self.services.access_users.add(self.member_80)

        self.assertFalse(self.services.can_view(self.member_79))
        self.assertTrue(self.services.can_view(self.member_80))
        # The section itself is untouched.
        self.assertTrue(self.root.can_view(self.member_79))

    def test_named_user_and_group_are_alternatives(self):
        self.services.access_users.add(self.member_80)
        self.services.access_groups.add(self.council_group)

        self.member_79.groups.add(self.council_group)
        self.assertTrue(self.services.can_view(self.member_79))
        self.assertTrue(self.services.can_view(self.member_80))
        self.assertFalse(self.services.can_view(self.outsider))

    def test_locked_subfolder_404s_for_the_other_section(self):
        self.client.force_authenticate(self.member_79)
        self.assertEqual(
            self.client.get('/api/categories/handover/').status_code, 404)

    def test_locked_subfolder_is_listed_but_empty_in_the_parent_payload(self):
        self.make_file(self.handover, 'handover-pack')
        self.client.force_authenticate(self.member_79)
        response = self.client.get('/api/categories/section-79/')
        children = {c['slug']: c for c in response.data['children']}

        self.assertTrue(children['technical-services']['can_view'])
        locked = children['handover']
        self.assertFalse(locked['can_view'])
        # No subtree, no counts: the caller may not read inside it.
        self.assertEqual(locked['children'], [])
        self.assertEqual(locked['file_count'], 0)
        self.assertEqual(locked['total_file_count'], 0)

    def test_parent_total_excludes_a_reserved_subfolder(self):
        """The section's own count must not advertise the reserved branch."""
        self.make_file(self.services, 'services-pack')
        self.make_file(self.handover, 'handover-pack')
        self.services.access_users.add(self.member_80)
        # member80 needs the section too, or the root itself is out of reach.
        Membership.objects.create(team=self.section_79, user=self.member_80)

        self.client.force_authenticate(self.member_79)
        root = self.client.get('/api/categories/section-79/').data
        # `services` is reserved for member80, `handover` is SECTION 80's,
        # so member79 reads neither file and must not be told about them.
        self.assertEqual(root['total_file_count'], 0)

        self.client.force_authenticate(self.member_80)
        root = self.client.get('/api/categories/section-79/').data
        # Named on `services` (1 file) and a SECTION 80 member for `handover`
        # (1 file), so both count for them and neither counts for member79.
        self.assertEqual(root['total_file_count'], 2)


class CategoryApiTests(PortalTestCase):
    def test_list_returns_only_visible_roots(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/')
        slugs = {c['slug'] for c in results(response)}
        self.assertEqual(slugs, {'public'})

    def test_include_locked_returns_hidden_roots_flagged(self):
        """The dashboard shows a denied committee as locked rather than
        omitting it, so it asks for the full list and reads `can_view`."""
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/?include_locked=1')

        rows = {c['slug']: c['can_view'] for c in results(response)}
        self.assertEqual(rows, {'public': True, 'restricted': False})

    def test_include_locked_does_not_leak_files_or_counts(self):
        """A locked folder reports itself as locked and exposes none of its
        own files — the flag is about the folder, not a way in."""
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/?include_locked=1')
        restricted = next(
            c for c in results(response) if c['slug'] == 'restricted')

        self.assertFalse(restricted['can_view'])
        self.assertEqual(restricted['file_count'], 0)

        detail = self.client.get('/api/categories/restricted/')
        self.assertEqual(detail.status_code, 404)

    def test_locked_category_tree_stays_cheap(self):
        """The dashboard asks for the whole tree on every load.

        Each folder used to be walked with its own ACL queries (379 on the
        real dataset); the tree is now preloaded and ACL decisions memoised
        per response. The cap keeps that from regressing unnoticed.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.force_authenticate(self.bob)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get('/api/categories/?include_locked=1')

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries.captured_queries), 15)

    def test_detail_404_for_hidden_category(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/restricted/')
        self.assertEqual(response.status_code, 404)

    def test_files_action_filters_by_acl(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/public/files/')
        titles = {f['title'] for f in results(response)}
        self.assertEqual(titles, {'public-file'})

    def test_anonymous_access_is_rejected(self):
        response = self.client.get('/api/categories/')
        self.assertEqual(response.status_code, 401)

    def test_staff_without_superuser_cannot_create_category(self):
        self.bob.is_staff = True
        self.bob.save(update_fields=['is_staff'])
        self.client.force_authenticate(self.bob)

        response = self.client.post('/api/categories/', {
            'title': 'Staff Attempt',
            'slug': 'staff-attempt',
        }, format='json')

        self.assertEqual(response.status_code, 403)

    def test_superadmin_can_create_category(self):
        self.client.force_authenticate(self.admin)

        response = self.client.post('/api/categories/', {
            'title': 'New Shelf',
            'slug': 'new-shelf',
        }, format='json')

        self.assertEqual(response.status_code, 201)

    def test_new_root_folder_is_parked_in_restricted_access(self):
        """A folder nobody has classified must not be open to everyone.

        The creator here has no active committee, so the folder lands in
        RESTRICTED ACCESS: deny-all stays explicit and shows up in the admin
        instead of looking like an empty field somebody forgot.
        """
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/categories/', {
            'title': 'Unclassified', 'slug': 'unclassified',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        created = Category.objects.get(slug='unclassified')
        self.assertIsNotNone(created.team)
        self.assertEqual(created.team.slug, 'restricted-access')
        # Nobody is a member, so it is closed to everyone but superusers.
        self.assertFalse(created.can_view(self.alice))
        self.assertTrue(created.can_view(self.admin))

    def test_new_subfolder_inherits_instead_of_copying_a_team(self):
        """A subfolder keeps a blank team so it follows its parent.

        Copying the parent's team would silently survive a later
        reassignment of the branch.
        """
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/categories/', {
            'title': 'Child', 'slug': 'child-of-public',
            'parent': self.public_cat.slug,
        }, format='json')

        self.assertEqual(response.status_code, 201)
        child = Category.objects.get(slug='child')
        self.assertIsNone(child.team_id)
        self.assertFalse(child.can_view(self.outsider))
        self.assertTrue(child.can_view(self.bob))

    def test_gallery_flag_and_cover_photo_are_serialized(self):
        """A gallery is declared, not deduced, and carries a tile image."""
        self.public_cat.is_gallery = True
        photo = StoredFile.objects.create(
            category=self.public_cat, title='Swearing in', slug='swearing-in',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/swearing-in.jpg',
            mime_type='image/jpeg',
        )
        self.public_cat.cover_file = photo
        self.public_cat.save(update_fields=['is_gallery', 'cover_file'])

        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/public/')

        self.assertTrue(response.data['is_gallery'])
        self.assertEqual(response.data['cover_url'],
                         'https://example.com/swearing-in.jpg')

    def test_cover_url_falls_back_to_the_first_image(self):
        self.public_cat.is_gallery = True
        self.public_cat.save(update_fields=['is_gallery'])
        StoredFile.objects.create(
            category=self.public_cat, title='Proceedings', slug='proceedings',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/proceedings.jpg',
            mime_type='image/jpeg',
        )

        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/public/')
        self.assertEqual(response.data['cover_url'],
                         'https://example.com/proceedings.jpg')

    def test_cover_url_is_withheld_from_a_locked_folder(self):
        """A thumbnail path is still a disclosure."""
        self.restricted_cat.is_gallery = True
        self.restricted_cat.save(update_fields=['is_gallery'])

        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/categories/?include_locked=1')
        row = next(c for c in results(response) if c['slug'] == 'restricted')

        self.assertFalse(row['can_view'])
        self.assertIsNone(row['cover_url'])

    def test_admin_can_set_the_cover_from_the_api(self):
        photo = StoredFile.objects.create(
            category=self.public_cat, title='Chamber', slug='chamber',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/chamber.jpg',
            mime_type='image/jpeg',
        )
        self.client.force_authenticate(self.admin)
        response = self.client.patch('/api/categories/public/', {
            'cover_file': photo.id, 'is_gallery': True,
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.public_cat.refresh_from_db()
        self.assertEqual(self.public_cat.cover_file_id, photo.id)
        self.assertTrue(self.public_cat.is_gallery)
        self.assertEqual(response.data['cover_file_id'], photo.id)

    def test_cover_must_belong_to_the_folder(self):
        """A cover is one of the folder's own photos, not an arbitrary file."""
        other = Category.objects.create(title='Elsewhere', slug='elsewhere')
        photo = StoredFile.objects.create(
            category=other, title='Outsider', slug='outsider',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/outsider.jpg',
            mime_type='image/jpeg',
        )
        self.client.force_authenticate(self.admin)
        response = self.client.patch('/api/categories/public/', {
            'cover_file': photo.id,
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_non_admin_cannot_set_the_cover(self):
        self.client.force_authenticate(self.bob)
        response = self.client.patch('/api/categories/public/', {
            'is_gallery': True,
        }, format='json')
        self.assertEqual(response.status_code, 403)


class StoredFileAdminFormTests(TestCase):
    """Admin must explain missing payloads instead of raising the DB constraint."""

    def setUp(self):
        self.category = Category.objects.create(
            title='Policies', slug='policies',
        )

    def build_form(self, storage, files=None, **overrides):
        data = {
            'title': 'By-law',
            'slug': 'by-law',
            'description': '',
            'category': self.category.pk,
            'storage': storage,
            'is_published': 'on',
        }
        data.update(overrides)
        return StoredFileAdminForm(data=data, files=files)

    def test_local_resource_requires_an_upload(self):
        form = self.build_form(StoredFile.StorageKind.LOCAL)
        self.assertFalse(form.is_valid())
        self.assertIn('local_file', form.errors)

    def test_external_resource_requires_a_url(self):
        form = self.build_form(StoredFile.StorageKind.EXTERNAL)
        self.assertFalse(form.is_valid())
        self.assertIn('external_url', form.errors)

    def test_external_resource_accepts_a_url(self):
        form = self.build_form(
            StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/policy.pdf',
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_local_resource_accepts_an_upload(self):
        form = self.build_form(
            StoredFile.StorageKind.LOCAL,
            files={'local_file': SimpleUploadedFile('policy.txt', b'policy')},
        )
        self.assertTrue(form.is_valid(), form.errors)


class FileApiTests(PortalTestCase):
    def test_list_filters_acl_and_drafts(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/files/')
        titles = {f['title'] for f in results(response)}
        self.assertEqual(titles, {'public-file'})

    def test_detail_404_when_not_visible(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get(f'/api/files/{self.restricted_file.id}/')
        self.assertEqual(response.status_code, 404)

    def test_local_download_increments_count_and_logs(self):
        self.client.force_authenticate(self.alice)
        response = self.client.get(f'/api/files/{self.restricted_file.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.restricted_file.refresh_from_db()
        self.assertEqual(self.restricted_file.download_count, 1)
        self.assertEqual(DownloadLog.objects.filter(
            file=self.restricted_file, user=self.alice).count(), 1)

    def test_external_download_returns_url(self):
        external = self.make_file(self.public_cat, 'external', external=True)
        self.client.force_authenticate(self.bob)
        response = self.client.get(f'/api/files/{external.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['url'], 'https://example.com/file.pdf')

    def test_download_of_hidden_file_is_404(self):
        self.client.force_authenticate(self.bob)
        response = self.client.get(f'/api/files/{self.restricted_file.id}/download/')
        self.assertEqual(response.status_code, 404)


class UploadApiTests(PortalTestCase):
    def _upload(self, name='notes.txt'):
        return self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile(name, b'content', content_type='text/plain'),
            'title': 'Notes',
            'slug': 'notes',
            'category': self.public_cat.slug,
        }, format='multipart')

    def test_non_staff_cannot_upload(self):
        self.client.force_authenticate(self.alice)
        self.assertEqual(self._upload().status_code, 403)

    def test_staff_without_superuser_cannot_upload(self):
        self.alice.is_staff = True
        self.alice.save(update_fields=['is_staff'])
        self.client.force_authenticate(self.alice)
        self.assertEqual(self._upload().status_code, 403)

    def test_disallowed_extension_is_rejected(self):
        self.client.force_authenticate(self.admin)
        response = self._upload('malware.exe')
        self.assertEqual(response.status_code, 400)

    def test_title_drops_the_extension(self):
        """The title is the document's name; the type is an icon, not text."""
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('LEVIES POLICY 2026.PDF', b'payload'),
        }, format='multipart')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['title'], 'LEVIES POLICY 2026')
        self.assertEqual(response.data['extension'], 'pdf')

    def test_typed_title_keeps_dots_that_are_not_the_extension(self):
        """Only the file's own extension is stripped — version dots survive."""
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('bylaw.pdf', b'payload'),
            'title': 'By-law v1.2',
        }, format='multipart')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['title'], 'By-law v1.2')

    def test_typed_title_repeating_the_extension_is_cleaned(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('budget.xlsx', b'payload'),
            'title': 'Budget 2026.xlsx',
        }, format='multipart')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['title'], 'Budget 2026')

    def test_microsoft_office_formats_are_accepted(self):
        """Every Office family, including the macro-enabled variants.

        `.xlsm` was rejected while `.xlsx` was allowed, which blocked the
        gazette spreadsheets this portal exists to hold.
        """
        office = [
            'docm', 'dotx', 'dotm',
            'xlsm', 'xlsb', 'xltx', 'xltm',
            'pptm', 'potx', 'ppsx', 'ppsm',
            'xml',
        ]
        self.client.force_authenticate(self.admin)
        for index, ext in enumerate(office):
            response = self.client.post('/api/files/upload/', {
                'file': SimpleUploadedFile(
                    f'sheet-{index}.{ext}', b'payload',
                    content_type='application/octet-stream'),
                'title': f'Doc {ext}',
                'slug': f'doc-{ext}',
            }, format='multipart')
            self.assertEqual(
                response.status_code, 201,
                f'.{ext} was rejected: {response.data}',
            )

    def test_outlook_message_files_are_not_accepted(self):
        """`.msg` is deliberately excluded — it is mail, not a record."""
        self.client.force_authenticate(self.admin)
        response = self._upload('mail.msg')
        self.assertEqual(response.status_code, 400)

    def test_frontend_allow_list_matches_the_backend(self):
        """The dropzone filters before uploading, so a drift is invisible.

        Parsed from the TypeScript source rather than duplicated here: the
        point is to fail when the two lists stop agreeing.
        """
        import re
        from pathlib import Path

        source = (Path(__file__).resolve().parent.parent.parent
                  / 'frontend' / 'lib' / 'file-types.ts')
        if not source.exists():
            self.skipTest('frontend submodule not checked out')

        block = re.search(
            r'ALLOWED_UPLOAD_EXTENSIONS = new Set\(\[(.*?)\]\)',
            source.read_text(), re.S)
        self.assertIsNotNone(block, 'allow-list not found in file-types.ts')
        frontend = set(re.findall(r"'([a-z0-9]+)'", block.group(1)))

        backend = StoredFileViewSet.ALLOWED_EXTENSIONS
        self.assertEqual(
            frontend, backend,
            'frontend and backend upload allow-lists disagree: '
            f'only frontend={sorted(frontend - backend)}, '
            f'only backend={sorted(backend - frontend)}',
        )

    def test_upload_creates_file_and_log(self):
        self.client.force_authenticate(self.admin)
        response = self._upload()
        self.assertEqual(response.status_code, 201)
        uploaded = StoredFile.objects.get(title='Notes')
        self.assertTrue(UploadLog.objects.filter(
            file=uploaded, action=UploadLog.Action.CREATED).exists())

    def test_upload_without_category_files_at_root(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('root.txt', b'root', content_type='text/plain'),
            'title': 'Root file',
            'slug': 'root-file',
        }, format='multipart')
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data['category'])
        self.assertIsNone(StoredFile.objects.get(slug='root-file').category)

    def test_root_filter_lists_only_uncategorised_files(self):
        root_file = self.make_file(None, 'loose-file')
        # Unfiled documents are denied by default; name this one's reader.
        root_file.access_groups.add(self.members_group)
        self.client.force_authenticate(self.bob)
        response = self.client.get('/api/files/?category=root')
        ids = {f['id'] for f in results(response)}
        self.assertEqual(ids, {root_file.id})

    def test_duplicate_file_name_gets_unique_slug(self):
        self.client.force_authenticate(self.admin)
        first = self._upload('notes.txt')
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.data['slug'], 'notes')

        second = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('notes.txt', b'other', content_type='text/plain'),
        }, format='multipart')
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.data['slug'], 'notes-2')
        # Filename-derived titles are suffixed so duplicates stay distinguishable,
        # and carry no extension — the type is shown as an icon instead.
        self.assertEqual(second.data['title'], 'notes (2)')
        self.assertEqual(second.data['extension'], 'txt')

        third = self.client.post('/api/files/upload/', {
            'file': SimpleUploadedFile('notes.txt', b'third', content_type='text/plain'),
            'title': 'Notes',
        }, format='multipart')
        self.assertEqual(third.data['slug'], 'notes-3')
        self.assertEqual(
            StoredFile.objects.filter(slug__startswith='notes').count(), 3)

    def test_bulk_delete_removes_selected_files(self):
        self.client.force_authenticate(self.admin)
        extra = self.make_file(self.public_cat, 'bulk-extra')
        ids = [self.public_file.id, extra.id]

        response = self.client.post(
            '/api/files/bulk-delete/', {'ids': ids}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['deleted'], 2)
        self.assertFalse(StoredFile.objects.filter(pk__in=ids).exists())
        # Unselected files are untouched.
        self.assertTrue(StoredFile.objects.filter(
            pk=self.restricted_file.pk).exists())

    def test_bulk_delete_rejects_unknown_ids(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            '/api/files/bulk-delete/',
            {'ids': [self.public_file.id, 999999]},
            format='json',
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(StoredFile.objects.filter(
            pk=self.public_file.pk).exists())

    def test_bulk_delete_requires_staff(self):
        self.client.force_authenticate(self.alice)
        response = self.client.post(
            '/api/files/bulk-delete/',
            {'ids': [self.public_file.id]},
            format='json',
        )
        self.assertEqual(response.status_code, 403)

    def test_replace_writes_replaced_log(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(
            f'/api/files/{self.public_file.id}/replace/',
            {'file': SimpleUploadedFile('new.txt', b'new content')},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(UploadLog.objects.filter(
            file=self.public_file, action=UploadLog.Action.REPLACED).exists())


class ArchiveLifecycleTests(PortalTestCase):
    """Manual archives: file in by hand, seal, purge after retention."""

    def make_archive(self, slug='old-pack', sealed=False, days_retained=400):
        """A manual archive folder, optionally sealed and already expired."""
        archive = Category.objects.create(
            title=slug, slug=slug, is_archive=True,
        )
        archive.access_groups.add(self.members_group)
        if sealed:
            archive.archived_at = timezone.now()
            archive.retain_until = (
                timezone.localdate() - timedelta(days=days_retained)
            )
            archive.save(update_fields=['archived_at', 'retain_until'])
        return archive

    def test_move_to_archive_files_the_selected_documents(self):
        archive = self.make_archive()
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/move-to-archive/', {
            'ids': [self.public_file.id],
            'category': archive.slug,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.public_file.refresh_from_db()
        self.assertEqual(self.public_file.category_id, archive.id)
        # The link must survive the move.
        self.assertEqual(self.public_file.slug, 'public-file')

    def test_move_to_a_sealed_archive_is_refused(self):
        archive = self.make_archive(sealed=True)
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/move-to-archive/', {
            'ids': [self.public_file.id],
            'category': archive.slug,
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_move_requires_an_archive_destination(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/files/move-to-archive/', {
            'ids': [self.public_file.id],
            'category': self.public_cat.slug,
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_seal_stamps_twelve_month_retention(self):
        archive = self.make_archive()
        self.client.force_authenticate(self.admin)
        response = self.client.post(f'/api/categories/{archive.slug}/seal/')
        self.assertEqual(response.status_code, 200)
        archive.refresh_from_db()
        self.assertIsNotNone(archive.archived_at)
        self.assertEqual(
            archive.retain_until,
            (timezone.localdate() + timedelta(days=360)),
        )

    def test_purge_refuses_before_retention_expires(self):
        archive = self.make_archive(sealed=True, days_retained=-1)
        self.client.force_authenticate(self.admin)
        response = self.client.post(f'/api/categories/{archive.slug}/purge/')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Category.objects.filter(pk=archive.pk).exists())

    def test_purge_deletes_expired_archive_and_payloads(self):
        archive = self.make_archive(sealed=True)
        self.public_file.category = archive
        self.public_file.save(update_fields=['category'])
        payload_path = self.public_file.local_file.path

        self.client.force_authenticate(self.admin)
        response = self.client.post(f'/api/categories/{archive.slug}/purge/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['files_deleted'], 1)
        self.assertFalse(Category.objects.filter(pk=archive.pk).exists())
        self.assertFalse(StoredFile.objects.filter(
            pk=self.public_file.pk).exists())
        self.assertFalse(os.path.exists(payload_path))

    def test_purge_requires_content_permission(self):
        archive = self.make_archive(sealed=True)
        self.client.force_authenticate(self.alice)
        response = self.client.post(f'/api/categories/{archive.slug}/purge/')
        self.assertEqual(response.status_code, 403)


class ArchiveRetentionReminderTests(PortalTestCase):
    """The weekly reminder lists expired archives and never deletes."""

    def _expired_archive(self):
        archive = Category.objects.create(
            title='Expired pack', slug='expired-pack', is_archive=True,
        )
        archive.archived_at = timezone.now()
        archive.retain_until = timezone.localdate() - timedelta(days=5)
        archive.save(update_fields=['archived_at', 'retain_until'])
        return archive

    def test_dry_run_lists_expired_archives(self):
        archive = self._expired_archive()
        out = StringIO()
        call_command('check_archive_retention', '--dry-run', stdout=out)
        self.assertIn('Expired pack', out.getvalue())
        self.assertIn(archive.slug, out.getvalue())
        self.assertTrue(Category.objects.filter(pk=archive.pk).exists())

    def test_nothing_to_send_when_no_archive_has_expired(self):
        out = StringIO()
        call_command('check_archive_retention', stdout=out)
        self.assertIn('Nothing to send', out.getvalue())

    def test_reminder_emails_the_given_address(self):
        self._expired_archive()
        out = StringIO()
        call_command('check_archive_retention', '--to', 'clerk@example.com',
                     stdout=out)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['clerk@example.com'])
        self.assertIn('past retention', mail.outbox[0].subject)


class SocialApiTests(PortalTestCase):
    def setUp(self):
        super().setUp()
        grant(self.bob, 'comment')
        grant(self.bob, 'rate')

    def test_comment_on_visible_file_is_created(self):
        self.client.force_authenticate(self.bob)
        response = self.client.post('/api/comments/', {
            'content_type': ContentType.objects.get_for_model(StoredFile).id,
            'object_id': self.public_file.id,
            'text': 'Nice document',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Comment.objects.count(), 1)

    def test_comment_on_hidden_file_is_rejected(self):
        self.client.force_authenticate(self.bob)
        response = self.client.post('/api/comments/', {
            'content_type': ContentType.objects.get_for_model(StoredFile).id,
            'object_id': self.restricted_file.id,
            'text': 'Should fail',
        })
        self.assertEqual(response.status_code, 400)

    def test_comment_with_invalid_content_type_is_rejected(self):
        self.client.force_authenticate(self.bob)
        response = self.client.post('/api/comments/', {
            'content_type': 999999,
            'object_id': 1,
            'text': 'Bad target',
        })
        self.assertEqual(response.status_code, 400)

    def test_rating_upserts_single_row(self):
        self.client.force_authenticate(self.bob)
        payload = {
            'content_type': ContentType.objects.get_for_model(StoredFile).id,
            'object_id': self.public_file.id,
            'value': 5,
        }
        self.assertEqual(self.client.post('/api/ratings/', payload).status_code, 201)
        payload['value'] = 3
        self.assertEqual(self.client.post('/api/ratings/', payload).status_code, 201)
        rating = Rating.objects.get(user=self.bob)
        self.assertEqual(rating.value, 3)
        self.assertEqual(Rating.objects.count(), 1)

    def test_rating_hidden_file_is_rejected(self):
        self.client.force_authenticate(self.bob)
        response = self.client.post('/api/ratings/', {
            'content_type': ContentType.objects.get_for_model(StoredFile).id,
            'object_id': self.restricted_file.id,
            'value': 4,
        })
        self.assertEqual(response.status_code, 400)


class SharedLinkApiTests(PortalTestCase):
    def setUp(self):
        super().setUp()
        grant(self.alice, 'share_files')

    def create_link(self, **overrides):
        payload = {'expires_in_hours': 24, 'password': ''}
        payload.update(overrides)
        self.client.force_authenticate(self.alice)
        return self.client.post(
            f'/api/files/{self.public_file.id}/share/', payload, format='json',
        )

    def test_creation_requires_authentication(self):
        response = self.client.post(
            f'/api/files/{self.public_file.id}/share/', {},
        )
        self.assertEqual(response.status_code, 401)

    def test_requires_share_files_capability(self):
        self.client.force_authenticate(self.bob)
        self.assertEqual(self.client.get('/api/shared-links/').status_code, 403)
        self.assertEqual(self.client.post(
            f'/api/files/{self.public_file.id}/share/', {},
        ).status_code, 403)

    def test_non_shareable_category_blocks_link_creation(self):
        Category.objects.filter(pk=self.public_cat.pk).update(is_shareable=False)
        self.assertEqual(self.create_link().status_code, 403)

    def test_disabling_sharing_kills_existing_link(self):
        token = self.create_link().data['token']
        Category.objects.filter(pk=self.public_cat.pk).update(is_shareable=False)
        self.assertEqual(self.client.get(f'/api/shared/{token}/').status_code, 404)

    def test_creation_returns_token_and_expiry(self):
        response = self.create_link(password='council')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['has_password'])
        self.assertTrue(response.data['is_active'])
        self.assertIsNotNone(response.data['expires_at'])
        self.assertEqual(len(response.data['token']), 43)

    def test_blank_expiry_means_never(self):
        response = self.create_link(expires_in_hours=None)
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data['expires_at'])

    def test_invalid_expiry_is_rejected(self):
        self.assertEqual(self.create_link(expires_in_hours='abc').status_code, 400)
        self.assertEqual(self.create_link(expires_in_hours=-5).status_code, 400)

    def test_public_detail_is_accessible_without_auth(self):
        token = self.create_link().data['token']
        response = self.client.get(f'/api/shared/{token}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['file']['id'], self.public_file.id)

    def test_password_gate(self):
        token = self.create_link(password='council').data['token']
        self.assertEqual(self.client.get(f'/api/shared/{token}/').status_code, 401)
        self.assertEqual(self.client.get(
            f'/api/shared/{token}/?password=wrong').status_code, 401)
        self.assertEqual(self.client.get(
            f'/api/shared/{token}/?password=council').status_code, 200)
        self.assertEqual(self.client.get(
            f'/api/shared/{token}/', HTTP_X_SHARE_PASSWORD='council',
        ).status_code, 200)

    def test_expired_link_is_gone(self):
        token = self.create_link().data['token']
        SharedLink.objects.filter(token=token).update(
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        self.assertEqual(self.client.get(f'/api/shared/{token}/').status_code, 404)

    def test_revoked_link_is_gone(self):
        token = self.create_link().data['token']
        SharedLink.objects.filter(token=token).update(is_revoked=True)
        self.assertEqual(self.client.get(f'/api/shared/{token}/').status_code, 404)

    def test_public_download_logs_and_increments(self):
        token = self.create_link().data['token']
        response = self.client.get(f'/api/shared/{token}/download/')
        self.assertEqual(response.status_code, 200)
        self.public_file.refresh_from_db()
        self.assertEqual(self.public_file.download_count, 1)
        self.assertTrue(DownloadLog.objects.filter(
            file=self.public_file, user=None).exists())

    def test_external_shared_download_returns_url(self):
        external = self.make_file(self.public_cat, 'shared-external', external=True)
        self.client.force_authenticate(self.alice)
        token = self.client.post(
            f'/api/files/{external.id}/share/', {'expires_in_hours': 24},
        ).data['token']
        response = self.client.get(f'/api/shared/{token}/download/')
        self.assertEqual(response.data['url'], 'https://example.com/file.pdf')

    def test_list_is_scoped_to_owner(self):
        self.create_link()
        grant(self.bob, 'share_files')
        self.client.force_authenticate(self.bob)
        self.assertEqual(results(self.client.get('/api/shared-links/')), [])
        self.client.force_authenticate(self.admin)
        self.assertEqual(len(results(self.client.get('/api/shared-links/'))), 1)

    def test_delete_revokes_instead_of_deleting(self):
        token = self.create_link().data['token']
        response = self.client.delete(f'/api/shared-links/{token}/')
        self.assertEqual(response.status_code, 204)
        link = SharedLink.objects.get(token=token)
        self.assertTrue(link.is_revoked)

