"""Capability-based permissions granted by the superadmin.

Each capability is one entitlement in the feature registry. A module switch
(``FEATURE_*``) can disable the feature deployment-wide without revoking the
permission or deleting any data.
"""

from rest_framework import permissions

from .capabilities import user_has_capability
from .features import (
    WARD_REQUIRED_CAPABILITIES, capability_module_enabled,
    capability_scope_allows, feature_enabled, user_has_assigned_ward,
)

# ─── Capability names ───────────────────────────────────────

VIEW_TEAMS = 'accounts.view_teams'
MANAGE_TEAMS = 'accounts.manage_teams'
EDIT_EMPLOYEE_NUMBERS = 'accounts.edit_employee_numbers'
MANAGE_ACCESS = 'accounts.manage_access'

SHARE_FILES = 'documents.share_files'
COMMENT_ON_FILES = 'documents.comment'
RATE_FILES = 'documents.rate'
MANAGE_CONTENT = 'documents.manage_content'
VIEW_PLATFORM_STATS = 'documents.view_platform_stats'
VIEW_DOCUMENT_HEALTH = 'documents.view_document_health'

VIEW_MEETINGS = 'calendar_app.view_meetings'
MANAGE_MEETINGS = 'calendar_app.manage_meetings'
ARCHIVE_MEETINGS = 'calendar_app.archive_meetings'

VIEW_COMPLAINTS = 'complaints.view_complaints'
ESCALATE_COMPLAINTS = 'complaints.escalate_complaints'

USE_SERVICE_REQUESTS = 'service_requests.use_service_requests'

# Ordinary-member access: features a councillor gets on account creation.
# Ward-bound capabilities are granted only after a ward is assigned.
DEFAULT_MEMBER_CAPABILITIES = (
    COMMENT_ON_FILES,
    RATE_FILES,
    VIEW_MEETINGS,
    VIEW_COMPLAINTS,
    ESCALATE_COMPLAINTS,
    USE_SERVICE_REQUESTS,
)


def grant_default_capabilities(user):
    """Give a new portal user the ordinary councillor feature set."""
    from django.contrib.auth.models import Permission

    permissions = []
    for capability in DEFAULT_MEMBER_CAPABILITIES:
        if (capability in WARD_REQUIRED_CAPABILITIES and
                not user_has_assigned_ward(user)):
            continue
        app_label, codename = capability.split('.')
        permissions.append(Permission.objects.get(
            content_type__app_label=app_label, codename=codename,
        ))
    user.user_permissions.add(*permissions)


# ─── Base classes ──────────────────────────────────────────

class HasCapability(permissions.BasePermission):
    """Allow superusers, or users holding the required capability.

    A capability belonging to a switched-off module is refused even when the
    permission row still exists.
    """
    capability = None
    message = 'You do not have permission to perform this action.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not capability_scope_allows(user, self.capability):
            return False
        # A module switch is an environment-level kill switch: it blocks
        # superusers too, so an operator can take a feature fully offline.
        if not self.capability or not capability_module_enabled(self.capability):
            return False
        return user_has_capability(user, self.capability)


class CanViewTeams(HasCapability):
    capability = VIEW_TEAMS


class CanManageTeams(HasCapability):
    capability = MANAGE_TEAMS


class CanShareFiles(HasCapability):
    capability = SHARE_FILES


class CanEditEmployeeNumbers(HasCapability):
    capability = EDIT_EMPLOYEE_NUMBERS


class CanViewUserAccess(permissions.BasePermission):
    """List users: either access managers or employee-number editors."""
    message = 'You do not have access to the access-control page.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not feature_enabled('access_admin'):
            return False
        return bool(
            user.is_superuser or
            user.has_perm(MANAGE_ACCESS) or
            user.has_perm(EDIT_EMPLOYEE_NUMBERS)
        )


class CanManageAccess(HasCapability):
    capability = MANAGE_ACCESS


class CanCommentOnFiles(HasCapability):
    capability = COMMENT_ON_FILES


class CanRateFiles(HasCapability):
    capability = RATE_FILES


class CanManageMeetings(HasCapability):
    capability = MANAGE_MEETINGS

    def has_permission(self, request, view):
        # Staff retain the platform-wide meeting CRUD they had before the
        # capability existed; the permission lets a non-staff clerk help.
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not capability_module_enabled(MANAGE_MEETINGS):
            return False
        return bool(user.is_staff or super().has_permission(request, view))


class CanViewMeetings(HasCapability):
    capability = VIEW_MEETINGS

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not capability_module_enabled(VIEW_MEETINGS):
            return False
        return bool(user.is_staff or super().has_permission(request, view))


class CanViewComplaints(HasCapability):
    capability = VIEW_COMPLAINTS


class CanEscalateComplaints(HasCapability):
    capability = ESCALATE_COMPLAINTS


class CanUseServiceRequests(HasCapability):
    capability = USE_SERVICE_REQUESTS


class IsSuperUser(permissions.BasePermission):
    message = 'Only the superadmin can manage access.'

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_superuser)


class CanManageContent(permissions.BasePermission):
    """Upload/remove content: holders of documents.manage_content."""
    message = 'You do not have permission to manage content.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not capability_module_enabled(MANAGE_CONTENT):
            return False
        return bool(user.is_superuser or user.has_perm(MANAGE_CONTENT))


class CanViewPlatformStats(permissions.BasePermission):
    """Download/upload analytics — staff, or an explicitly granted analyst.

    ``is_staff`` stays a platform-admin flag; the capability lets a
    non-staff analyst read statistics without entering Django admin.
    """
    message = 'You do not have access to portal analytics.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not feature_enabled('analytics'):
            return False
        return bool(
            user.is_staff or user.is_superuser or
            user.has_perm(VIEW_PLATFORM_STATS)
        )


class CanViewDocumentHealth(permissions.BasePermission):
    """Who may open the Document Management health report.

    Staff and superusers see the whole portal. A committee owner (OWNER or
    ADMIN membership) may see their own committees. The explicit
    `documents.view_document_health` capability grants the same report to a
    trusted non-member without making them staff.

    Membership is queried directly rather than through
    `user.team_memberships.exists()` because an ordinary MEMBER must be
    refused, and capability checks elsewhere deliberately treat any
    membership as "can view teams".
    """
    message = 'You do not have access to the document health report.'

    def has_permission(self, request, view):
        from .models import Membership

        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not feature_enabled('document_health'):
            return False
        if user.is_staff or user.is_superuser:
            return True
        if user.has_perm(VIEW_DOCUMENT_HEALTH):
            return True
        return Membership.objects.filter(
            user=user,
            role__in=(Membership.Role.OWNER, Membership.Role.ADMIN),
        ).exists()


class PasswordChangeRequired(permissions.BasePermission):
    """Block normal API access until a forced password change is done."""
    message = 'You must change your password before continuing.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return True
        profile = getattr(user, 'profile', None)
        return not (profile and profile.must_change_password)
