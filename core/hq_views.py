"""Owner pages for the HQ organization and the office floor."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from .hq_models import (
    HqAgentTurn,
    HqDepartment,
    HqDepartmentMembership,
    HqWorkforceMember,
    HqWorkforceRole,
)
from .hq_desk import company_rate_line, newest_quote, refresh_newest_quote
from .hq_runtime import ask_agent
from .hq_permissions import area_is_visible, can_manage_area_visibility, hq_organization_for
from .hq_services import (
    add_department_member,
    assign_department_manager,
    initialize_hq,
    seat_company_rate_agents,
    seat_division_agents,
    set_department_active,
)
from .http import deny_access
from .models import OrganizationMembership


def _organization_or_deny(request, area="hq"):
    organization = hq_organization_for(request)
    if organization is None:
        deny_access("Only the owner can administer HQ.")
    if not area_is_visible(organization, area) and not can_manage_area_visibility(request.user):
        deny_access("This area is hidden for this organization.")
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
            "ai_count": HqWorkforceMember.objects.filter(
                organization=organization, kind=HqWorkforceMember.Kind.AI
            ).count(),
            "hq_ready": bool(departments),
        },
    )


@login_required
@require_POST
def hq_initialize(request):
    organization = _organization_or_deny(request)
    result = initialize_hq(organization, request.user)
    if result["departments_created"] or result["roles_created"] or result["agents_created"]:
        messages.success(
            request,
            f"Created {result['departments_created']} divisions, {result['roles_created']} roles, "
            f"and {result['agents_created']} idle AI employees.",
        )
    else:
        messages.info(request, "The fifteen divisions and their AI employees are already in place.")
    return redirect("hq-home")


@login_required
@require_POST
def hq_seat_agents(request):
    organization = _organization_or_deny(request, area="office")
    try:
        created = seat_division_agents(organization, request.user)
    except ValidationError as exc:
        messages.error(request, _error_text(exc))
    else:
        if created:
            messages.success(request, f"Seated {created} AI employees. They are idle until a later runtime is turned on.")
        else:
            messages.info(request, "Every role already has an AI employee.")
    return redirect("hq-office")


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


# Where each division sits inside the cutaway office.
# x is left-to-right, z is back-to-front. Windows are on the left.
OFFICE_PODS = {
    "A": (-14.5, -11.4),
    "F": (-5.2, -11.4),
    "I": (4.1, -11.4),
    "K": (13.4, -11.4),
    "B": (-16.2, -4.4),
    "C": (-16.2, 1.4),
    "D": (-16.2, 7.2),
    "E": (-8.2, -4.4),
    "G": (-8.2, 1.4),
    "H": (-8.2, 7.2),
    "J": (-0.6, -3.6),
    "L": (18.2, -5.0),
    "M": (18.2, 1.4),
    "O": (18.2, 7.8),
    "N": (6.4, 9.8),
}


@login_required
@require_http_methods(["GET"])
def hq_office(request):
    organization = _organization_or_deny(request, area="office")
    initialize_hq(organization, request.user)
    seat_company_rate_agents(organization, request.user)
    quote = refresh_newest_quote(organization) or newest_quote(organization)
    agents = list(
        HqWorkforceMember.objects.filter(
            organization=organization,
            kind=HqWorkforceMember.Kind.AI,
            is_active=True,
        )
        .select_related("department", "role")
        .order_by("department__display_order", "role__display_order", "id")
    )
    by_department = {}
    for agent in agents:
        by_department.setdefault(agent.department_id, []).append(agent)
    departments = []
    pods = []
    for department in HqDepartment.objects.filter(organization=organization).order_by("display_order", "code"):
        seated = by_department.get(department.id, [])
        for agent in seated:
            agent.rate_label = ""
            role_code = agent.role.code if agent.role_id else ""
            if role_code.startswith("carrier_rate_"):
                agent.rate_label = company_rate_line(organization, int(role_code.rsplit("_", 1)[-1]))
        department.agents = seated
        departments.append(department)
        x, z = OFFICE_PODS.get(department.code, (0, 0))
        pods.append(
            {
                "code": department.code,
                "name": department.name,
                "x": x,
                "z": z,
                "agents": [
                    {
                        "id": agent.id,
                        "name": agent.display_name,
                        "role": agent.role.title if agent.role_id else "",
                        "code": agent.role.code if agent.role_id else "",
                        "responsibility": agent.role.responsibility if agent.role_id else "",
                        "rate": getattr(agent, "rate_label", ""),
                        "carrier": bool(agent.role_id and agent.role.code.startswith("carrier_rate_")),
                        "ask_url": reverse("hq-ask-agent", args=[agent.id]),
                    }
                    for agent in seated
                ],
            }
        )
    turns = list(
        HqAgentTurn.objects.filter(organization=organization)
        .select_related("member")
        .order_by("-created_at")[:8]
    )
    return render(
        request,
        "core/hq/office.html",
        {
            "organization": organization,
            "departments": departments,
            "agents": agents,
            "turns": turns,
            "office_pods": pods,
            "newest_quote": quote["lead"] if quote else None,
            "newest_quote_job": quote["job"] if quote else None,
        },
    )


@login_required
@require_POST
def hq_ask_agent(request, member_id):
    organization = _organization_or_deny(request, area="office")
    member = get_object_or_404(
        HqWorkforceMember.objects.select_related("department", "role"),
        id=member_id,
        organization=organization,
        kind=HqWorkforceMember.Kind.AI,
    )
    message = (request.POST.get("message") or "").strip()
    if not message:
        return JsonResponse({"error": "Tell this employee what you need."}, status=400)
    turn = ask_agent(member, request.user, message)
    return JsonResponse(
        {
            "turn_id": turn.id,
            "status": turn.status,
            "name": member.display_name,
            "response": turn.response_text,
        }
    )


@login_required
@require_http_methods(["GET"])
def hq_office_relay(request):
    organization = _organization_or_deny(request, area="office")
    from .hq_quote_relay import relay_snapshot

    payload = relay_snapshot(organization)
    return JsonResponse(payload or {"active": False})


@login_required
@require_POST
def hq_office_relay_heard(request):
    organization = _organization_or_deny(request, area="office")
    from .hq_quote_relay import mark_brief_spoken

    raw = (request.POST.get("relay_id") or "").strip()
    if not raw.isdigit():
        return JsonResponse({"ok": False}, status=400)
    return JsonResponse({"ok": mark_brief_spoken(organization, int(raw))})
