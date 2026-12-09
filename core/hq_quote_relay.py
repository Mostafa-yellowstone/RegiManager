"""The office checks a quote on its own, then the portal run starts.

Four seated roles look at the file. Nothing here waits for someone to talk
to the virtual office. A hard stop keeps the portal closed. A clean file is
handed straight to the quote runner that already exists.
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from .hq_models import HqQuoteRelay, HqWorkforceRole

STEP_SECONDS = 3.2
_TERMINAL = {"done", "failed", "blocked", "needs_input", "needs_approval"}
_PORTAL = {
    "queued": "The portal run is queued.",
    "claimed": "The runner picked up the portal job.",
    "running": "The portal run is in progress.",
    "waiting_otp": "The portal is waiting for the login code.",
    "done": "The portal finished.",
    "failed": "The portal stopped with an error.",
    "blocked": "The portal showed a challenge and stopped.",
    "needs_input": "The portal is waiting for an answer.",
    "needs_approval": "The indicative rate is ready. A person still has to approve the MVR charge.",
}
_ROLES = (
    ("personal_auto_intake_agent", "Personal Auto Intake Agent"),
    ("personal_auto_data_collection_agent", "Personal Auto Data Collection Agent"),
    ("personal_auto_document_checker", "Personal Auto Document Checker"),
    ("personal_auto_quote_preparation_agent", "Personal Auto Quote Preparation Agent"),
)


def open_quote_relay(organization, lead, actor, problems=None):
    """Record the four checks. Block the portal when this file cannot be quoted."""
    steps = _steps(lead, problems or [])
    blocked = any(not step["ok"] for step in steps)
    portal_code, portal_name = _portal_seat(organization)
    name = (lead.client_name or "This quote").strip()
    if blocked:
        failed = next(step for step in steps if not step["ok"])
        brief = f"{name}. {failed['title']} stopped the file. {failed['note']} The portal was not started."
        status = HqQuoteRelay.Status.STOPPED
    else:
        brief = _hand_brief(name, steps, portal_name, "The portal run is starting.")
        status = HqQuoteRelay.Status.CHECKING
    return HqQuoteRelay.objects.create(
        organization=organization,
        lead=lead,
        actor=actor,
        status=status,
        blocked=blocked,
        steps=steps,
        brief=brief,
        portal_code=portal_code,
        portal_name=portal_name,
    )


def attach_portal_job(relay, job):
    if relay is None or job is None or relay.blocked:
        return relay
    relay.job = job
    relay.status = HqQuoteRelay.Status.RUNNING
    relay.brief = _hand_brief(
        (relay.lead.client_name or "This quote").strip(),
        relay.steps,
        relay.portal_name or "Progressive Insurance Agent",
        "The portal run has started.",
    )
    relay.save(update_fields=["job", "status", "brief", "updated_at"])
    return relay


def stop_relay(relay, reason: str):
    if relay is None:
        return None
    relay.status = HqQuoteRelay.Status.STOPPED
    relay.blocked = True
    relay.brief = reason[:500]
    relay.save(update_fields=["status", "blocked", "brief", "updated_at"])
    return relay


def relay_snapshot(organization):
    """The handoff the office should draw, or None when the floor is quiet."""
    relay = (
        HqQuoteRelay.objects.filter(organization=organization)
        .select_related("lead", "job")
        .order_by("-id")
        .first()
    )
    if relay is None:
        return None
    relay = _refresh(relay)
    if relay.brief_spoken and relay.updated_at < timezone.now() - timedelta(seconds=90):
        return None
    return _payload(relay)


def mark_brief_spoken(organization, relay_id: int) -> bool:
    updated = HqQuoteRelay.objects.filter(organization=organization, id=relay_id).update(
        brief_spoken=True,
        updated_at=timezone.now(),
    )
    return bool(updated)


def _refresh(relay):
    job = relay.job
    if job is None or relay.status in {HqQuoteRelay.Status.STOPPED, HqQuoteRelay.Status.BRIEFED}:
        return relay
    job.refresh_from_db()
    note = _PORTAL.get(job.status, "The portal run is in progress.")
    if (job.message or "").strip() and job.status in _TERMINAL:
        note = f"{note} {(job.message or '').strip()[:180]}"
    name = (relay.lead.client_name or "This quote").strip()
    portal = relay.portal_name or "Progressive Insurance Agent"
    if job.status in _TERMINAL:
        relay.status = HqQuoteRelay.Status.BRIEFED
        relay.brief = f"{name}. {portal} finished this pass. {note}"
        relay.save(update_fields=["status", "brief", "updated_at"])
    else:
        relay.brief = f"{name}. {portal} has the file. {note}"
    return relay


def _payload(relay):
    return {
        "active": True,
        "id": relay.id,
        "client": (relay.lead.client_name or "This quote").strip(),
        "status": relay.status,
        "blocked": relay.blocked,
        "steps": relay.steps,
        "brief": relay.brief,
        "speak": relay.status in {HqQuoteRelay.Status.BRIEFED, HqQuoteRelay.Status.STOPPED} and not relay.brief_spoken,
        "started_ms": int(relay.created_at.timestamp() * 1000),
        "step_seconds": STEP_SECONDS,
        "portal": {"code": relay.portal_code, "name": relay.portal_name or "Portal"},
    }


def _portal_seat(organization):
    role = (
        HqWorkforceRole.objects.filter(
            organization=organization,
            is_active=True,
            code__startswith="carrier_rate_",
            title__icontains="Progressive",
        )
        .order_by("id")
        .first()
    )
    if role is None:
        return "", "Progressive Insurance Agent"
    return role.code, "Progressive Insurance Agent"


def _hand_brief(client_name, steps, portal_name, extra) -> str:
    titles = [step.get("title") or "Agent" for step in (steps or [])]
    while len(titles) < 4:
        titles.append("Agent")
    return (
        f"{client_name}. {titles[0]}, {titles[1]}, and {titles[2]} checked the file. "
        f"{titles[3]} handed it to the {portal_name}. {extra}"
    )


def _steps(lead, problems):
    drivers = (1 if (lead.client_name or "").strip() or (lead.dl_number or "").strip() else 0)
    drivers += lead.additional_drivers.count()
    vehicles = (1 if (lead.vin or "").strip() or (lead.vehicle_make or "").strip() else 0)
    vehicles += lead.additional_vehicles.count()
    intake_missing = []
    if not (lead.client_name or "").strip():
        intake_missing.append("name")
    if not (lead.phone or "").strip():
        intake_missing.append("phone")
    data_blocks = []
    if not lead.date_of_birth:
        data_blocks.append("Date of birth is missing.")
    if drivers < 1 or vehicles < 1:
        data_blocks.append("The file needs one driver and one vehicle.")
    if drivers > 1 or vehicles > 1:
        data_blocks.append(
            f"This file has {drivers} drivers and {vehicles} vehicles. The runner enters only one of each."
        )
    if (lead.vehicle_ownership or "") == "financed":
        data_blocks.append("The car is financed and this quote has no lienholder name.")
    clean_problems = [" ".join(str(item).split())[:180] for item in problems if str(item).strip()]
    if clean_problems:
        data_blocks.extend(clean_problems[:3])
    if (lead.dl_number or "").strip():
        document_note = "License number is on the file."
    else:
        document_note = "License number is not on the file. The portal can still start."
    intake_ok = not intake_missing
    data_ok = not data_blocks
    earlier_ok = intake_ok and data_ok
    notes = {
        "personal_auto_intake_agent": (
            "Name and phone are on the file."
            if intake_ok
            else "Missing " + " and ".join(intake_missing) + "."
        ),
        "personal_auto_data_collection_agent": (
            "One driver and one vehicle are on the file."
            if data_ok
            else " ".join(data_blocks)
        ),
        "personal_auto_document_checker": document_note,
        "personal_auto_quote_preparation_agent": (
            "Handing the file to the portal."
            if earlier_ok
            else "The portal stays closed until this file is ready."
        ),
    }
    ok = {
        "personal_auto_intake_agent": intake_ok,
        "personal_auto_data_collection_agent": data_ok,
        "personal_auto_document_checker": True,
        "personal_auto_quote_preparation_agent": earlier_ok,
    }
    return [
        {"code": code, "title": title, "ok": ok[code], "note": notes[code]}
        for code, title in _ROLES
    ]
