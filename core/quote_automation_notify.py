"""In-app notices for automatic quote jobs. The text never includes a customer, a code, or a portal payload."""
from __future__ import annotations

from django.urls import reverse
from django.utils import timezone

TITLES = {
    "otp": "Quote needs a login code",
    "answer": "Quote needs an answer",
    "spend_approval": "Quote needs spend approval",
    "portal_review": "Quote stopped for portal review",
    "stale_review": "Quote run needs review",
    "final_quote": "Quote run finished with a final rate",
    "indicative": "Quote run finished with an indicative rate",
    "completed_without_quote": "Quote run finished without a quote",
    "failed": "Quote run failed",
    "blocked": "Quote run was blocked",
}
HUMAN_FOR_STATUS = {
    "waiting_otp": "otp",
    "needs_input": "answer",
    "needs_approval": "spend_approval",
    "blocked": "portal_review",
}


def result_kind(job) -> str:
    """What a finished job actually produced. done is not itself a final quote."""
    if job.status == "failed":
        return "failed"
    if job.status == "blocked":
        return "blocked"
    if job.status != "done":
        return ""
    rows = job.run.results if job.run_id and job.run is not None else []
    finals = [
        row for row in rows or []
        if isinstance(row, dict) and row.get("status") == "quoted" and not row.get("indicative")
    ]
    if finals:
        return "final_quote"
    if any(isinstance(row, dict) and row.get("indicative") for row in rows or []):
        return "indicative"
    return "completed_without_quote"


def attention_action(job) -> str:
    if job.automatic and job.status in ("claimed", "running") and job.lease_expires_at and job.lease_expires_at < timezone.now():
        return "stale_review"
    mapped = HUMAN_FOR_STATUS.get(job.status)
    if mapped:
        return mapped
    return result_kind(job)


def notify_job_attention(job, action: str = "") -> int:
    """Create at most one notification per person, job, and action. Returns how many were created."""
    from .models import Notification, OrganizationMembership

    action = action or attention_action(job)
    if action not in TITLES:
        return 0
    if action == "stale_review":
        if not job.automatic or job.status not in ("claimed", "running"):
            return 0
        if not job.lease_expires_at or job.lease_expires_at >= timezone.now():
            return 0
    elif action in HUMAN_FOR_STATUS.values() and HUMAN_FOR_STATUS.get(job.status) != action:
        return 0
    elif action in {"final_quote", "indicative", "completed_without_quote", "failed", "blocked"} and result_kind(job) != action:
        return 0
    lead = job.lead
    users = _recipients(lead)
    if not users:
        return 0
    try:
        action_url = reverse("quote-engine-lead", args=[lead.id])
    except Exception:
        action_url = ""
    created = 0
    for user in users:
        if Notification.objects.filter(
            user=user,
            organization_id=lead.organization_id,
            event_type="quote_job_action",
            data__job_id=job.id,
            data__action=action,
        ).exists():
            continue
        Notification.objects.create(
            user=user,
            organization_id=lead.organization_id,
            event_type="quote_job_action",
            level=Notification.Level.WARNING,
            title=TITLES[action],
            message="Open the quote job in RegiManager.",
            action_url=action_url,
            data={"job_id": job.id, "action": action, "quote_lead_id": lead.id},
        )
        created += 1
    return created


def _recipients(lead):
    from .models import OrganizationMembership

    membership = getattr(lead, "assigned_to", None)
    if membership is not None and membership.is_active and membership.user_id:
        return [membership.user]
    rows = OrganizationMembership.objects.filter(
        organization_id=lead.organization_id,
        is_active=True,
        role__in=(OrganizationMembership.Role.OWNER, OrganizationMembership.Role.MANAGER),
    ).select_related("user")
    return [row.user for row in rows if row.user_id]
