"""Capability evaluation for non-ward-scoped portal modules."""


def user_has_capability(user, capability):
    """Resolve a permission, retaining Django's superuser bypass."""
    if not user or not user.is_authenticated:
        return False
    return bool(user.is_superuser or user.has_perm(capability))
