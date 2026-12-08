"""Who may administer the HQ organization. Owner only. Role alone is not a license."""

from __future__ import annotations

from .models import OrganizationMembership
from .products import active_organization_for


def owner_membership(user, organization):
    if organization is None or not getattr(user, "is_authenticated", False):
        return None
    return OrganizationMembership.objects.filter(
        user=user,
        organization=organization,
        role=OrganizationMembership.Role.OWNER,
        is_active=True,
        organization__is_active=True,
    ).first()


def can_administer_hq(user, organization) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False) and organization is not None:
        return True
    return owner_membership(user, organization) is not None


def hq_organization_for(request):
    """The office in the session, when the signed-in user is its owner."""
    organization = active_organization_for(request)
    if not can_administer_hq(request.user, organization):
        return None
    return organization
