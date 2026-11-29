"""Capability-based permissions granted by the superadmin."""

from rest_framework import permissions

VIEW_TEAMS = 'accounts.view_teams'
SHARE_FILES = 'documents.share_files'
EDIT_EMPLOYEE_NUMBERS = 'accounts.edit_employee_numbers'


class HasCapability(permissions.BasePermission):
    """Allow superusers, or users holding the required capability."""
    capability = None
    message = 'You do not have permission to perform this action.'

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return bool(self.capability) and user.has_perm(self.capability)


class CanViewTeams(HasCapability):
    capability = VIEW_TEAMS


class CanShareFiles(HasCapability):
    capability = SHARE_FILES


class CanEditEmployeeNumbers(HasCapability):
    capability = EDIT_EMPLOYEE_NUMBERS


class IsSuperUser(permissions.BasePermission):
    message = 'Only the superadmin can manage access.'

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_superuser)


class CanManageContent(permissions.BasePermission):
    """Upload/remove content: platform admins (superusers) only."""
    message = 'Only admins can manage content.'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)


class CanViewDocumentHealth(permissions.BasePermission):
    """Who may open the Document Management health report.

    Staff and superusers see the whole portal. A committee owner (OWNER or
    ADMIN membership) may see their own committees; the report itself is
    scoped to those, so this only decides *whether* they may look.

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
        if user.is_staff or user.is_superuser:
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
