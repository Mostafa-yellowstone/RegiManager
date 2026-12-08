"""Owner page for the HQ organization. No work queue and no AI execution."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .hq_models import HqDepartment, HqDepartmentMembership, HqWorkforceRole
from .hq_permissions import hq_organization_for
from .hq_services import add_department_member, assign_department_manager, initialize_hq, set_department_active
from .http import deny_access
from .models import OrganizationMembership


def _organization_or_deny(request):
    organization = hq_organization_for(request)
    if organization is None:
        deny_access("Only the owner can administer HQ.")
    return organization


def _error_text(exc: ValidationError) -> str:
    if hasattr(exc, "messages"):
        return " ".join(exc.messages)
    return str(exc)


@login_required
@require_http_methods(["GET"])
def hq_home(request):
    organization = _organization_or_deny(request)
    departments = list(
        HqDepartment.objects.filter(organization=organization)
        .select_related("manager_membership__user")
        .annotate(member_count=Count("memberships"))
        .order_by("display_order", "code")
    )
    people = list(
        OrganizationMembership.objects.filter(organization=organization, is_active=True)
        .select_related("user")
        .order_by("user__username")
    )
    placements = list(
        HqDepartmentMembership.objects.filter(organization=organization, is_active=True)
        .select_related("organization_membership__user", "department", "reporting_manager__organization_membership__user")
        .order_by("department__display_order", "job_title")
    )
    return render(
        request,
        "core/hq/home.html",
        {
            "organization": organization,
            "departments": departments,
            "people": people,
            "placements": placements,
            "role_count": HqWorkforceRole.objects.filter(organization=organization).count(),
            "active_role_count": HqWorkforceRole.objects.filter(organization=organization, is_active=True).count(),
            "hq_ready": bool(departments),
        },
    )


@login_required
@require_POST
def hq_initialize(request):
    organization = _organization_or_deny(request)
    result = initialize_hq(organization, request.user)
    if result["departments_created"] or result["roles_created"]:
        messages.success(
            request,
            f"Created {result['departments_created']} divisions and {result['roles_created']} inactive roles.",
        )
    else:
        messages.info(request, "The fifteen divisions are already in place.")
    return redirect("hq-home")


@login_required
@require_POST
def hq_assign_manager(request, department_id):
    organization = _organization_or_deny(request)
    department = get_object_or_404(HqDepartment, id=department_id, organization=organization)
    membership = get_object_or_404(
        OrganizationMembership,
        id=request.POST.get("membership_id") or 0,
        organization=organization,
        is_active=True,
    )
    try:
        assign_department_manager(department, membership, request.user)
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    else:
        messages.success(request, f"{department.name} now reports to {membership.user.get_username()}.")
    return redirect("hq-home")


@login_required
@require_POST
def hq_add_member(request):
    organization = _organization_or_deny(request)
    department = get_object_or_404(
        HqDepartment,
        id=request.POST.get("department_id") or 0,
        organization=organization,
    )
    membership = get_object_or_404(
        OrganizationMembership,
        id=request.POST.get("membership_id") or 0,
        organization=organization,
    )
    reporting = None
    reporting_id = request.POST.get("reporting_manager_id") or ""
    if reporting_id.isdigit():
        reporting = HqDepartmentMembership.objects.filter(id=int(reporting_id), organization=organization).first()
        if reporting is None:
            messages.error(request, "That reporting manager is not in this organization.")
            return redirect("hq-home")
    try:
        add_department_member(
            department,
            membership,
            request.POST.get("job_title", ""),
            request.user,
            reporting_manager=reporting,
            employment_status=request.POST.get("employment_status") or "active",
        )
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    else:
        messages.success(request, f"Added {membership.user.get_username()} to {department.name}.")
    return redirect("hq-home")


@login_required
@require_POST
def hq_set_active(request, department_id):
    organization = _organization_or_deny(request)
    department = get_object_or_404(HqDepartment, id=department_id, organization=organization)
    set_department_active(department, request.POST.get("is_active") == "1", request.user)
    state = "active" if department.is_active else "inactive"
    messages.success(request, f"{department.name} is {state}.")
    return redirect("hq-home")
