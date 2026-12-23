"""Focused tests for the feature registry, capability gates, and module switches."""

from django.contrib.auth.models import Permission, User
from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.permissions import grant_default_capabilities
from documents.models import Category, SharedLink, StoredFile

from .models import Membership, Team, UserProfile


def make_user(username, **kwargs):
    user = User.objects.create_user(
        username=username, password='pass12345', **kwargs,
    )
    profile = user.profile
    profile.must_change_password = False
    profile.save(update_fields=['must_change_password'])
    return user


def grant(user, codename):
    user.user_permissions.add(Permission.objects.get(codename=codename))


@override_settings(AUTHENTIK_API_URL='')
class FeatureRegistryTests(APITestCase):
    def setUp(self):
        self.admin = make_user(
            'root', is_staff=True, is_superuser=True,
        )
        self.user = make_user('councillor')

    def test_portal_created_users_get_ordinary_member_capabilities(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post('/api/access/users/', {
            'username': 'newcouncillor',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        created = User.objects.get(username='newcouncillor')
        for codename in ('comment', 'rate', 'view_meetings'):
            self.assertTrue(
                created.has_perm(self._permission_label(codename)),
                codename,
            )
        for codename in (
            'view_complaints', 'escalate_complaints', 'use_service_requests',
        ):
            self.assertFalse(
                created.has_perm(self._permission_label(codename)),
                codename,
            )

    def test_wardless_user_cannot_use_ward_capabilities_even_if_granted(self):
        for codename in (
            'view_complaints', 'escalate_complaints', 'use_service_requests',
        ):
            grant(self.user, codename)
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)

        me = self.client.get('/api/auth/me/')
        self.assertFalse(me.data['features']['complaints'])
        self.assertFalse(me.data['features']['service_requests'])
        self.assertEqual(self.client.get('/api/complaints/').status_code, 403)
        self.assertEqual(
            self.client.post('/api/complaints/1/escalate/').status_code, 403,
        )
        self.assertEqual(
            self.client.get('/api/service-requests/').status_code, 403,
        )
        self.assertFalse(me.data['capabilities']['view_complaints'])
        self.assertFalse(me.data['capabilities']['escalate_complaints'])
        self.assertFalse(me.data['capabilities']['use_service_requests'])

        self.client.force_authenticate(self.admin)
        access = self.client.get('/api/access/users/')
        self.assertIsInstance(access.data, list)
        wardless = next(
            row for row in access.data
            if row['id'] == self.user.id
        )
        self.assertFalse(wardless['capabilities']['view_complaints'])
        self.assertFalse(wardless['capabilities']['escalate_complaints'])
        self.assertFalse(wardless['capabilities']['use_service_requests'])

    def test_wardless_superuser_cannot_use_ward_capabilities(self):
        self.client.force_authenticate(self.admin)

        self.assertEqual(self.client.get('/api/complaints/').status_code, 403)
        self.assertEqual(
            self.client.post('/api/complaints/1/escalate/').status_code, 403,
        )
        self.assertEqual(
            self.client.get('/api/service-requests/').status_code, 403,
        )

    def test_access_manager_can_override_ward_capabilities(self):
        self.client.force_authenticate(self.admin)
        url = f'/api/access/users/{self.user.id}/'

        allowed = self.client.patch(url, {
            'view_complaints': True,
            'escalate_complaints': True,
            'use_service_requests': True,
        }, format='json')
        self.assertEqual(allowed.status_code, 200)
        self.user = User.objects.get(pk=self.user.pk)
        self.assertIsNone(self.user.profile.ward)
        for field in (
            'view_complaints', 'escalate_complaints', 'use_service_requests',
        ):
            self.assertTrue(allowed.data['capabilities'][field], field)

        self.client.force_authenticate(self.user)
        me = self.client.get('/api/auth/me/')
        self.assertTrue(me.data['features']['complaints'])
        self.assertTrue(me.data['features']['service_requests'])

        self.client.force_authenticate(self.admin)
        denied = self.client.patch(url, {
            'view_complaints': False,
            'escalate_complaints': False,
            'use_service_requests': False,
        }, format='json')
        self.assertEqual(denied.status_code, 200)
        for field in (
            'view_complaints', 'escalate_complaints', 'use_service_requests',
        ):
            self.assertFalse(denied.data['capabilities'][field], field)

        assigned = self.client.patch(url, {
            'ward': 22,
            'view_complaints': True,
            'escalate_complaints': True,
            'use_service_requests': True,
        }, format='json')
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(assigned.data['ward'], 22)
        self.assertTrue(assigned.data['capabilities']['view_complaints'])

        cleared = self.client.patch(url, {'ward': None}, format='json')
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.data['ward'])
        for field in (
            'view_complaints', 'escalate_complaints', 'use_service_requests',
        ):
            self.assertTrue(cleared.data['capabilities'][field], field)

    def test_admin_can_override_ward_capabilities_on_superuser_account(self):
        self.client.force_authenticate(self.admin)
        url = f'/api/access/users/{self.admin.id}/'

        allowed = self.client.patch(url, {
            'view_complaints': True,
            'escalate_complaints': True,
            'use_service_requests': True,
        }, format='json')
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(allowed.data['capabilities']['view_complaints'])

        me = self.client.get('/api/auth/me/')
        self.assertTrue(me.data['features']['complaints'])
        self.assertTrue(me.data['features']['service_requests'])

        denied = self.client.patch(url, {
            'view_complaints': False,
            'escalate_complaints': False,
            'use_service_requests': False,
        }, format='json')
        self.assertEqual(denied.status_code, 200)
        self.assertFalse(denied.data['capabilities']['view_complaints'])
        me = self.client.get('/api/auth/me/')
        self.assertFalse(me.data['features']['complaints'])
        self.assertFalse(me.data['features']['service_requests'])
        self.assertEqual(self.client.get('/api/complaints/').status_code, 403)
        self.assertEqual(
            self.client.post('/api/complaints/1/escalate/').status_code, 403,
        )
        self.assertEqual(
            self.client.get('/api/service-requests/').status_code, 403,
        )

    @staticmethod
    def _permission_label(codename):
        permission = Permission.objects.get(codename=codename)
        return (
            f'{permission.content_type.app_label}.'
            f'{permission.codename}'
        )

    def test_me_reports_feature_map(self):
        grant_default_capabilities(self.user)
        self.client.force_authenticate(self.user)
        response = self.client.get('/api/auth/me/')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['features']['resources'])
        self.assertTrue(response.data['features']['comments'])
        self.assertFalse(response.data['features']['sharing'])
        # Archive is not implemented, so its module switch defaults off.
        self.assertFalse(response.data['features']['archive'])

    def test_staff_feature_map_keeps_platform_tools(self):
        staff = make_user('staff', is_staff=True)
        self.client.force_authenticate(staff)
        response = self.client.get('/api/auth/me/')

        self.assertTrue(response.data['features']['calendar'])
        self.assertTrue(response.data['features']['analytics'])
        self.assertTrue(response.data['features']['document_health'])
        # Staff status alone is not access administration.
        self.assertFalse(response.data['features']['access_admin'])

    @override_settings(FEATURE_COMPLAINTS_ENABLED=False)
    def test_module_switch_blocks_api_even_with_capability(self):
        grant(self.user, 'view_complaints')
        self.client.force_authenticate(self.user)

        self.assertEqual(
            self.client.get('/api/complaints/').status_code, 403,
        )
        self.client.force_authenticate(self.user)
        me = self.client.get('/api/auth/me/')
        self.assertFalse(me.data['features']['complaints'])

    @override_settings(FEATURE_SHARING_ENABLED=False)
    def test_sharing_module_off_blocks_link_management(self):
        grant(self.user, 'share_files')
        self.client.force_authenticate(self.user)
        self.assertEqual(
            self.client.get('/api/shared-links/').status_code, 403,
        )

    def test_public_share_dies_when_sharing_is_switched_off(self):
        category = Category.objects.create(title='Public', slug='public')
        category.access_users.add(self.user)
        file_obj = StoredFile.objects.create(
            category=category,
            title='Agenda',
            slug='agenda',
            storage=StoredFile.StorageKind.EXTERNAL,
            external_url='https://example.com/agenda.pdf',
            mime_type='application/pdf',
        )
        shared = SharedLink.objects.create(
            file=file_obj, created_by=self.user,
        )

        response = self.client.get(f'/api/shared/{shared.token}/')
        self.assertEqual(response.status_code, 200)

        with override_settings(FEATURE_SHARING_ENABLED=False):
            response = self.client.get(f'/api/shared/{shared.token}/')
            self.assertEqual(response.status_code, 404)

    def test_calendar_view_requires_its_capability(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(
            self.client.get('/api/meetings/').status_code, 403,
        )

        grant(self.user, 'view_meetings')
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)
        self.assertEqual(
            self.client.get('/api/meetings/').status_code, 200,
        )

    def test_comment_requires_its_capability(self):
        self.client.force_authenticate(self.user)
        response = self.client.post('/api/comments/', {
            'content_type': 1, 'object_id': 1, 'text': 'Hello',
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_manage_teams_capability_allows_committee_creation(self):
        grant(self.user, 'manage_teams')
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)

        response = self.client.post(
            '/api/teams/', {'name': 'Section 79'}, format='json',
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(Membership.objects.filter(
            team__slug='section-79', user=self.user,
            role=Membership.Role.OWNER,
        ).exists())

    def test_manage_access_capability_can_create_and_grant(self):
        grant(self.user, 'manage_access')
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)

        created = self.client.post('/api/access/users/', {
            'username': 'delegated-user',
        }, format='json')
        self.assertEqual(created.status_code, 201)

        target = User.objects.get(username='delegated-user')
        updated = self.client.patch(
            f'/api/access/users/{target.id}/',
            {'share_files': True}, format='json',
        )
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(updated.data['capabilities']['share_files'])

    def test_access_manager_cannot_revoke_own_access(self):
        grant(self.user, 'manage_access')
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)

        response = self.client.patch(
            f'/api/access/users/{self.user.id}/',
            {'manage_access': False}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.has_perm('accounts.manage_access'))

@override_settings(AUTHENTIK_API_URL='')
class ProportionalCouncillorAccessTests(APITestCase):
    """A PR seat covers the whole municipality, so it needs no profile ward."""

    def setUp(self):
        self.pr = make_user('prcouncillor')
        profile = self.pr.profile
        profile.group_category = UserProfile.GroupCategory.PR_COUNCILLOR
        profile.ward = None
        profile.save(update_fields=['group_category', 'ward'])
        grant(self.pr, 'use_service_requests')
        self.pr = User.objects.get(pk=self.pr.pk)

    def test_pr_councillor_without_a_ward_may_use_service_requests(self):
        self.client.force_authenticate(self.pr)

        me = self.client.get('/api/auth/me/')
        self.assertTrue(me.data['features']['service_requests'])
        self.assertTrue(me.data['capabilities']['use_service_requests'])
        self.assertNotEqual(
            self.client.get('/api/service-requests/').status_code, 403,
        )

    def test_pr_seat_alone_does_not_grant_ward_switching(self):
        """A PR seat makes switching possible, never automatic: an explicit
        deny in Access Control must stay a deny."""
        from accounts.features import user_may_switch_wards

        self.assertFalse(user_may_switch_wards(self.pr))
        self.assertFalse(user_may_switch_wards(make_user('plain')))

    def test_pr_councillor_may_pick_the_ward_they_work_in_when_granted(self):
        from accounts.features import user_may_switch_wards

        grant(self.pr, 'switch_wards')
        self.pr = User.objects.get(pk=self.pr.pk)
        self.assertTrue(user_may_switch_wards(self.pr))

    def test_ward_councillor_stays_pinned_to_their_ward(self):
        ward_member = make_user('wardcouncillor')
        profile = ward_member.profile
        profile.group_category = UserProfile.GroupCategory.WARD_COUNCILLOR
        profile.ward = 9
        profile.save(update_fields=['group_category', 'ward'])

        from accounts.features import user_may_switch_wards, working_ward

        self.assertFalse(user_may_switch_wards(ward_member))
        self.assertEqual(working_ward(ward_member), 9)
