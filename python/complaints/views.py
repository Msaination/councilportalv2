"""Ward-scoped complaint gateway.

Reads and writes go through Supabase (PostgREST) using the service-role key,
which never leaves Django. Resolution order (PORTAL_PLAN.md §6.7):

    JWT → portal user → UserProfile.ward → Supabase complaints WHERE ward=...

All filtering happens server-side; the browser never sees the service key
nor another councillor's ward.
"""

import logging
from uuid import uuid4

from django.conf import settings
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.features import working_ward
from accounts.models import UserProfile, get_active_team
from accounts.permissions import (
    CanEscalateComplaints, CanViewComplaints, PasswordChangeRequired,
)

from .client import (
    create_complaint, create_complaint_reply, escalate_complaint,
    fetch_complaints_for_ward, fetch_replies_for_complaint,
    upload_complaint_image,
)
from .serializers import (
    ComplaintCreateSerializer, ComplaintEscalateSerializer,
    ComplaintReplySerializer, ReportReplySerializer,
)

GATEWAY_UNCONFIGURED = 'Complaints gateway is not configured.'

# The CMS marks individual (resident/app) complaints with 'app'. Anything
# logged by a ward councillor through ECoP is a Cluster complaint, which the
# schema spells 'councillor'.
CLUSTER_CHANNEL = 'councillor'
INDIVIDUAL_CHANNEL = 'app'

logger = logging.getLogger(__name__)


def _profile_for(request):
    """The caller's profile, always re-read so a stale ward is never used."""
    UserProfile.objects.get_or_create(user=request.user)
    return UserProfile.objects.get(user=request.user)


def _image_path(ward, filename):
    """Storage key for a complaint photo: ward-scoped and collision-safe.

    Uses the upload name's extension only — a user-supplied basename never
    reaches storage, so there is no traversal and no chance of overwriting
    another complaint's evidence.
    """
    suffix = (filename or '').rsplit('.', 1)[-1].lower()[:4]
    if suffix not in ('jpg', 'jpeg', 'png', 'webp'):
        suffix = 'jpg'
    return f'ward-{ward}/{uuid4().hex}.{suffix}'


def reporter_name(user):
    """Who the CMS should show as having logged this complaint.

    Includes the username in brackets so a complaint can be traced back to a
    portal account — the Supabase identity columns are uuids the portal does
    not own, so this text column is the only place the link can live.
    """
    full = f'{user.first_name} {user.last_name}'.strip()
    if full and user.username:
        return f'{full} ({user.username})'
    return full or user.username


class ComplaintViewSet(viewsets.ViewSet):
    permission_classes = [
        permissions.IsAuthenticated, CanViewComplaints,
        PasswordChangeRequired,
    ]

    def get_permissions(self):
        if getattr(self, 'action', None) == 'escalate':
            return [
                permissions.IsAuthenticated(), CanEscalateComplaints(),
                PasswordChangeRequired(),
            ]
        return super().get_permissions()

    def list(self, request):
        """Complaints belonging to the requesting user's ward."""
        profile = _profile_for(request)
        ward = working_ward(request.user)

        if not (settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY):
            return Response(
                {'detail': GATEWAY_UNCONFIGURED},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if ward is None:
            return Response(
                {
                    'detail': 'No ward is assigned to your profile yet. '
                              'Ask the superadmin to set your ward.',
                    'ward': None,
                    'count': 0,
                    'results': [],
                },
                status=status.HTTP_200_OK,
            )

        complaints, total = fetch_complaints_for_ward(ward)
        if complaints is None:
            return Response(
                {'detail': 'Complaint system is unreachable right now.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        active_team = get_active_team(request.user)
        return Response({
            'ward': ward,
            # `count` is what came back; `total` is every matching row in the
            # CMS. They differ once a ward exceeds the page limit, and the
            # analytics panel must not present a truncated set as the truth.
            'count': len(complaints),
            'total': total if total is not None else len(complaints),
            'results': complaints,
            'team': ({'id': active_team.id, 'name': active_team.name}
                     if active_team else None),
        })

    def create(self, request):
        """Log a new complaint against the caller's ward."""
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if ward is None:
            return Response(
                {'detail': 'Set your ward before logging a complaint.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ComplaintCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Column names and value spellings mirror the live Supabase schema.
        #
        # `received_via` is constrained by complaints_received_via_check to
        # exactly: app | website | phone | whatsapp | councillor. That last
        # value is the Individual / Cluster discriminator:
        #
        #   Individual — resident logs it themselves in the CMS app  → 'app'
        #   Cluster    — ward councillor logs it here (ECoP)           → 'councillor'
        #
        # Everything created through this endpoint is by definition a Cluster
        # complaint, so the channel is stamped server-side rather than offered
        # as a choice the councillor could get wrong.
        #
        # Attribution: `user_id` and `logged_by` are both uuid columns, and
        # `user_id` is a FK to Supabase's own `profiles.id`. A portal user has
        # no Supabase auth uuid, so writing Django's integer id there is
        # rejected with 22P02. `caller_name` is the text column the CMS
        # already uses for "who reported this", so the councillor goes there.
        fields = {
            'title': data['title'],
            'description': data['description'],
            'category': data['category'],
            'ward_number': str(ward),
            'location_address': data['location_address'],
            'caller_name': reporter_name(request.user),
            'priority': data['priority'],
            'status': 'submitted',
            'received_via': CLUSTER_CHANNEL,
        }
        for optional in ('issue_type', 'assigned_department'):
            if data.get(optional):
                fields[optional] = data[optional]

        # The councillor's own cell number is the best "reach me" detail the
        # portal holds; the CMS shows it as the complaint's contact number.
        if profile.cell_number:
            fields['caller_phone'] = profile.cell_number

        for coordinate in ('latitude', 'longitude'):
            if data.get(coordinate) is not None:
                fields[coordinate] = data[coordinate]

        # Evidence: the photo is stored *before* the complaint row, so a
        # failed upload leaves no row pointing at an image that does not
        # exist. Pillow has already validated the bytes as an image.
        photo = data.get('photo')
        if photo is not None:
            try:
                image_url = upload_complaint_image(
                    _image_path(ward, photo.name),
                    photo.content_type or 'image/jpeg',
                    photo.read(),
                )
            except ValueError as exc:
                return Response({'detail': str(exc)},
                                status=status.HTTP_400_BAD_REQUEST)
            except Exception as exc:  # storage outage must not 500
                logger.error('Complaint photo upload failed: %s', exc)
                return Response(
                    {'detail': 'Could not store the photo right now.'},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            if image_url is None:
                return Response(
                    {'detail': GATEWAY_UNCONFIGURED},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            fields['image_url'] = image_url

        complaint, error = create_complaint(fields)
        if error:
            return Response(
                {'detail': error['detail']},
                status=error['status'],
            )
        return Response(complaint, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def replies(self, request, pk=None):
        """Replies for a specific complaint."""
        replies = fetch_replies_for_complaint(pk)
        if replies is None:
            return Response(
                {'detail': 'Complaint system is unreachable right now.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        serializer = ReportReplySerializer(replies, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def reply(self, request, pk=None):
        """Send a reply from a logged-in councillor on a ward complaint."""
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if ward is None:
            return Response(
                {'detail': 'Set your ward before replying.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ComplaintReplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reply, error = create_complaint_reply(
            pk,
            ward,
            serializer.validated_data['body'],
            reporter_name(request.user),
        )
        if error:
            return Response(
                {'detail': error['detail']},
                status=error['status'],
            )
        return Response(reply or {'body': serializer.validated_data['body']},
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def escalate(self, request, pk=None):
        """Escalate a ward complaint that has been open beyond the window.

        The 72-hour rule is enforced here, not in the browser: the button is
        only a hint about what the server will allow.
        """
        profile = _profile_for(request)
        ward = working_ward(request.user)
        if ward is None:
            return Response(
                {'detail': 'Set your ward before escalating a complaint.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ComplaintEscalateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        complaint, error = escalate_complaint(
            pk, ward, serializer.validated_data['reason'],
        )
        if error:
            return Response({'detail': error['detail']}, status=error['status'])
        return Response(complaint)
