"""Owner actions that create the HQ organization. Idempotent and organization-scoped."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from .hq_catalog import DEPARTMENTS, ROLES
from .hq_models import (
    HqDepartment,
    HqDepartmentMembership,
    HqFoundationEvent,
    HqOfficeSettings,
    HqWorkforceMember,
    HqWorkforceRole,
)


def _event(organization, actor, event_type, payload):
    HqFoundationEvent.objects.create(
        organization=organization,
        actor=actor,
        event_type=event_type,
        payload=payload,
    )


@transaction.atomic
def initialize_hq(organization, actor):
    """Create the fifteen divisions and the inactive role catalog. A second call adds nothing."""
    settings, settings_created = HqOfficeSettings.objects.get_or_create(organization=organization)
    departments_created = 0
    roles_created = 0
    departments = {}
    for code, name, description, order in DEPARTMENTS:
        department, created = HqDepartment.objects.get_or_create(
            organization=organization,
            code=code,
            defaults={
                "name": name,
                "description": description,
                "department_type": "operations",
                "display_order": order,
                "is_active": True,
            },
        )
        departments[code] = department
        if created:
            departments_created += 1
            _event(
                organization,
                actor,
                "department_created",
                {"code": code, "name": name, "department_id": department.id},
            )
    for index, (department_code, role_code, title, autonomy, responsibility) in enumerate(ROLES, start=1):
        role, created = HqWorkforceRole.objects.get_or_create(
            organization=organization,
            code=role_code,
            defaults={
                "department": departments[department_code],
                "title": title,
                "autonomy": autonomy,
                "responsibility": responsibility,
                "is_active": False,
                "display_order": index,
            },
        )
        if created:
            roles_created += 1
    agents_created = _seat_roles(organization, actor, departments_ready=True)
    if settings_created or departments_created or roles_created or agents_created:
        _event(
            organization,
            actor,
            "foundation_initialized",
            {
                "departments_created": departments_created,
                "roles_created": roles_created,
                "settings_created": settings_created,
                "agents_created": agents_created,
            },
        )
    return {
        "settings": settings,
        "departments_created": departments_created,
        "roles_created": roles_created,
        "agents_created": agents_created,
        "department_count": HqDepartment.objects.filter(organization=organization).count(),
        "role_count": HqWorkforceRole.objects.filter(organization=organization).count(),
    }


def _seat_roles(organization, actor, departments_ready=False):
    """One AI employee per role. They are records only: idle, with no runtime."""
    created = 0
    roles = HqWorkforceRole.objects.filter(organization=organization).select_related("department")
    if not roles.exists():
        if departments_ready:
            return 0
        raise ValidationError("Create the fifteen divisions first.")
    for role in roles:
        member, was_created = HqWorkforceMember.objects.get_or_create(
            organization=organization,
            role=role,
            defaults={
                "kind": HqWorkforceMember.Kind.AI,
                "department": role.department,
                "display_name": role.title,
                "is_active": True,
            },
        )
        if not was_created:
            continue
        member.full_clean()
        created += 1
    if created:
        _event(
            organization,
            actor,
            "agents_seated",
            {"agents_created": created},
        )
    return created


@transaction.atomic
def seat_division_agents(organization, actor):
    return _seat_roles(organization, actor)


# The markets floor starts with these three carriers. Other companies stay in the
# company list and do not get a seated agent yet.
STARTER_CARRIERS = (
    ("progressive", "Progressive"),
    ("national general", "National General"),
    ("nyaip", "NYAIP"),
)


def starter_carrier_key(name):
    folded = " ".join((name or "").casefold().split())
    for key, _label in STARTER_CARRIERS:
        if key in folded:
            return key
    return ""


@transaction.atomic
def seat_company_rate_agents(organization, actor):
    """Seat Progressive, National General, and NYAIP. Each reads a rate already filed on the newest quote."""
    from .models import InsuranceCompany

    department = HqDepartment.objects.filter(organization=organization, code="N").first()
    if department is None:
        return 0
    created = 0
    chosen = {}
    companies = InsuranceCompany.objects.filter(organization=organization).order_by("name", "id")
    for company in companies:
        key = starter_carrier_key(company.name)
        if key and key not in chosen:
            chosen[key] = company
    kept_role_ids = []
    for index, (key, _label) in enumerate(STARTER_CARRIERS, start=1):
        company = chosen.get(key)
        if company is None:
            continue
        code = f"carrier_rate_{company.id}"
        title = f"{company.name} Insurance Agent"
        responsibility = (
            f"Read the {company.name} rate on the quote the person named, or the newest quote. "
            "Say which file items are missing. Do not log into the carrier."
        )
        role, _made = HqWorkforceRole.objects.get_or_create(
            organization=organization,
            code=code,
            defaults={
                "department": department,
                "title": title,
                "autonomy": HqWorkforceRole.Autonomy.SUPERVISED,
                "responsibility": responsibility,
                "is_active": True,
                "display_order": 200 + index,
            },
        )
        role.department = department
        role.title = title
        role.responsibility = responsibility
        role.is_active = True
        role.display_order = 200 + index
        role.save(update_fields=["department", "title", "responsibility", "is_active", "display_order"])
        member, was_created = HqWorkforceMember.objects.get_or_create(
            organization=organization,
            role=role,
            defaults={
                "kind": HqWorkforceMember.Kind.AI,
                "department": department,
                "display_name": title,
                "is_active": True,
            },
        )
        if was_created:
            created += 1
        elif (
            member.display_name != title
            or member.department_id != department.id
            or not member.is_active
        ):
            member.display_name = title
            member.department = department
            member.is_active = True
            member.save(update_fields=["display_name", "department", "is_active"])
        kept_role_ids.append(role.id)
    stale_roles = HqWorkforceRole.objects.filter(
        organization=organization,
        code__startswith="carrier_rate_",
    ).exclude(id__in=kept_role_ids)
    HqWorkforceMember.objects.filter(organization=organization, role__in=stale_roles).update(is_active=False)
    stale_roles.update(is_active=False)
    if created:
        _event(organization, actor, "carrier_agents_seated", {"agents_created": created})
    return created


@transaction.atomic
def assign_department_manager(department, membership, actor):
    if membership.organization_id != department.organization_id:
        raise ValidationError("The manager must belong to this organization.")
    if not membership.is_active:
        raise ValidationError("The manager's membership is inactive.")
    department.manager_membership = membership
    department.full_clean()
    department.save(update_fields=["manager_membership", "updated_at"])
    _event(
        department.organization,
        actor,
        "manager_assigned",
        {
            "department_id": department.id,
            "code": department.code,
            "membership_id": membership.id,
        },
    )
    return department


@transaction.atomic
def add_department_member(department, membership, job_title, actor, reporting_manager=None, employment_status="active"):
    title = (job_title or "").strip()
    if not title:
        raise ValidationError("A job title is required.")
    if not department.is_active:
        raise ValidationError("This department is inactive.")
    if membership.organization_id != department.organization_id:
        raise ValidationError("That person belongs to another organization.")
    if not membership.is_active:
        raise ValidationError("That person's membership is inactive.")
    if reporting_manager is not None and reporting_manager.organization_id != department.organization_id:
        raise ValidationError("The reporting manager belongs to another organization.")
    placement, created = HqDepartmentMembership.objects.get_or_create(
        department=department,
        organization_membership=membership,
        defaults={
            "organization": department.organization,
            "job_title": title,
            "reporting_manager": reporting_manager,
            "employment_status": employment_status,
            "is_active": True,
        },
    )
    if not created:
        raise ValidationError("That person is already in this department.")
    placement.full_clean()
    user = membership.user
    name = (user.get_full_name() or "").strip() or user.get_username()
    member = HqWorkforceMember(
        organization=department.organization,
        kind=HqWorkforceMember.Kind.HUMAN,
        department=department,
        department_membership=placement,
        display_name=name,
        is_active=True,
    )
    member.full_clean()
    member.save()
    _event(
        department.organization,
        actor,
        "member_added",
        {
            "department_id": department.id,
            "code": department.code,
            "membership_id": membership.id,
            "placement_id": placement.id,
            "job_title": title,
        },
    )
    return placement


@transaction.atomic
def set_department_active(department, is_active, actor):
    department.is_active = bool(is_active)
    department.save(update_fields=["is_active", "updated_at"])
    _event(
        department.organization,
        actor,
        "department_activated" if department.is_active else "department_deactivated",
        {"department_id": department.id, "code": department.code},
    )
    return department
