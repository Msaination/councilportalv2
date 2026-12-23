"""Portal feature registry and module switches.

A feature is a user-facing module. Three separate gates decide whether a
request may use it:

1. **Module switch** — is the feature enabled for this deployment/tenant?
   Set by ``FEATURE_*`` settings (environment variables in production).
2. **Entitlement** — may this user use the feature? Held as a Django
   permission, or (for committee analytics) an owner/admin membership.
3. **Scope** — which rows may they see? Enforced by the data layer:
   ``Team`` membership, ``Category.can_view`` and ``UserProfile.ward``.

Keeping the gates separate means a disabled module never deletes data, and a
user who loses a capability only loses the surface — not the records.
"""

from dataclasses import dataclass

from django.conf import settings

from .capabilities import user_has_capability


@dataclass(frozen=True)
class Feature:
    """A switchable module in the portal."""

    key: str
    label: str
    capability: str | None = None
    any_of: tuple[str, ...] = ()
    role_memberships: tuple[str, ...] = ()
    module_setting: str | None = None
    staff_ok: bool = False
    core: bool = False

    @property
    def capabilities(self) -> tuple[str, ...]:
        """Every capability that belongs to this feature."""
        return tuple(self.any_of) + (
            (self.capability,) if self.capability else ()
        )


FEATURES = {
    # Core surfaces: always on for authenticated users.
    'resources': Feature('resources', 'Resources', core=True),
    'committees': Feature('committees', 'Committees', core=True),
    'profiles': Feature('profiles', 'Profile', core=True),
    'content_management': Feature(
        'content_management', 'Content management',
        capability='documents.manage_content',
        module_setting='FEATURE_CONTENT_MANAGEMENT_ENABLED',
    ),
    # Optional modules.
    'sharing': Feature(
        'sharing', 'Shared Links',
        capability='documents.share_files',
        module_setting='FEATURE_SHARING_ENABLED',
    ),
    'comments': Feature(
        'comments', 'Comments',
        capability='documents.comment',
        module_setting='FEATURE_COMMENTS_ENABLED',
    ),
    'ratings': Feature(
        'ratings', 'Ratings',
        capability='documents.rate',
        module_setting='FEATURE_RATINGS_ENABLED',
    ),
    'calendar': Feature(
        'calendar', 'Calendar',
        any_of=('calendar_app.view_meetings', 'calendar_app.manage_meetings'),
        module_setting='FEATURE_CALENDAR_ENABLED',
        staff_ok=True,
    ),
    'archive': Feature(
        'archive', 'Meeting Archive',
        capability='calendar_app.archive_meetings',
        module_setting='FEATURE_ARCHIVE_ENABLED',
    ),
    'complaints': Feature(
        'complaints', 'CCMS',
        capability='complaints.view_complaints',
        module_setting='FEATURE_COMPLAINTS_ENABLED',
    ),
    'service_requests': Feature(
        'service_requests', 'Service Requests',
        capability='service_requests.use_service_requests',
        module_setting='FEATURE_SERVICE_REQUESTS_ENABLED',
    ),
    'analytics': Feature(
        'analytics', 'Analytics',
        capability='documents.view_platform_stats',
        module_setting='FEATURE_ANALYTICS_ENABLED',
        staff_ok=True,
    ),
    'document_health': Feature(
        'document_health', 'Document health',
        capability='documents.view_document_health',
        role_memberships=('owner', 'admin'),
        module_setting='FEATURE_DOCUMENT_HEALTH_ENABLED',
        staff_ok=True,
    ),
    'access_admin': Feature(
        'access_admin', 'Access',
        any_of=(
            'accounts.manage_access',
            'accounts.edit_employee_numbers',
        ),
        module_setting='FEATURE_ACCESS_ADMIN_ENABLED',
    ),
}

SWITCH_WARDS = 'accounts.switch_wards'


def training_write_blocked():
    """Payload refusing a write that would leave the portal in training.

    Training/staging runs the same code against its own database, but the
    municipal CCMS and service-request systems are shared infrastructure. The
    gate lives in the gateway clients so no view, command or future feature
    can slip a practice record into the live system.

    A training host may write when it points at its own staging CCMS project;
    production, an unset project, or any other project is refused. Settings
    refuses the same mismatch at startup (§4b), so this is the second rail.
    """
    if not getattr(settings, 'TRAINING_MODE', False):
        return None

    ccms_url = getattr(settings, 'SUPABASE_URL', '').rstrip('/')
    staging_url = getattr(settings, 'STAGING_SUPABASE_URL', '').rstrip('/')
    production_url = getattr(
        settings, 'PRODUCTION_SUPABASE_URL', '').rstrip('/')

    writes_stay_in_training = bool(
        ccms_url
        and ccms_url == staging_url
        and ccms_url != production_url
    )
    if writes_stay_in_training:
        return None

    return {
        'detail': 'This is a training environment. Practice writes are only '
                  'allowed against the staging CCMS copy, which is not '
                  'configured here.',
        'status': 403,
    }

WARD_REQUIRED_CAPABILITIES = frozenset({
    'complaints.view_complaints',
    'complaints.escalate_complaints',
    'service_requests.use_service_requests',
})


def _is_pr_councillor(user) -> bool:
    """True for proportional-representation councillors.

    A PR seat is held for the whole municipality rather than one ward, so the
    ward-scoped modules must not read "no ward on the profile" as "no access".
    """
    from .models import UserProfile

    profile = getattr(user, 'profile', None)
    return bool(
        profile
        and profile.group_category == UserProfile.GroupCategory.PR_COUNCILLOR
    )


def user_may_switch_wards(user) -> bool:
    """Whether the account may pick which ward it works in.

    Access Control owns this grant. A PR seat only makes an account
    *eligible* — it has no ward of its own to be pinned to — but it never
    hands out the switcher by itself, so an explicit deny stays denied.
    """
    return bool(
        user and user.is_authenticated and (
            user.is_superuser or user.has_perm(SWITCH_WARDS)
        )
    )


def working_ward(user):
    """The ward a user's complaint/service calls are scoped to.

    Switchers use their selected ward when one is set; everybody else is
    pinned to the ward on their profile. Returning None means "no ward",
    which the callers turn into a 400 rather than an unfiltered query.
    """
    profile = getattr(user, 'profile', None)
    if profile is None:
        return None
    if user_may_switch_wards(user) and profile.active_ward is not None:
        return profile.active_ward
    return profile.ward


def user_has_assigned_ward(user):
    """Whether an authenticated account has a ward assigned to its profile."""
    profile = getattr(user, 'profile', None)
    return profile is not None and profile.ward is not None


def user_can_use_capability(user, capability: str) -> bool:
    """Resolve a capability, including explicit admin overrides."""
    if not user or not user.is_authenticated:
        return False

    if capability in WARD_REQUIRED_CAPABILITIES:
        profile = getattr(user, 'profile', None)
        overrides = profile.capability_overrides if profile else {}
        if capability in overrides:
            return bool(overrides[capability])
        if not user_has_assigned_ward(user) and not _is_pr_councillor(user):
            return False

    return bool(user.is_superuser or user.has_perm(capability))


def feature_enabled(key: str) -> bool:
    """True when the module is switched on for this deployment."""
    feature = FEATURES.get(key)
    if feature is None:
        return False
    if feature.core:
        return True
    if feature.module_setting is None:
        return True
    return bool(getattr(settings, feature.module_setting, True))


def user_has_feature(user, key: str) -> bool:
    """True when *user* may use the feature and the module is enabled."""
    if not user or not user.is_authenticated:
        return False

    feature = FEATURES.get(key)
    if feature is None or not feature_enabled(key):
        return False
    if (feature.capability is not None and
            feature.capability in WARD_REQUIRED_CAPABILITIES):
        return user_can_use_capability(user, feature.capability)

    if feature.core:
        return True
    if user.is_superuser:
        return True
    if feature.staff_ok and user.is_staff:
        return True

    if feature.role_memberships:
        if user.team_memberships.filter(
                role__in=feature.role_memberships).exists():
            return True

    if feature.any_of:
        return any(user_has_capability(user, permission)
                   for permission in feature.any_of)
    if feature.capability:
        return user_has_capability(user, feature.capability)

    # No capability and no role rule: any authenticated user may use it.
    return True


def feature_map_for(user) -> dict[str, bool]:
    """Every feature key resolved for *user*, ready for the API payload."""
    return {key: user_has_feature(user, key) for key in FEATURES}


def capability_module_enabled(capability: str) -> bool:
    """False when a module switch disables the capability's feature."""
    for feature in FEATURES.values():
        if capability in feature.capabilities and feature.module_setting:
            return feature_enabled(feature.key)
    return True
