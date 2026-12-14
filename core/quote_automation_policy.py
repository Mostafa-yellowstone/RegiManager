"""Organization policy for starting a Progressive personal-auto quote without a person clicking Run.

The policy never approves an MVR fee, never reads a login code, and never retries a blocked portal job.
"""
from __future__ import annotations

import threading

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .quote_automation_models import (
    QuoteAutomationAudit,
    QuoteAutomationCarrier,
    QuoteAutomationOutbox,
    QuoteAutomationPolicy,
)
from .quote_engine_models import QuoteEngineJob

AUTOMATIC_INTEGRATIONS = (
    {"carrier": "progressive", "insurance_type": "auto_personal", "line_of_business": "auto", "label": "Progressive personal auto"},
)
OPEN_STAGES = {"new", "assigned", "quoting"}
CLOSED_STAGES = {"quoted", "won", "lost", "cancelled"}


def policy_for(organization) -> QuoteAutomationPolicy:
    policy, _created = QuoteAutomationPolicy.objects.get_or_create(organization=organization)
    QuoteAutomationCarrier.objects.get_or_create(
        policy=policy, carrier_key="progressive", line_of_business="auto",
    )
    return policy


def carrier_row(policy: QuoteAutomationPolicy, carrier: str, line: str) -> QuoteAutomationCarrier | None:
    return policy.carriers.filter(carrier_key=carrier, line_of_business=line).first()


def authorization(organization, carrier: str, insurance_type: str) -> tuple[bool, str]:
    """Return (allowed, code). Allowed only for an enabled Progressive personal-auto policy."""
    known = next((row for row in AUTOMATIC_INTEGRATIONS if row["carrier"] == carrier and row["insurance_type"] == insurance_type), None)
    if known is None:
        return False, "carrier_not_automatic"
    policy = QuoteAutomationPolicy.objects.filter(organization=organization).first()
    if policy is None or not policy.enabled:
        return False, "automation_disabled"
    row = carrier_row(policy, known["carrier"], known["line_of_business"])
    if row is None or not row.enabled:
        return False, "carrier_automation_disabled"
    return True, ""


def lead_attempt_block(lead, carrier: str) -> str:
    if (lead.stage or "") in CLOSED_STAGES:
        return "quote_completed"
    if (lead.stage or "") not in OPEN_STAGES:
        return "stage_not_quotable"
    if QuoteEngineJob.objects.filter(lead=lead, carrier_key=carrier, status=QuoteEngineJob.Status.DONE).exists():
        return "quote_completed"
    if QuoteEngineJob.objects.filter(
        lead=lead, carrier_key=carrier, automatic=True, status__in=("failed", "blocked"),
    ).exists():
        return "carrier_not_retried"
    if QuoteEngineJob.objects.filter(lead=lead, carrier_key=carrier, status__in=QuoteEngineJob.ACTIVE_RUNNER_STATUSES).exists():
        return "active_job"
    return ""


def apply_policy_change(organization, user, *, enabled: bool, progressive_auto: bool) -> QuoteAutomationPolicy:
    """Save the switch. Turning it on does not look at leads that already exist."""
    policy = policy_for(organization)
    was = policy.enabled
    progressive = carrier_row(policy, "progressive", "auto")
    if enabled and not was:
        policy.enabled_at = timezone.now()
        QuoteAutomationAudit.objects.create(
            organization=organization, actor=user, action="enabled", detail="Automatic quoting turned on.",
        )
    elif was and not enabled:
        QuoteAutomationAudit.objects.create(
            organization=organization, actor=user, action="kill_switch", detail="Automatic quoting turned off.",
        )
        from .quote_engine_models import QuoteEngineJob

        QuoteEngineJob.objects.filter(
            lead__organization=organization, automatic=True, status=QuoteEngineJob.Status.QUEUED,
        ).update(
            status=QuoteEngineJob.Status.FAILED,
            message="Automatic quoting was turned off before the runner started.",
            payload_enc="",
        )
        QuoteAutomationOutbox.objects.filter(
            organization=organization, status=QuoteAutomationOutbox.Status.PENDING,
        ).update(
            status=QuoteAutomationOutbox.Status.SKIPPED,
            last_error="automation_disabled",
            lease_expires_at=None,
        )
    policy.enabled = enabled
    policy.updated_by = user
    policy.save(update_fields=["enabled", "enabled_at", "updated_by", "updated_at"])
    if progressive is not None and progressive.enabled != progressive_auto:
        progressive.enabled = bool(enabled and progressive_auto)
        progressive.updated_by = user
        progressive.save(update_fields=["enabled", "updated_by", "updated_at"])
        QuoteAutomationAudit.objects.create(
            organization=organization,
            actor=user,
            action="carrier_on" if progressive.enabled else "carrier_off",
            detail="progressive auto",
        )
    elif progressive is not None and not enabled and progressive.enabled:
        progressive.enabled = False
        progressive.updated_by = user
        progressive.save(update_fields=["enabled", "updated_by", "updated_at"])
    return policy


def schedule_auto_quote(lead_id: int) -> None:
    """Stage one event for this lead. The row is written now; delivery waits until commit."""
    from .insurance_quote_pipeline_models import InsuranceQuoteLead

    lead = InsuranceQuoteLead.objects.filter(pk=lead_id).first()
    if lead is not None:
        stage_auto_quote(lead)


def stage_auto_quote(lead) -> None:
    """Insert the outbox row in the surrounding transaction. Dispatch runs after it commits."""
    with transaction.atomic():
        if not _ensure_outbox(lead):
            return
        lead_id = lead.id
        transaction.on_commit(lambda: _kick(lead_id))


def evaluate_and_dispatch(lead_id: int) -> None:
    """Stage, then deliver. Used by tests and by the worker's fast path."""
    schedule_auto_quote(lead_id)
    from .quote_automation_dispatch import dispatch_due

    dispatch_due(lead_id=lead_id)


def _kick(lead_id: int) -> None:
    from .quote_automation_dispatch import dispatch_due

    if getattr(settings, "AUTOMATION_TRIGGER_EAGER", False):
        dispatch_due(lead_id=lead_id)
        return
    threading.Thread(target=dispatch_due, kwargs={"lead_id": lead_id}, daemon=True).start()


def _lead_is_candidate(lead) -> bool:
    policy = QuoteAutomationPolicy.objects.filter(organization_id=lead.organization_id).first()
    if policy is None or not policy.enabled or policy.enabled_at is None:
        return False
    if lead.created_at < policy.enabled_at:
        return False
    if (lead.insurance_type or "").strip().lower() != "auto_personal":
        return False
    if (lead.stage or "") not in OPEN_STAGES:
        return False
    allowed, _code = authorization(lead.organization, "progressive", "auto_personal")
    if not allowed:
        return False
    if lead_attempt_block(lead, "progressive"):
        return False
    from .quote_automation_api import lead_is_data_ready

    return lead_is_data_ready(lead, "progressive", "auto_personal")


def _ensure_outbox(lead) -> bool:
    """Create or reopen the one attempt row. Returns True when a pending row should be delivered."""
    key = f"lead-{lead.id}-progressive-auto-1"
    request_id = f"auto-{lead.id}-1"
    row = QuoteAutomationOutbox.objects.filter(lead=lead, idempotency_key=key).first()
    if row is None:
        if not _lead_is_candidate(lead):
            return False
        try:
            QuoteAutomationOutbox.objects.create(
                organization_id=lead.organization_id,
                lead=lead,
                request_id=request_id,
                idempotency_key=key,
                carrier="progressive",
                insurance_type="auto_personal",
                status=QuoteAutomationOutbox.Status.PENDING,
            )
        except IntegrityError:
            return False
        return True
    if row.status == QuoteAutomationOutbox.Status.PENDING:
        return True
    if row.status != QuoteAutomationOutbox.Status.SKIPPED or row.job_id:
        return False
    if QuoteEngineJob.objects.filter(lead=lead, carrier_key="progressive", automatic=True).exists():
        return False
    if not _lead_is_candidate(lead):
        return False
    QuoteAutomationOutbox.objects.filter(pk=row.pk, status=QuoteAutomationOutbox.Status.SKIPPED).update(
        status=QuoteAutomationOutbox.Status.PENDING,
        attempt_count=0,
        next_attempt_at=None,
        last_attempt_at=None,
        lease_expires_at=None,
        last_error="",
        ack_code="",
    )
    return True
