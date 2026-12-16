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


def area_is_visible(organization, area: str) -> bool:
    """HQ and Office stay available unless this organization turned that area off."""
    if organization is None:
        return False
    if area == "office":
        return bool(organization.show_office)
    return bool(organization.show_hq)


def can_manage_area_visibility(user) -> bool:
    """Django admins who can edit the organization still open the visibility switches."""
    if not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    return bool(getattr(user, "is_staff", False) and user.has_perm("core.change_organization"))


def hq_organization_for(request):
    """The office in the session, when the signed-in user is its owner."""
    organization = active_organization_for(request)
    if not can_administer_hq(request.user, organization):
        return None
    return organization
