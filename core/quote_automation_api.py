"""n8n calls these endpoints. They never open a browser, never approve a fee, and never read a login code.

The office runner remains the only program that talks to a carrier portal. A person still types the OTP
and still approves MVR / CLUE spend on the existing quote job.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .carrier_credentials_models import CarrierCredential
from .quote_automation_models import AutomationIdempotencyKey, AutomationService
from .quote_engine.carriers import get_carriers
from .quote_engine.lead_bridge import LINE_BY_TYPE, lead_to_request
from .quote_engine.validators import validate_quote_request
from .quote_engine_models import QuoteEngineJob

MAX_BODY_BYTES = 16_384
_ID = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_KEY = re.compile(r"[A-Za-z0-9._:-]{1,80}")
_SLUG = re.compile(r"[a-z0-9_]{1,40}")
_OPERATIONAL = {"credential_locked", "credential_unavailable", "runner_offline"}
_HUMAN = {
    "waiting_otp": "otp",
    "needs_input": "answer",
    "needs_approval": "spend_approval",
    "blocked": "portal_review",
}


def _unauthorized():
    return JsonResponse({"error": "unauthorized"}, status=401)


def _service(request, permission: str):
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None, _unauthorized()
    token = header[7:].strip()
    if not token.startswith("rga_") or len(token) > 200:
        return None, _unauthorized()
    service = (
        AutomationService.objects.filter(
            token_hash=AutomationService.hash_token(token),
            enabled=True,
            revoked_at__isnull=True,
        )
        .select_related("organization")
        .first()
    )
    if service is None or not service.token_matches(token):
        return None, _unauthorized()
    allowed = {"resolve": service.can_resolve, "enqueue": service.can_enqueue, "status": service.can_read_status}
    if not allowed.get(permission):
        return None, JsonResponse({"error": "forbidden", "code": "permission_denied"}, status=403)
    return service, None


def _json(request):
    raw = request.body or b""
    if len(raw) > MAX_BODY_BYTES:
        return None, JsonResponse({"error": "invalid_request", "code": "body_too_large"}, status=413)
    try:
        data = json.loads(raw.decode() or "{}")
    except (UnicodeDecodeError, ValueError):
        return None, JsonResponse({"error": "invalid_request", "code": "invalid_json"}, status=400)
    if not isinstance(data, dict):
        return None, JsonResponse({"error": "invalid_request", "code": "invalid_json"}, status=400)
    return data, None


def _parse(body: dict):
    """Accept quote_lead_id only. A client id is not a lead lookup."""
    if "client_id" in body and "quote_lead_id" not in body:
        return None, JsonResponse({"error": "invalid_request", "code": "quote_lead_id_required"}, status=400)
    request_id = str(body.get("request_id") or "").strip()
    carrier = str(body.get("carrier") or "").strip().lower()
    insurance_type = str(body.get("insurance_type") or "").strip().lower()
    if not _ID.fullmatch(request_id):
        return None, JsonResponse({"error": "invalid_request", "code": "request_id_invalid"}, status=400)
    if not _SLUG.fullmatch(carrier):
        return None, JsonResponse({"error": "invalid_request", "code": "carrier_invalid"}, status=400)
    if not _SLUG.fullmatch(insurance_type):
        return None, JsonResponse({"error": "invalid_request", "code": "insurance_type_invalid"}, status=400)
    try:
        quote_lead_id = int(body.get("quote_lead_id"))
    except (TypeError, ValueError):
        return None, JsonResponse({"error": "invalid_request", "code": "quote_lead_id_required"}, status=400)
    if quote_lead_id < 1:
        return None, JsonResponse({"error": "invalid_request", "code": "quote_lead_id_required"}, status=400)
    return {
        "request_id": request_id,
        "quote_lead_id": quote_lead_id,
        "carrier": carrier,
        "insurance_type": insurance_type,
        "client_id_sent": "client_id" in body,
    }, None


def _issues(items) -> list[dict]:
    out = []
    for item in items:
        out.append({"field": str(item.field)[:80], "code": str(item.code)[:40], "severity": item.severity})
    return out


def _adapter(carrier: str):
    for row in get_carriers():
        if row.key == carrier:
            return row
    return None


def _credential(org, carrier: str, line: str):
    return (
        CarrierCredential.objects.filter(organization=org, carrier_key=carrier, line=line, enabled=True)
        .order_by("id")
        .first()
    )


def _queue_code(why: str) -> str:
    text = (why or "").lower()
    if "offline" in text:
        return "runner_offline"
    if "portal stopped" in text or "locked" in text:
        return "credential_locked"
    if "off or missing" in text:
        return "credential_unavailable"
    if "already running" in text:
        return "pacing_active"
    if "wait about" in text:
        return "pacing_gap"
    if "daily limit" in text:
        return "pacing_daily"
    return "not_queued"


def _assess(service, parsed: dict) -> dict:
    from .insurance_quote_pipeline_models import InsuranceQuoteLead
    from .quote_engine import runner_queue

    lead = InsuranceQuoteLead.objects.filter(pk=parsed["quote_lead_id"], organization=service.organization).first()
    if lead is None:
        return {"status": 404, "ready": False, "block": "quote_lead_not_found", "body": {"error": "not_found", "code": "quote_lead_not_found"}}
    if (lead.insurance_type or "").strip().lower() != parsed["insurance_type"]:
        return {"status": 409, "ready": False, "block": "insurance_type_mismatch", "body": {"error": "conflict", "code": "insurance_type_mismatch"}}

    errors = []
    warnings = []
    if parsed["client_id_sent"]:
        warnings.append({"field": "client_id", "code": "client_id_ignored", "severity": "warning"})

    adapter = _adapter(parsed["carrier"])
    registered = adapter is not None
    lob = LINE_BY_TYPE.get(parsed["insurance_type"], "")
    if not lob:
        errors.append({"field": "insurance_type", "code": "unsupported_insurance_type", "severity": "error"})
    if not registered:
        errors.append({"field": "carrier", "code": "unsupported_carrier", "severity": "error"})

    eligible = False
    implemented = False
    portal_block = None
    cred = None
    if lob and registered:
        from .quote_automation_policy import attach_approved_coverage

        request = attach_approved_coverage(service.organization, lead_to_request(lead))
        for item in _issues(validate_quote_request(request)):
            if item["severity"] == "error":
                errors.append(item)
            else:
                warnings.append(item)
        eligible = adapter.eligibility(request) is None
        if not eligible:
            errors.append({"field": "carrier", "code": "carrier_ineligible", "severity": "error"})
        from quote_runner.plugins import get_plugin

        implemented = lob in adapter.implemented_lines and get_plugin(parsed["carrier"]) is not None
        if not implemented:
            errors.append({"field": "carrier", "code": "execution_not_implemented", "severity": "error"})
        elif lob == "auto" and parsed["carrier"] == "progressive":
            drivers = request.get("drivers") or []
            vehicles = request.get("vehicles") or []
            if len(drivers) != 1 or len(vehicles) != 1:
                portal_block = "household_not_automated"
            elif (vehicles[0].get("ownership") or "") in ("financed", "leased"):
                portal_block = "lienholder_not_automated"
            else:
                _converted, why = get_plugin(parsed["carrier"]).prepare(request)
                if why:
                    portal_block = "portal_input_missing"
            if portal_block:
                errors.append({"field": "carrier", "code": portal_block, "severity": "error"})
        if implemented and eligible and portal_block is None:
            cred = _credential(service.organization, parsed["carrier"], lob)

    locked = bool(cred and cred.status == cred.Status.LOCKED)
    credential_enabled = bool(cred and cred.enabled and cred.has_password_or_local() and not locked)
    runner_available = runner_queue.runner_online(service.organization) if lob == "auto" and implemented else False
    if errors:
        block = "not_ready"
    elif locked:
        block = "credential_locked"
    elif not credential_enabled:
        block = "credential_unavailable"
    elif not runner_available:
        block = "runner_offline"
    else:
        block = None
    ready = block is None
    from .quote_automation_policy import authorization, lead_attempt_block

    policy_ok, policy_code = authorization(service.organization, parsed["carrier"], parsed["insurance_type"])
    attempt_code = lead_attempt_block(lead, parsed["carrier"]) if ready or block in _OPERATIONAL else ""
    data_ready = block in (None, *_OPERATIONAL)
    carrier_ready = ready
    blocking_codes = []
    if not data_ready:
        blocking_codes.extend(row["code"] for row in errors)
    if attempt_code:
        blocking_codes.append(attempt_code)
    if not policy_ok:
        blocking_codes.append(policy_code)
    if block in _OPERATIONAL:
        blocking_codes.append(block)
    automatic = bool(data_ready and carrier_ready and policy_ok and not attempt_code)
    body = {
        "request_id": parsed["request_id"],
        "quote_lead_id": lead.id,
        "organization_id": service.organization_id,
        "insurance_type": parsed["insurance_type"],
        "line_of_business": lob or None,
        "ready": ready,
        "data_ready": data_ready,
        "carrier_ready": carrier_ready,
        "policy_authorized": policy_ok,
        "automatic_execution_ready": automatic,
        "human_action_required": not automatic,
        "blocking_codes": blocking_codes,
        "later_human_actions": ["otp", "spend_approval"] if adapter and adapter.spend_gate and implemented else [],
        "errors": errors,
        "warnings": warnings,
        "carrier": {
            "key": parsed["carrier"],
            "registered": registered,
            "eligible": eligible,
            "implemented": implemented,
            "credential_enabled": credential_enabled,
            "credential_locked": locked,
            "runner_available": runner_available,
            "spend_gate": bool(adapter.spend_gate) if adapter else False,
        },
    }
    return {
        "status": 200,
        "ready": ready,
        "automatic": automatic,
        "block": attempt_code or (policy_code if not policy_ok else block),
        "body": body,
        "lead": lead,
        "credential": cred if credential_enabled else None,
    }


def lead_is_data_ready(lead, carrier: str, insurance_type: str) -> bool:
    """True when the saved lead has the fields the portal run needs. Does not contact a carrier."""
    from .quote_engine.lead_bridge import LINE_BY_TYPE, lead_to_request
    from .quote_engine.validators import has_errors, validate_quote_request

    if LINE_BY_TYPE.get((insurance_type or "").strip().lower()) != "auto" or carrier != "progressive":
        return False
    from .quote_automation_policy import attach_approved_coverage

    request = attach_approved_coverage(lead.organization, lead_to_request(lead))
    if has_errors(validate_quote_request(request)):
        return False
    drivers = request.get("drivers") or []
    vehicles = request.get("vehicles") or []
    if len(drivers) != 1 or len(vehicles) != 1:
        return False
    if (vehicles[0].get("ownership") or "") in ("financed", "leased"):
        return False
    from quote_runner.plugins import get_plugin

    plugin = get_plugin(carrier)
    if plugin is None:
        return False
    _converted, why = plugin.prepare(request)
    return not why


def _digest(parsed: dict) -> str:
    raw = json.dumps(
        {
            "quote_lead_id": parsed["quote_lead_id"],
            "carrier": parsed["carrier"],
            "insurance_type": parsed["insurance_type"],
            "request_id": parsed["request_id"],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _claim(service, key: str, digest: str):
    from django.db import OperationalError

    row = None
    for _ in range(40):
        try:
            with transaction.atomic():
                row = AutomationIdempotencyKey.objects.create(service=service, key=key, payload_hash=digest)
            return row, "created"
        except IntegrityError:
            row = AutomationIdempotencyKey.objects.filter(service=service, key=key).first()
            if row is None:
                continue
            if not hmac.compare_digest(row.payload_hash, digest):
                return row, "conflict"
            if row.job_id:
                return row, "replay"
            time.sleep(0.05)
        except OperationalError:
            time.sleep(0.05)
    return row, "busy"


def _public_job(job: QuoteEngineJob, *, replay: bool = False) -> dict:
    from django.utils import timezone

    from .quote_automation_notify import result_kind

    results = []
    if job.status == QuoteEngineJob.Status.DONE and job.run_id:
        for row in job.run.results or []:
            if not isinstance(row, dict):
                continue
            indicative = bool(row.get("indicative"))
            status = str(row.get("status") or "")[:20]
            results.append({
                "carrier": str(row.get("carrier") or "")[:60],
                "status": status,
                "indicative": indicative,
                "final": status == "quoted" and not indicative,
            })
    return {
        "job_id": job.id,
        "quote_lead_id": job.lead_id,
        "status": job.status,
        "carrier": job.carrier_key,
        "spend_approved": bool(job.spend_approved),
        "human_action": _HUMAN.get(job.status),
        "idempotent_replay": replay,
        "automatic": bool(job.automatic),
        "result_kind": result_kind(job) if job.status in ("done", "failed", "blocked") else "",
        "lease_expired": bool(
            job.lease_expires_at and job.lease_expires_at < timezone.now() and job.status in ("claimed", "running")
        ),
        "results": results,
    }


def _execution_refusal(outcome: dict):
    """Refuse a job unless the server policy, the data, and the carrier are all clear."""
    if outcome.get("status") != 200:
        return JsonResponse(outcome["body"], status=outcome["status"])
    body = outcome["body"]
    if not body.get("data_ready"):
        return JsonResponse({**body, "error": "not_ready"}, status=422)
    codes = body.get("blocking_codes") or []
    if "quote_completed" in codes or "stage_not_quotable" in codes or "carrier_not_retried" in codes:
        code = "carrier_not_retried" if "carrier_not_retried" in codes else "quote_completed"
        return JsonResponse({**body, "error": code, "code": code}, status=409)
    if "active_job" in codes:
        return JsonResponse({**body, "error": "active_job", "code": "active_job"}, status=409)
    if not body.get("policy_authorized"):
        code = "automation_disabled"
        for item in codes:
            if item in {"automation_disabled", "carrier_automation_disabled", "carrier_not_automatic"}:
                code = item
        return JsonResponse({"error": "forbidden", "code": code}, status=403)
    if not body.get("carrier_ready"):
        code = outcome.get("block") if outcome.get("block") in _OPERATIONAL else "not_ready"
        status = 409 if code in _OPERATIONAL else 422
        return JsonResponse({**body, "error": code}, status=status)
    if not body.get("automatic_execution_ready"):
        return JsonResponse({"error": "forbidden", "code": "automation_disabled"}, status=403)
    return None


def _job_response(job: QuoteEngineJob, *, created: bool, replay: bool = False):
    return JsonResponse(_public_job(job, replay=replay), status=201 if created else 200)


@csrf_exempt
@require_http_methods(["POST"])
def resolve_quote(request):
    service, denied = _service(request, "resolve")
    if denied:
        return denied
    body, denied = _json(request)
    if denied:
        return denied
    parsed, denied = _parse(body)
    if denied:
        return denied
    outcome = _assess(service, parsed)
    return JsonResponse(outcome["body"], status=outcome["status"])


@csrf_exempt
@require_http_methods(["POST"])
def create_quote_job(request):
    from django.db import OperationalError

    from .quote_engine import runner_queue

    service, denied = _service(request, "enqueue")
    if denied:
        return denied
    body, denied = _json(request)
    if denied:
        return denied
    if body.get("authorize_execution") is not True:
        return JsonResponse({"error": "forbidden", "code": "execution_not_authorized"}, status=403)
    parsed, denied = _parse(body)
    if denied:
        return denied
    idem = str(request.headers.get("Idempotency-Key") or "").strip()
    if not _KEY.fullmatch(idem):
        return JsonResponse({"error": "invalid_request", "code": "idempotency_key_required"}, status=400)
    row, state = _claim(service, idem, _digest(parsed))
    if state == "conflict":
        return JsonResponse({"error": "conflict", "code": "idempotency_conflict"}, status=409)
    if state == "replay":
        job = QuoteEngineJob.objects.filter(pk=row.job_id, lead__organization=service.organization).first()
        if job is None:
            return JsonResponse({"error": "not_found", "code": "quote_job_not_found"}, status=404)
        return _job_response(job, created=False, replay=True)
    if state == "busy":
        return JsonResponse({"error": "conflict", "code": "idempotency_busy"}, status=409)

    outcome = None
    for _attempt in range(6):
        try:
            outcome = _assess(service, parsed)
            break
        except OperationalError:
            time.sleep(0.05)
    if outcome is None or outcome["status"] != 200:
        AutomationIdempotencyKey.objects.filter(pk=row.pk, job__isnull=True).delete()
        if outcome is None:
            return JsonResponse({"error": "not_queued", "code": "not_queued"}, status=409)
        return JsonResponse(outcome["body"], status=outcome["status"])
    refused = _execution_refusal(outcome)
    if refused is not None:
        AutomationIdempotencyKey.objects.filter(pk=row.pk, job__isnull=True).delete()
        return refused

    again = _assess(service, parsed)
    refused = _execution_refusal(again)
    if refused is not None:
        AutomationIdempotencyKey.objects.filter(pk=row.pk, job__isnull=True).delete()
        return refused

    job, why = None, "not_queued"
    for _attempt in range(8):
        try:
            job, why = runner_queue.enqueue(
                again["lead"], {}, None, service.organization, spend_approved=False,
                credential=again["credential"], automatic=True,
            )
            break
        except OperationalError:
            time.sleep(0.05)
    if job is None:
        AutomationIdempotencyKey.objects.filter(pk=row.pk, job__isnull=True).delete()
        code = _queue_code(why)
        return JsonResponse({"error": code, "code": code}, status=409)
    if job.spend_approved:
        QuoteEngineJob.objects.filter(pk=job.pk).update(spend_approved=False)
        job.spend_approved = False
    linked = False
    for _attempt in range(10):
        try:
            row.job = job
            row.save(update_fields=["job"])
            linked = True
            break
        except OperationalError:
            time.sleep(0.05)
    if not linked:
        QuoteEngineJob.objects.filter(pk=job.pk, status="queued").delete()
        AutomationIdempotencyKey.objects.filter(pk=row.pk, job__isnull=True).delete()
        return JsonResponse({"error": "not_queued", "code": "not_queued"}, status=409)
    return _job_response(job, created=True)


@csrf_exempt
@require_http_methods(["GET"])
def quote_job_status(request, job_id: int):
    service, denied = _service(request, "status")
    if denied:
        return denied
    job = (
        QuoteEngineJob.objects.filter(pk=job_id, lead__organization=service.organization)
        .select_related("run", "lead")
        .first()
    )
    if job is None:
        return JsonResponse({"error": "not_found", "code": "quote_job_not_found"}, status=404)
    return JsonResponse(_public_job(job), status=200)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def quote_jobs(request):
    if request.method == "GET":
        return list_quote_jobs(request)
    return create_quote_job(request)


def list_quote_jobs(request):
    """Active automatic jobs, plus ones that finished in the last 20 minutes. Read only."""
    from datetime import timedelta

    from django.db.models import Q
    from django.utils import timezone

    from .quote_automation_models import AutomationIdempotencyKey
    from .quote_automation_notify import result_kind

    service, denied = _service(request, "status")
    if denied:
        return denied
    try:
        limit = min(max(int(request.GET.get("limit") or 50), 1), 50)
    except ValueError:
        limit = 50
    cursor = str(request.GET.get("cursor") or "").strip()
    now = timezone.now()
    recent = now - timedelta(minutes=20)
    query = QuoteEngineJob.objects.filter(
        lead__organization=service.organization, automatic=True,
    ).filter(
        Q(status__in=QuoteEngineJob.ACTIVE_RUNNER_STATUSES)
        | Q(status__in=("done", "failed", "blocked"), updated_at__gte=recent)
    ).select_related("run").order_by("id")
    if cursor.isdigit():
        query = query.filter(id__gt=int(cursor))
    rows = list(query[: limit + 1])
    page, extra = rows[:limit], rows[limit:]
    request_ids = {
        item.job_id: item.key
        for item in AutomationIdempotencyKey.objects.filter(
            job_id__in=[job.id for job in page],
            service__organization=service.organization,
        )
    }
    jobs = []
    for job in page:
        jobs.append({
            "job_id": job.id,
            "quote_lead_id": job.lead_id,
            "request_id": request_ids.get(job.id, ""),
            "status": job.status,
            "carrier": job.carrier_key,
            "automatic": True,
            "human_action": _HUMAN.get(job.status),
            "lease_expired": bool(job.lease_expires_at and job.lease_expires_at < now and job.status in ("claimed", "running")),
            "result_kind": result_kind(job) if job.status in ("done", "failed", "blocked") else "",
        })
    return JsonResponse({
        "jobs": jobs,
        "next_cursor": str(page[-1].id) if extra and page else "",
    })


@csrf_exempt
@require_http_methods(["POST"])
def ack_quote_event(request):
    """n8n confirms it kept request_id and either queued the job or stopped for a reason Django still agrees with."""
    from .quote_automation_dispatch import accept_delivery
    from .quote_automation_models import QuoteAutomationOutbox

    service, denied = _service(request, "enqueue")
    if denied:
        return denied
    body, denied = _json(request)
    if denied:
        return denied
    request_id = str(body.get("request_id") or "").strip()
    if not _ID.fullmatch(request_id):
        return JsonResponse({"error": "invalid_request", "code": "request_id_invalid"}, status=400)
    row = QuoteAutomationOutbox.objects.filter(
        request_id=request_id, organization=service.organization,
    ).first()
    if row is None:
        return JsonResponse({"error": "not_found", "code": "event_not_found"}, status=404)
    if row.status in (QuoteAutomationOutbox.Status.SENT, QuoteAutomationOutbox.Status.SKIPPED):
        return JsonResponse({"request_id": row.request_id, "status": row.status, "duplicate": True})
    if row.status != QuoteAutomationOutbox.Status.PENDING:
        return JsonResponse({"error": "conflict", "code": "event_closed"}, status=409)
    reason = accept_delivery(row, body)
    row.refresh_from_db()
    if reason:
        return JsonResponse({"error": "conflict", "code": reason, "request_id": row.request_id}, status=409)
    return JsonResponse({"request_id": row.request_id, "status": row.status, "duplicate": False})


@csrf_exempt
@require_http_methods(["POST"])
def quote_job_attention(request, job_id: int):
    """Ask RegiManager to show one notice. The job's real state decides the action, not the caller."""
    from .quote_automation_notify import attention_action, notify_job_attention

    service, denied = _service(request, "status")
    if denied:
        return denied
    body, denied = _json(request)
    if denied:
        return denied
    job = (
        QuoteEngineJob.objects.filter(pk=job_id, lead__organization=service.organization, automatic=True)
        .select_related("lead", "lead__assigned_to", "lead__assigned_to__user", "run")
        .first()
    )
    if job is None:
        return JsonResponse({"error": "not_found", "code": "quote_job_not_found"}, status=404)
    expected = attention_action(job)
    requested = str(body.get("action") or "").strip()
    if not expected or requested != expected:
        return JsonResponse({"error": "conflict", "code": "action_mismatch", "action": expected}, status=409)
    created = notify_job_attention(job, expected)
    return JsonResponse({
        "job_id": job.id,
        "quote_lead_id": job.lead_id,
        "action": expected,
        "created": created > 0,
    })


@csrf_exempt
@require_http_methods(["POST"])
def quote_job_verification(request, job_id: int):
    """Let n8n authorize one automated login-code read. The code itself never enters this response."""
    from datetime import timedelta

    from django.utils import timezone

    service, denied = _service(request, "status")
    if denied:
        return denied
    body, denied = _json(request)
    if denied:
        return denied
    if body.get("authorize") is not True:
        return JsonResponse({"error": "invalid_request", "code": "authorize_required"}, status=400)
    job = (
        QuoteEngineJob.objects.filter(pk=job_id, lead__organization=service.organization, automatic=True)
        .first()
    )
    if job is None:
        return JsonResponse({"error": "not_found", "code": "quote_job_not_found"}, status=404)
    if (job.carrier_key or "progressive") != "progressive":
        return JsonResponse({"accepted": False, "code": "verification_unsupported"}, status=422)
    if job.status == "blocked":
        return JsonResponse({"accepted": False, "code": "carrier_refused"}, status=409)
    if job.status != "waiting_otp":
        return JsonResponse({"accepted": False, "code": "not_waiting"}, status=409)
    if job.lease_expires_at and job.lease_expires_at < timezone.now():
        return JsonResponse({"accepted": False, "code": "verification_expired"}, status=409)
    window = timedelta(minutes=10)
    now = timezone.now()
    if job.otp_code_enc or job.otp_verification_used_at:
        return JsonResponse({"accepted": True, "job_id": job.id, "duplicate": True, "stored": True, "pending": False})
    if job.otp_verification_requested_at and now - job.otp_verification_requested_at > window:
        return JsonResponse({"accepted": False, "code": "verification_expired"}, status=409)
    if not job.otp_verification_requested_at:
        job.otp_verification_requested_at = now
        job.save(update_fields=["otp_verification_requested_at", "updated_at"])
    from quote_runner.gmail_otp import MailboxUnavailable, read_authorized_code
    from .carrier_credentials_models import encrypt_secret

    try:
        code = read_authorized_code()
    except MailboxUnavailable:
        return JsonResponse({"accepted": False, "job_id": job.id, "code": "verification_unavailable"}, status=503)
    if not code:
        return JsonResponse({"accepted": True, "job_id": job.id, "stored": False, "pending": True, "duplicate": False})
    job.otp_code_enc = encrypt_secret(code)
    job.otp_verification_used_at = now
    job.save(update_fields=["otp_code_enc", "otp_verification_used_at", "updated_at"])
    return JsonResponse({"accepted": True, "job_id": job.id, "stored": True, "pending": False, "duplicate": False})
