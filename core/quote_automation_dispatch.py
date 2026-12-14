"""Deliver outbox events to n8n. A gateway 202 is not success. Carrier jobs are never retried here."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .quote_automation_models import AutomationIdempotencyKey, QuoteAutomationOutbox

MAX_ATTEMPTS = 6
LEASE_SECONDS = 90
HTTP_TIMEOUT = 20
PERMANENT_STATUS = {400, 401, 403, 404, 409, 422}
STOP_CODES = {
    "not_ready",
    "automation_disabled",
    "carrier_automation_disabled",
    "carrier_not_automatic",
    "quote_completed",
    "active_job",
    "carrier_not_retried",
    "credential_locked",
    "credential_unavailable",
    "runner_offline",
    "pacing_gap",
    "pacing_daily",
    "pacing_active",
}


def backoff_seconds(attempt: int) -> int:
    """30s, 60s, 120s, 240s, 480s, then 900s."""
    return min(900, 30 * (2 ** max(attempt - 1, 0)))


def dispatch_due(*, limit: int = 25, lead_id: int | None = None) -> int:
    """Claim due pending rows and deliver them. Concurrent workers skip rows another worker holds."""
    now = timezone.now()
    claimed: list[int] = []
    with transaction.atomic():
        query = QuoteAutomationOutbox.objects.select_for_update(skip_locked=True).filter(
            status=QuoteAutomationOutbox.Status.PENDING,
        ).filter(
            Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now),
        ).filter(
            Q(lease_expires_at__isnull=True) | Q(lease_expires_at__lte=now),
        )
        if lead_id is not None:
            query = query.filter(lead_id=lead_id)
        until = now + timedelta(seconds=LEASE_SECONDS)
        for row in query.order_by("id")[:limit]:
            row.lease_expires_at = until
            row.save(update_fields=["lease_expires_at"])
            claimed.append(row.id)
    for row_id in claimed:
        _deliver(row_id)
    return len(claimed)


def accept_delivery(row: QuoteAutomationOutbox, payload: dict) -> str:
    """Mark the event delivered only when a job or a current stop reason proves n8n took responsibility."""
    if not isinstance(payload, dict) or payload.get("accepted") is not True:
        return "ack_not_durable"
    if str(payload.get("request_id") or "") != row.request_id:
        return "ack_mismatch"
    job_id = payload.get("job_id")
    if job_id not in (None, ""):
        try:
            job_id = int(job_id)
        except (TypeError, ValueError):
            return "ack_job_missing"
        linked = AutomationIdempotencyKey.objects.filter(
            key=row.request_id,
            job_id=job_id,
            service__organization_id=row.organization_id,
            job__lead_id=row.lead_id,
        ).exists()
        if not linked:
            return "ack_job_missing"
        _mark(row, QuoteAutomationOutbox.Status.SENT, ack="acked", job_id=job_id)
        return ""
    terminal = str(payload.get("terminal") or "")
    if terminal not in STOP_CODES:
        return "ack_not_durable"
    if not _stop_still_applies(row, terminal):
        return "ack_rejected"
    _mark(row, QuoteAutomationOutbox.Status.SKIPPED, ack=terminal)
    return ""


def notify_open_jobs() -> int:
    """Tell a person about human steps and stale automatic runs. Does not start or retry a portal job."""
    from .quote_automation_notify import attention_action, notify_job_attention
    from .quote_engine_models import QuoteEngineJob

    noticed = 0
    jobs = QuoteEngineJob.objects.filter(automatic=True).filter(
        Q(status__in=("waiting_otp", "needs_input", "needs_approval", "blocked", "done", "failed"))
        | Q(status__in=("claimed", "running"), lease_expires_at__lt=timezone.now())
    ).select_related("lead", "lead__assigned_to", "lead__assigned_to__user", "run")[:50]
    for job in jobs:
        action = attention_action(job)
        if action:
            noticed += notify_job_attention(job, action)
    return noticed


def _deliver(row_id: int) -> None:
    row = QuoteAutomationOutbox.objects.filter(pk=row_id, status=QuoteAutomationOutbox.Status.PENDING).first()
    if row is None:
        return
    from .quote_automation_policy import authorization

    allowed, code = authorization(row.organization, row.carrier, row.insurance_type)
    if not allowed:
        _mark(row, QuoteAutomationOutbox.Status.SKIPPED, error=code or "automation_disabled")
        return
    if _reconcile_job(row):
        return
    url = os.getenv("N8N_QUOTE_INTAKE_URL", "").strip()
    key = os.getenv("N8N_QUOTE_INTAKE_KEY", "").strip()
    if not url or not key:
        now = timezone.now()
        QuoteAutomationOutbox.objects.filter(pk=row.pk, status=QuoteAutomationOutbox.Status.PENDING).update(
            last_error="intake_not_configured",
            last_attempt_at=now,
            next_attempt_at=now + timedelta(seconds=60),
            lease_expires_at=None,
        )
        return
    body = json.dumps({
        "request_id": row.request_id,
        "quote_lead_id": row.lead_id,
        "carrier": row.carrier,
        "insurance_type": row.insurance_type,
    }).encode()
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-Regi-API-Key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            status = getattr(response, "status", 0)
            raw = response.read(4096)
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = b""
    except Exception:
        _schedule(row, "intake_unreachable", permanent=False)
        return
    if status in PERMANENT_STATUS:
        _schedule(row, "auth_rejected" if status in (401, 403) else f"http_{status}", permanent=True)
        return
    if status == 429 or status >= 500 or status not in (200, 202):
        _schedule(row, "http_429" if status == 429 else "http_5xx", permanent=False)
        return
    try:
        payload = json.loads(raw.decode() or "{}")
    except ValueError:
        payload = {}
    reason = accept_delivery(row, payload if isinstance(payload, dict) else {})
    if reason:
        _schedule(row, reason, permanent=False)


def _reconcile_job(row: QuoteAutomationOutbox) -> bool:
    linked = AutomationIdempotencyKey.objects.filter(
        key=row.request_id,
        job__isnull=False,
        service__organization_id=row.organization_id,
        job__lead_id=row.lead_id,
    ).values_list("job_id", flat=True).first()
    if not linked:
        return False
    _mark(row, QuoteAutomationOutbox.Status.SENT, ack="reconciled", job_id=linked)
    return True


def _stop_still_applies(row: QuoteAutomationOutbox, terminal: str) -> bool:
    from .quote_automation_policy import authorization, lead_attempt_block
    from .insurance_quote_pipeline_models import InsuranceQuoteLead

    lead = InsuranceQuoteLead.objects.filter(pk=row.lead_id, organization_id=row.organization_id).first()
    if lead is None:
        return False
    allowed, code = authorization(row.organization, row.carrier, row.insurance_type)
    if not allowed:
        return terminal in {code, "automation_disabled", "carrier_automation_disabled", "carrier_not_automatic"}
    block = lead_attempt_block(lead, row.carrier)
    if block:
        return terminal == block
    from .quote_automation_api import lead_is_data_ready

    if not lead_is_data_ready(lead, row.carrier, row.insurance_type):
        return terminal == "not_ready"
    from .quote_automation_api import _assess
    from .quote_automation_models import AutomationService

    service = AutomationService.objects.filter(organization_id=row.organization_id, enabled=True, can_resolve=True).first()
    if service is None:
        return terminal in {"credential_locked", "credential_unavailable", "runner_offline"}
    outcome = _assess(service, {
        "request_id": row.request_id,
        "quote_lead_id": row.lead_id,
        "carrier": row.carrier,
        "insurance_type": row.insurance_type,
    })
    if outcome.get("status") != 200:
        return False
    if outcome.get("automatic"):
        return False
    codes = outcome["body"].get("blocking_codes") or []
    return terminal in codes


def _schedule(row: QuoteAutomationOutbox, code: str, *, permanent: bool) -> None:
    attempt = row.attempt_count + 1
    now = timezone.now()
    code = _safe_code(code)
    if permanent or attempt >= MAX_ATTEMPTS:
        QuoteAutomationOutbox.objects.filter(pk=row.pk, status=QuoteAutomationOutbox.Status.PENDING).update(
            status=QuoteAutomationOutbox.Status.FAILED,
            attempt_count=attempt,
            last_attempt_at=now,
            next_attempt_at=None,
            lease_expires_at=None,
            last_error=code,
        )
        return
    QuoteAutomationOutbox.objects.filter(pk=row.pk, status=QuoteAutomationOutbox.Status.PENDING).update(
        attempt_count=attempt,
        last_attempt_at=now,
        next_attempt_at=now + timedelta(seconds=backoff_seconds(attempt)),
        lease_expires_at=None,
        last_error=code,
    )


def _mark(row: QuoteAutomationOutbox, status: str, *, ack: str = "", error: str = "", job_id: int | None = None) -> None:
    QuoteAutomationOutbox.objects.filter(pk=row.pk, status=QuoteAutomationOutbox.Status.PENDING).update(
        status=status,
        ack_code=_safe_code(ack) if ack else "",
        last_error=_safe_code(error) if error else "",
        sent_at=timezone.now() if status == QuoteAutomationOutbox.Status.SENT else None,
        lease_expires_at=None,
        job_id=job_id,
    )


def _safe_code(value: str) -> str:
    text = "".join(ch for ch in (value or "").lower() if ch.isascii() and (ch.isalnum() or ch == "_"))[:40]
    return text or "delivery_failed"
