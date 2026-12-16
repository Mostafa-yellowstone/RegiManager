from django.core.cache import cache
from django.db.utils import OperationalError, ProgrammingError
from django.db.models import Q

from .models import OrganizationMembership


def nav_cache_key(user_id, active_org_id):
    return f"nav_ctx:v2:{user_id}:{active_org_id}"


def invalidate_nav_cache(user_id, org_ids=()):
    """Drop cached nav/permission context so role or access changes show on the next page."""
    keys = [nav_cache_key(user_id, None)] + [nav_cache_key(user_id, oid) for oid in org_ids]
    try:
        cache.delete_many(keys)
    except Exception:
        pass


def _membership_context(request):
    cache_key = nav_cache_key(request.user.pk, request.session.get("active_org_id"))
    try:
        cached = cache.get(cache_key)
    except Exception:
        cached = None
    if cached is not None:
        return cached

    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True,
        organization__is_active=True,
    ).select_related("organization")

    user_organizations = [m.organization for m in memberships]
    active_org_id = request.session.get("active_org_id")
    if active_org_id:
        active_memberships = memberships.filter(organization_id=active_org_id)
        active_organization = next((o for o in user_organizations if o.id == active_org_id), None)
    else:
        active_memberships = memberships
        active_organization = None

    enabled = any(m.organization.is_automation_enabled for m in active_memberships)
    is_owner = any(m.role == OrganizationMembership.Role.OWNER for m in active_memberships)
    from .role_permissions import Role, nav_role_label, normalize_role

    user_nav_role = nav_role_label(active_memberships)
    can_view_partners = is_owner or any(
        m.can_manage_referrals or m.role == OrganizationMembership.Role.MANAGER
        for m in active_memberships
    )
    can_view_finance_bi = is_owner or any(m.can_view_reports for m in active_memberships)
    can_view_spaces = request.user.is_superuser or any(
        m.can_view_spaces for m in active_memberships
    )
    can_manage_email_marketing = is_owner or any(
        m.can_manage_email_marketing for m in active_memberships
    )
    show_agent_portal_nav = (not is_owner) and any(
        normalize_role(m.role)
        in {
            Role.INSURANCE_AGENT,
            Role.MANAGER,
            Role.ACCOUNTANT,
        }
        or m.can_deal_with_insurance
        or (m.can_use_insurance and not m.organization.has_psb_portal)
        for m in active_memberships
    )
    photo_membership = next(
        (m for m in active_memberships if getattr(m, "profile_photo", None)),
        None,
    )
    if photo_membership is None:
        photo_membership = next(
            (m for m in memberships if getattr(m, "profile_photo", None)),
            None,
        )
    nav_profile_photo_url = (
        photo_membership.profile_photo.url
        if photo_membership and photo_membership.profile_photo
        else ""
    )

    from .products import (
        active_organization_for,
        can_use_insurance,
        can_use_psb_portal,
        insurance_brand_name,
    )

    product_org = active_organization or (user_organizations[0] if user_organizations else None)
    if product_org is None and request.user.is_superuser:
        product_org = active_organization_for(request)
    product_membership = next(
        (m for m in memberships if product_org and m.organization_id == product_org.id), None
    )
    nav_has_insurance = can_use_insurance(request.user, product_org, product_membership)
    nav_has_psb = request.user.is_superuser or can_use_psb_portal(
        request.user, product_org, product_membership
    )
    area_org = active_organization
    if area_org is None and user_organizations:
        area_org = min(user_organizations, key=lambda org: ((org.name or "").lower(), org.pk))
    # No office in the session keeps the links available for an owner, matching the previous nav.
    show_hq = bool(area_org.show_hq) if area_org is not None else True
    show_office = bool(area_org.show_office) if area_org is not None else True

    result = {
        "nav_has_insurance": nav_has_insurance,
        "nav_has_psb": nav_has_psb,
        "show_hq": show_hq,
        "show_office": show_office,
        "nav_insurance_name": insurance_brand_name(product_org),
        "automation_enabled": enabled,
        "user_nav_role": user_nav_role,
        "can_view_partners": can_view_partners,
        "can_view_finance_bi": can_view_finance_bi,
        "can_view_spaces": can_view_spaces,
        "can_manage_email_marketing": can_manage_email_marketing,
        "show_agent_portal_nav": show_agent_portal_nav,
        "nav_profile_photo_url": nav_profile_photo_url,
        "user_organizations": user_organizations,
        "active_organization": active_organization,
    }
    try:
        cache.set(cache_key, result, timeout=60)
    except Exception:
        pass
    return result


def automation_status(request):
    if not request.user.is_authenticated:
        return {
            "automation_enabled": False,
            "user_nav_role": "PSB Agent",
            "can_view_partners": False,
            "can_view_finance_bi": False,
            "can_manage_email_marketing": False,
            "show_agent_portal_nav": False,
            "nav_profile_photo_url": "",
            "notif_unread_count": 0,
            "top_notifications": [],
            "user_organizations": [],
            "active_organization": None,
            "portal_nav": [],
            "site_news_unread_count": 0,
            "site_news_latest_unread": None,
        }

    membership_ctx = _membership_context(request)

    try:
        from .models import Notification

        notif_qs = (
            Notification.objects.filter(user=request.user, is_read=False)
            .filter(Q(client__isnull=True) | Q(client__deleted_at__isnull=True))
            .select_related("client", "note", "insurance_company")
        )
        notif_unread_count = notif_qs.count()
        top_notifications = list(notif_qs.order_by("-created_at")[:6])
    except (OperationalError, ProgrammingError):
        notif_unread_count = 0
        top_notifications = []

    try:
        from .site_news import (
            news_scope_for_organizations,
            organizations_for_request,
            unread_news_count,
            unread_news_for_user,
        )

        news_orgs = organizations_for_request(request)
        site_news_unread_count = unread_news_count(request.user, news_orgs)
        site_news_latest_unread = unread_news_for_user(request.user, news_orgs).first()
        site_news = site_news_latest_unread or news_scope_for_organizations(news_orgs).filter(
            is_active=True
        ).first()
    except (OperationalError, ProgrammingError):
        site_news_unread_count = 0
        site_news_latest_unread = None
        site_news = None

    from .portal_nav import build_portal_nav

    return {
        **membership_ctx,
        "portal_nav": build_portal_nav(request, membership_ctx),
        "notif_unread_count": notif_unread_count,
        "top_notifications": top_notifications,
        "site_news": site_news,
        "site_news_unread_count": site_news_unread_count,
        "site_news_latest_unread": site_news_latest_unread,
    }


def portal_timezone(request):
    if not request.user.is_authenticated:
        return {}

    from django.utils import timezone as dj_timezone

    from .timezone_utils import timezone_label

    tzinfo = dj_timezone.get_current_timezone()
    tz_name = str(tzinfo) if tzinfo else dj_timezone.get_default_timezone_name()
    return {
        "portal_timezone_name": tz_name,
        "portal_timezone_label": timezone_label(tz_name),
    }


def offline_queue(request):
    from .offline_sync import offline_queue_enabled

    return {"offline_queue_enabled": offline_queue_enabled()}


def halloween_theme(request):
    """Seasonal theme for signed-in portal users of an office that turned it on; never the public site."""
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {"halloween_enabled": False}
    try:
        from .models import Organization

        org_id = request.session.get("active_org_id")
        if org_id:
            enabled = Organization.objects.filter(id=org_id, is_halloween_theme_enabled=True).exists()
        else:
            from .models import OrganizationMembership

            enabled = OrganizationMembership.objects.filter(
                user=user, is_active=True, organization__is_halloween_theme_enabled=True
            ).exists()
        return {"halloween_enabled": enabled}
    except Exception:
        return {"halloween_enabled": False}


def thanksgiving_theme(request):
    """Seasonal theme for signed-in portal users of an office that turned it on; never the public site."""
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {"thanksgiving_enabled": False}
    try:
        from .models import Organization

        org_id = request.session.get("active_org_id")
        if org_id:
            enabled = Organization.objects.filter(id=org_id, is_thanksgiving_theme_enabled=True).exists()
        else:
            from .models import OrganizationMembership

            enabled = OrganizationMembership.objects.filter(
                user=user, is_active=True, organization__is_thanksgiving_theme_enabled=True
            ).exists()
        return {"thanksgiving_enabled": enabled}
    except Exception:
        return {"thanksgiving_enabled": False}


def agency_license_alerts(request):
    if not getattr(request.user, "is_authenticated", False):
        return {"agency_license_alerts": []}
    try:
        from .agency_licenses import attention_rows_for_user

        rows = attention_rows_for_user(request.user)
    except Exception:
        rows = []
    return {"agency_license_alerts": rows}


def dev_server(request):
    from RegiManager.settings import running_dev_server

    return {"running_dev_server": running_dev_server()}


def seo(request):
    from django.conf import settings

    site_url = settings.SEO_SITE_URL
    return {
        "seo_site_url": site_url,
        "seo_canonical_url": f"{site_url}{request.path}",
        "seo_default_title": "RegiManager | DMV Registration, Insurance CRM & ERP Software",
        "seo_default_description": (
            "RegiManager is DMV registration, insurance agency, policy CRM and ERP software for PSBs, "
            "tag offices and insurance agencies. VIN decoding, policies, commissions, finance and more."
        ),
        "google_site_verification": settings.GOOGLE_SITE_VERIFICATION,
        "bing_site_verification": settings.BING_SITE_VERIFICATION,
    }
