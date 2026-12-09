"""Capability evaluation with scoped overrides for superuser portal modules."""

from .models import UserProfile

SUPERUSER_CAPABILITY_PROFILE_FIELDS = {
    'complaints.view_complaints': 'can_view_complaints',
    'complaints.escalate_complaints': 'can_escalate_complaints',
    'service_requests.use_service_requests': 'can_use_service_requests',
}


def user_has_capability(user, capability):
    """Resolve a portal capability, including explicit superuser overrides."""
    if user.is_superuser:
        profile_field = SUPERUSER_CAPABILITY_PROFILE_FIELDS.get(capability)
        if profile_field is None:
            return True
        try:
            return getattr(user.profile, profile_field)
        except UserProfile.DoesNotExist:
            return True
    return user.has_perm(capability)
