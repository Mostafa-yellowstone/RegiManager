"""Queue side of the office runner: enqueue a job, hand it to the runner, take its events and result.

The request (customer data) is stored encrypted on the job only while the job is active and is wiped when it ends.
The carrier password is never in the payload: the runner keeps it on its own PC.
"""
from __future__ import annotations

import json
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import pacing

LEASE_MINUTES = 30
MAX_MESSAGE = 300
RUNNER_STATUSES = {"running", "waiting_otp", "needs_input", "needs_approval", "blocked", "failed"}


def runner_online(org) -> bool:
    from ..quote_engine_models import RunnerDevice
    return any(d.is_online() for d in RunnerDevice.objects.filter(organization=org, enabled=True))


def org_uses_runner(org) -> bool:
    from ..quote_engine_models import RunnerDevice
    return RunnerDevice.objects.filter(organization=org, enabled=True).exists()


def enqueue(lead, extra: dict, user, org, spend_approved: bool = False, credential=None, automatic: bool = False):
    """Create a queued job. Returns (job, None) or (None, reason). Checks pacing and that a runner is online."""
    from ..carrier_credentials_models import CarrierCredential, encrypt_secret
    from ..quote_engine_models import QuoteEngineJob
    from .lead_bridge import lead_to_request

    if not runner_online(org):
        return None, "The office computer is offline. Nothing was sent to the carrier."
    cred = credential or CarrierCredential.objects.filter(organization=org, carrier_key="progressive", line="auto", enabled=True).order_by("id").first()
    with transaction.atomic():
        if cred is not None:
            CarrierCredential.objects.select_for_update().get(id=cred.id)  # serialise two clicks on the same login
        why = pacing.can_start(cred)
        if why:
            return None, why
        from ..quote_automation_policy import attach_approved_coverage
        req = attach_approved_coverage(org, lead_to_request(lead, extra))
        job = QuoteEngineJob.objects.create(
            lead=lead, created_by=user, status="queued", spend_approved=spend_approved, automatic=automatic,
            carrier_key=cred.carrier_key,
            credential=cred, otp_carrier="Progressive", otp_hint_email=cred.otp_email,
            payload_enc=encrypt_secret(json.dumps({"request": req, "extra": extra or {}})),
            message="Waiting for the runner.",
        )
    # Answers given on this lead's last run carry over (the run re-starts from the beginning, so they must be asked again at most once).
    from ..quote_engine_models import QuoteRunNote
    prev = QuoteEngineJob.objects.filter(lead=lead).exclude(id=job.id).order_by("-created_at").first()
    if prev and timezone.now() - prev.created_at < timedelta(hours=24):
        for n in QuoteRunNote.objects.filter(job=prev, kind="override"):
            QuoteRunNote.objects.create(job=job, author=n.author, kind="override", key=n.key, value=n.value)
    return job, None


def _wipe(job) -> None:
    job.payload_enc = ""
    job.pending_question = {}


def expire_stale(org) -> int:
    """A claimed job whose runner stopped reporting is failed, not retried: a retry could open a second quote."""
    from ..quote_engine_models import QuoteEngineJob
    n = 0
    for job in QuoteEngineJob.objects.filter(lead__organization=org, status__in=("claimed", "running", "waiting_otp", "needs_input", "needs_approval"),
                                             lease_expires_at__lt=timezone.now()):
        job.status, job.message = "failed", "The runner stopped reporting. Check the PC, then run again."
        _wipe(job)
        job.save()
        n += 1
    return n


def claim_next(device):
    """Give the oldest queued job of this device's organization to the runner. One active job per device."""
    from ..carrier_credentials_models import decrypt_secret
    from ..quote_engine_models import QuoteEngineJob

    expire_stale(device.organization)
    with transaction.atomic():
        if QuoteEngineJob.objects.filter(runner=device, status__in=("claimed", "running", "waiting_otp", "needs_input", "needs_approval")).exists():
            return None
        while True:
            job = (QuoteEngineJob.objects.select_for_update(skip_locked=True)
                   .filter(lead__organization=device.organization, status="queued").order_by("created_at").first())
            if job is None:
                return None
            if job.automatic and not _automatic_quoting_enabled(device.organization_id):
                job.status = "failed"
                job.message = "Automatic quoting was turned off before the runner started."
                _wipe(job)
                job.save()
                continue
            break
        cred = job.credential
        if cred is None or not cred.enabled or cred.status == cred.Status.LOCKED:
            job.status, job.message = "failed", "The carrier login was turned off before the run started."
            _wipe(job)
            job.save()
            return None
        now = timezone.now()
        job.status, job.runner, job.claimed_at = "claimed", device, now
        job.lease_expires_at = now + timedelta(minutes=LEASE_MINUTES)
        job.message = "The runner picked up the quote."
        job.save()
    payload = json.loads(decrypt_secret(job.payload_enc)) if job.payload_enc else {}
    return {"id": job.id, "carrier": job.carrier_key, "username": cred.username, "portal_url": cred.portal_url,
            "organization_id": device.organization_id,
            "spend_approved": job.spend_approved, "request": payload.get("request", {}), "extra": payload.get("extra", {}),
            "limits": {"min_gap_minutes": int(pacing.min_gap(job.carrier_key).total_seconds() // 60), "daily_cap": pacing.daily_cap(job.carrier_key)}}


def record_event(job, status: str, message: str = "", steps_done=None, question=None) -> None:
    if status not in RUNNER_STATUSES:
        raise ValueError("Unknown status.")
    job.status = status
    job.message = (message or "")[:MAX_MESSAGE]
    if isinstance(steps_done, list):
        job.steps_done = [str(s)[:40] for s in steps_done][:20]
    job.pending_question = {k: str(v)[:200] for k, v in (question or {}).items() if k in ("field", "text")} if status == "needs_input" else {}
    job.lease_expires_at = timezone.now() + timedelta(minutes=LEASE_MINUTES)
    if status == "running" and job.otp_verification_requested_at and not job.otp_verification_used_at:
        job.otp_verification_used_at = timezone.now()
    if status in ("blocked", "failed"):
        _wipe(job)
        if status == "blocked" and job.credential_id:
            cred = job.credential
            cred.record_result(False, status=cred.Status.LOCKED, error="The portal showed a challenge or lockout. Stopped.")
    job.save()
    if job.automatic and status in ("waiting_otp", "needs_input", "needs_approval", "blocked", "failed"):
        from ..quote_automation_notify import notify_job_attention
        notify_job_attention(job)


def _automatic_quoting_enabled(organization_id: int) -> bool:
    from ..quote_automation_models import QuoteAutomationPolicy
    policy = QuoteAutomationPolicy.objects.filter(organization_id=organization_id).only("enabled").first()
    return bool(policy and policy.enabled)


def control_state(job) -> dict:
    """What the runner polls while it waits. The login code is returned once and cleared."""
    from ..carrier_credentials_models import decrypt_secret
    from ..quote_engine_models import QuoteEngineJob, QuoteRunNote

    job.refresh_from_db()
    if job.status in ("claimed", "running", "waiting_otp", "needs_input", "needs_approval"):
        job.lease_expires_at = timezone.now() + timedelta(minutes=LEASE_MINUTES)
        job.save(update_fields=["lease_expires_at"])
    code = ""
    if job.otp_code_enc:
        code = decrypt_secret(job.otp_code_enc)
        QuoteEngineJob.objects.filter(id=job.id, otp_code_enc=job.otp_code_enc).update(
            otp_code_enc="", otp_verification_used_at=timezone.now(),
        )
    authorized = False
    if (
        job.status == "waiting_otp"
        and job.otp_verification_requested_at
        and not job.otp_verification_used_at
        and timezone.now() - job.otp_verification_requested_at <= timedelta(minutes=10)
    ):
        authorized = True
    overrides = {n.key: n.value for n in QuoteRunNote.objects.filter(job=job, kind="override")}
    return {"cancel": bool(job.cancel_requested or job.otp_cancelled), "spend_approved": job.spend_approved,
            "otp_code": code, "verification_authorized": authorized, "overrides": overrides, "status": job.status}


def finish(job, results: list[dict]) -> int:
    """Store the runner's results like a normal run and file quoted options on the lead. Returns options added."""
    from ..quote_engine_models import QuoteEngineRun
    from .carriers import QuoteResult
    from .lead_bridge import file_results_to_pipeline
    from .runner import RunReport

    clean = []
    for r in results[:5]:
        clean.append({"carrier": str(r.get("carrier", "Progressive"))[:60], "status": str(r.get("status", "error"))[:20],
                      "premium_monthly": r.get("premium_monthly"), "premium_term": r.get("premium_term"),
                      "term_months": r.get("term_months"), "detail": str(r.get("detail", ""))[:300], "quote_ref": str(r.get("quote_ref", ""))[:60],
                      "indicative": bool(r.get("indicative"))})
    run = QuoteEngineRun.objects.create(lead=job.lead, created_by=job.created_by, line_of_business="auto", blocked=False, issues=[], results=clean)
    # A final rate is status quoted, after MVR/CLUE, and not marked indicative. Anything else stays off the lead.
    report = RunReport(issues=[], results=[QuoteResult(c["carrier"], c["status"], c["premium_monthly"], c["premium_term"], c["term_months"], c["detail"], c["quote_ref"])
                                           for c in clean if c["status"] == "quoted" and not c["indicative"] and c.get("premium_term")])
    n = file_results_to_pipeline(job.lead, report, user=job.created_by)
    job.status, job.run = "done", run
    job.message = f"{n} quote(s) added to the lead." if n else ("Indicative rate only. See the run page." if any(c["indicative"] for c in clean) else "Finished. No quote was added.")
    _wipe(job)
    job.otp_code_enc = ""
    job.save()
    if job.automatic:
        from ..quote_automation_notify import notify_job_attention
        notify_job_attention(job)
    if job.credential_id:
        job.credential.record_result(True)
    return n
