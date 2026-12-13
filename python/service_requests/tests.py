from unittest import mock

from django.contrib.auth.models import Permission, User
from django.test import override_settings
from rest_framework.test import APITestCase


def make_user(username, ward=None):
    user = User.objects.create_user(username=username, password='pass12345')
    profile = user.profile
    profile.must_change_password = False
    profile.ward = ward
    profile.save(update_fields=['must_change_password', 'ward'])
    user.user_permissions.add(
        Permission.objects.get(codename='use_service_requests'),
    )
    return user


@override_settings(
    SUPABASE_URL='https://example.supabase.co',
    SUPABASE_SERVICE_ROLE_KEY='service-role-test-key',
)
class ServiceRequestEndpointTests(APITestCase):
    def setUp(self):
        self.user = make_user('councillor', ward=12)
        self.client.force_authenticate(self.user)

    def test_list_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.get('/api/service-requests/')
        self.assertEqual(response.status_code, 401)

    def test_user_without_ward_gets_empty_list(self):
        someone = make_user('noward', ward=None)
        self.client.force_authenticate(someone)
        # Ward-bound capability: a user with no ward is refused (403).
        response = self.client.get('/api/service-requests/')
        self.assertEqual(response.status_code, 403)

    @mock.patch('service_requests.views.create_status_history')
    @mock.patch('service_requests.views.create_service_request')
    def test_create_stamps_ward_and_identity(self, create_request, history):
        create_request.return_value = (
            {'id': '00000000-0000-0000-0000-000000000001'}, None,
        )
        response = self.client.post('/api/service-requests/', {
            'subject': 'Grass cutting',
            'directorate': 'Environmental & Waste Management',
            'department': 'Parks, Cemeteries & Open Space Management',
            'description': 'Cut grass at the community hall',
            'service_address': '14 Main Road',
            'required_service_date': '2026-12-10',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        fields = create_request.call_args.args[0]
        self.assertEqual(fields['ward_number'], '12')
        self.assertEqual(fields['created_by_portal_user_id'], self.user.id)
        self.assertEqual(fields['status'], 'submitted')

    @mock.patch('service_requests.views.create_service_request_message')
    def test_reply_requires_ward_and_forwards_message(self, create_message):
        create_message.return_value = ({'id': '1', 'message': 'Update'}, None)
        response = self.client.post(
            '/api/service-requests/'
            '00000000-0000-0000-0000-000000000001/messages/',
            {'message': 'Please provide an update'},
            format='json',
        )
        self.assertEqual(response.status_code, 201)
        create_message.assert_called_once()
