from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework.test import APITestCase

from accounts.models import Membership, Team
from accounts.tests import make_user


class CommitteeHierarchyTests(TestCase):
    def setUp(self):
        self.council = Team.objects.create(name='COUNCIL')
        self.section_79 = Team.objects.create(
            name='SECTION 79', parent=self.council)
        self.services = Team.objects.create(
            name='Technical Services', parent=self.section_79)

    def test_top_level_committee_has_no_parent(self):
        self.assertTrue(self.council.is_root)
        self.assertIsNone(self.council.parent)

    def test_parent_exposes_its_sub_committees(self):
        self.assertEqual(
            set(self.council.children.values_list('name', flat=True)),
            {'SECTION 79'},
        )

    def test_ancestors_run_nearest_first(self):
        self.assertEqual(
            [team.name for team in self.services.ancestors()],
            ['SECTION 79', 'COUNCIL'],
        )

    def test_descendant_ids_reach_the_whole_subtree(self):
        self.assertEqual(
            self.council.descendant_ids(),
            {self.section_79.pk, self.services.pk},
        )

    def test_is_descendant_of(self):
        self.assertTrue(self.services.is_descendant_of(self.council))
        self.assertFalse(self.council.is_descendant_of(self.services))

    def test_a_committee_cannot_be_its_own_parent(self):
        self.council.parent = self.council
        with self.assertRaises(ValidationError):
            self.council.full_clean()

    def test_a_cycle_is_rejected(self):
        self.council.parent = self.services
        with self.assertRaises(ValidationError):
            self.council.full_clean()

    def test_deleting_a_parent_promotes_its_children(self):
        self.council.delete()
        self.section_79.refresh_from_db()
        self.assertIsNone(self.section_79.parent)


class CommitteeHierarchyApiTests(APITestCase):
    def setUp(self):
        self.admin = make_user('hier_admin', is_staff=True, is_superuser=True)
        self.council = Team.objects.create(name='COUNCIL', created_by=self.admin)
        self.section_79 = Team.objects.create(
            name='SECTION 79', parent=self.council, created_by=self.admin)

    def test_detail_serializes_parent_and_children(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/teams/{self.council.slug}/')

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['parent'])
        self.assertEqual(
            [child['slug'] for child in response.data['children']],
            [self.section_79.slug],
        )

    def test_child_reports_its_parent_name(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/teams/{self.section_79.slug}/')

        self.assertEqual(response.data['parent'], self.council.pk)
        self.assertEqual(response.data['parent_name'], 'COUNCIL')

    def test_api_rejects_a_cycle(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(
            f'/api/teams/{self.council.slug}/',
            {'parent': self.section_79.pk}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.council.refresh_from_db()
        self.assertIsNone(self.council.parent)
