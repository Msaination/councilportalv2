from datetime import date

from django.conf import settings
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from accounts.features import working_ward
from accounts.models import UserProfile
from accounts.permissions import CanUseServiceRequests, PasswordChangeRequired

from .client import (
    create_service_request, create_service_request_message,
    create_status_history, fetch_service_request_thread,
    fetch_service_requests_for_ward, upload_service_request_attachment,
)
from .serializers import (
    ServiceRequestCreateSerializer,
    ServiceRequestMessageSerializer,
)


GATEWAY_UNCONFIGURED = 'Service request gateway is not configured.'


def _profile_for(request):
    UserProfile.objects.get_or_create(user=request.user)
    return UserProfile.objects.get(user=request.user)


def _reporter_name(user):
    full = f'{user.first_name} {user.last_name}'.strip()
    if full:
        return f'{full} ({user.username})'
    return user.username


class ServiceRequestViewSet(viewsets.ViewSet):
    permission_classes = [
        permissions.IsAuthenticated, CanUseServiceRequests,
        PasswordChangeRequired,
    ]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def list(self, request):
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if not (settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY):
            return Response({'detail': GATEWAY_UNCONFIGURED}, status=503)
        if ward is None:
            return Response({'ward': None, 'count': 0, 'results': []})
        rows = fetch_service_requests_for_ward(ward)
        if rows is None:
            return Response(
                {'detail': 'Service request system is unreachable right now.'},
                status=502,
            )
        return Response({
            'ward': ward,
            'count': len(rows),
            'results': rows,
        })

    def create(self, request):
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if ward is None:
            return Response(
                {'detail': 'Set your ward before logging a service request.'},
                status=400,
            )

        serializer = ServiceRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        required_date = data.get('required_service_date')

        fields = {
            'subject': data['subject'],
            'directorate': data['directorate'],
            'department': data['department'],
            'description': data['description'],
            'service_address': data['service_address'],
            'required_service_date': (
                (
                    required_date.isoformat()
                    if isinstance(required_date, date)
                    else None
                )
            ),
            'ward_number': str(ward),
            'status': 'submitted',
            'priority': 'normal',
            'created_by_portal_user_id': request.user.id,
            'created_by_name': _reporter_name(request.user),
            'created_by_username': request.user.username,
            'ward_code': profile.ward_code or None,
            'caller_phone': profile.cell_number or None,
            'caller_email': request.user.email or None,
            'source': 'ecop',
        }
        for coordinate in ('latitude', 'longitude'):
            if data.get(coordinate) is not None:
                fields[coordinate] = data[coordinate]

        created, error = create_service_request(fields)
        if error:
            status_code = 503 if error == 'gateway_unconfigured' else 502
            detail = (
                GATEWAY_UNCONFIGURED
                if error == 'gateway_unconfigured'
                else 'Could not create the service request.'
            )
            return Response({'detail': detail}, status=status_code)

        request_id = created['id']
        try:
            create_status_history(
                request_id, 'submitted', _reporter_name(request.user),
                request.user.id, 'Service request submitted through ECoP.',
            )
        except Exception:
            pass

        files = request.FILES.getlist('attachments')
        attachment_errors = []
        for uploaded in files:
            attachment, upload_error = upload_service_request_attachment(
                request_id,
                uploaded.name,
                uploaded.content_type or 'application/octet-stream',
                uploaded.read(),
            )
            if upload_error:
                attachment_errors.append(uploaded.name)
        if attachment_errors:
            created['attachment_warnings'] = (
                'Some attachments could not be uploaded: ' +
                ', '.join(attachment_errors)
            )
        return Response(created, status=201)

    def retrieve(self, request, pk=None):
        profile = _profile_for(request)
        ward = working_ward(request.user)
        thread, error = fetch_service_request_thread(pk, ward)
        if error == 'not_found':
            return Response(
                {'detail': 'Service request not found in your ward.'},
                status=404,
            )
        if error:
            return Response(
                {'detail': 'Service request system is unreachable right now.'},
                status=502,
            )
        return Response(thread)

    @action(detail=True, methods=['post'])
    def messages(self, request, pk=None):
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if ward is None:
            return Response(
                {'detail': 'Set your ward before replying.'},
                status=400,
            )
        serializer = ServiceRequestMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message, error = create_service_request_message(
            pk,
            ward,
            _reporter_name(request.user),
            request.user.id,
            serializer.validated_data['message'],
        )
        if error == 'not_found':
            return Response(
                {'detail': 'Service request not found in your ward.'},
                status=404,
            )
        if error:
            return Response(
                {'detail': 'Could not send the message.'},
                status=502,
            )
        return Response(message, status=201)
