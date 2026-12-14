"""Lookup, intake draft, and staff handoff for one phone call.

The voice agent matches a caller by phone and name. A new caller becomes a client profile.
The inquiry shows up as a notification. It never opens a finished service or binds a policy.
"""

from __future__ import annotations

from datetime import date, datetime

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from .agent_portal_models import AgentTask
from .models import (
    Client,
    ClientIntake,
    ClientNote,
    DailyPaymentTransaction,
    InsurancePolicyDriver,
    Notification,
    Organization,
    OrganizationMembership,
    Vehicle,
)
from .push_notifications import send_push
from .voice_models import PhoneCall

class VoiceDeskError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


_DROPPED = {"ssn", "social_security", "social", "card_number", "cvv", "payment", "password"}
_TEXT_FIELDS = {
    "first_name": 100,
    "last_name": 100,
    "middle_name": 100,
    "email": 200,
    "phone_number": 20,
    "driver_license": 50,
    "vin": 50,
    "plate_number": 50,
    "plate_to_transfer": 50,
    "make": 100,
    "model": 100,
    "building_no": 20,
    "street_address": 200,
    "apartment": 50,
    "city": 100,
    "state": 2,
    "zip_code": 10,
    "county": 100,
    "insurance_company": 150,
    "insurance_policy_number": 100,
    "coverage": 20,
    "coverage_type": 20,
    "insurance_type": 40,
}
_DATE_FIELDS = ("dob", "insurance_effective_date")
_QUEUE_FOR = {
    PhoneCall.Intent.REGISTRATION: "dmv",
    PhoneCall.Intent.PLATE_TRANSFER: "dmv",
    PhoneCall.Intent.INSURANCE: "insurance",
}
_SERVICES = {
    "registration": ("plates", PhoneCall.Intent.REGISTRATION, "registration"),
    "new_registration": ("plates", PhoneCall.Intent.REGISTRATION, "new_registration"),
    "title": ("plates", PhoneCall.Intent.REGISTRATION, "title"),
    "duplicate_title": ("plates", PhoneCall.Intent.REGISTRATION, "duplicate_title"),
    "new_plates": ("plates", PhoneCall.Intent.REGISTRATION, "new_plates"),
    "duplicate_plates": ("plates", PhoneCall.Intent.REGISTRATION, "duplicate_plates"),
    "surrender_plates": ("plates", PhoneCall.Intent.REGISTRATION, "surrender_plates"),
    "plates": ("plates", PhoneCall.Intent.REGISTRATION, "plates"),
    "plate_transfer": ("plates", PhoneCall.Intent.PLATE_TRANSFER, "plate_transfer"),
    "transfer_plates": ("plates", PhoneCall.Intent.PLATE_TRANSFER, "plate_transfer"),
    "insurance": ("insurance", PhoneCall.Intent.INSURANCE, "insurance"),
    "quote": ("insurance", PhoneCall.Intent.INSURANCE, "quote"),
    "insurance_quote": ("insurance", PhoneCall.Intent.INSURANCE, "quote"),
    "auto": ("insurance", PhoneCall.Intent.INSURANCE, "auto"),
    "motorcycle": ("insurance", PhoneCall.Intent.INSURANCE, "motorcycle"),
    "commercial_auto": ("insurance", PhoneCall.Intent.INSURANCE, "commercial_auto"),
    "general_liability": ("insurance", PhoneCall.Intent.INSURANCE, "general_liability"),
    "business": ("insurance", PhoneCall.Intent.INSURANCE, "business"),
    "business_insurance": ("insurance", PhoneCall.Intent.INSURANCE, "business"),
    "home": ("insurance", PhoneCall.Intent.INSURANCE, "home"),
    "homeowners": ("insurance", PhoneCall.Intent.INSURANCE, "home"),
    "renewal": ("insurance", PhoneCall.Intent.INSURANCE, "renewal"),
    "policy": ("insurance", PhoneCall.Intent.INSURANCE, "policy"),
    "life": ("declined", PhoneCall.Intent.OTHER, "life"),
    "life_insurance": ("declined", PhoneCall.Intent.OTHER, "life"),
    "billing": ("hamza", PhoneCall.Intent.OTHER, "payment_due"),
    "payment": ("hamza", PhoneCall.Intent.OTHER, "payment_due"),
    "payment_due": ("hamza", PhoneCall.Intent.OTHER, "payment_due"),
    "monthly_payment": ("hamza", PhoneCall.Intent.OTHER, "monthly_payment"),
    "endorsement": ("hamza", PhoneCall.Intent.OTHER, "endorsement"),
    "add_vehicle": ("hamza", PhoneCall.Intent.OTHER, "add_vehicle"),
    "add_driver": ("hamza", PhoneCall.Intent.OTHER, "add_driver"),
    "remove_driver": ("hamza", PhoneCall.Intent.OTHER, "remove_driver"),
    "remove_vehicle": ("hamza", PhoneCall.Intent.OTHER, "remove_vehicle"),
    "replace_vehicle": ("hamza", PhoneCall.Intent.OTHER, "replace_vehicle"),
    "address_change": ("hamza", PhoneCall.Intent.OTHER, "address_change"),
    "coverage_change": ("hamza", PhoneCall.Intent.OTHER, "coverage_change"),
    "other": ("owner", PhoneCall.Intent.OTHER, "other"),
}
_SERVICE_LABELS = {
    "registration": "a new registration",
    "new_registration": "a new registration",
    "title": "a title",
    "duplicate_title": "a duplicate title",
    "new_plates": "new plates",
    "duplicate_plates": "duplicate plates",
    "surrender_plates": "surrendered plates",
    "plates": "plates",
    "plate_transfer": "a plate transfer",
    "insurance": "insurance",
    "quote": "an insurance quote",
    "auto": "auto insurance",
    "motorcycle": "motorcycle insurance",
    "commercial_auto": "commercial auto insurance",
    "general_liability": "general liability insurance",
    "business": "business insurance",
    "home": "home insurance",
    "renewal": "a policy renewal",
    "policy": "policy details",
    "life": "life insurance",
    "payment_due": "the payment due",
    "monthly_payment": "the monthly payment",
    "endorsement": "an endorsement",
    "add_vehicle": "an endorsement to add a vehicle",
    "add_driver": "an endorsement to add a driver",
    "remove_driver": "an endorsement to remove a driver",
    "remove_vehicle": "an endorsement to remove a vehicle",
    "replace_vehicle": "an endorsement to replace a vehicle",
    "address_change": "an endorsement to change the address",
    "coverage_change": "an endorsement to change the coverage",
    "other": "help",
}
_PLATES_ADDRESS = "800 Yonkers Ave, Yonkers, NY"
_INSURANCE_ADDRESS = "787 Yonkers Ave, Yonkers, NY"
_QUOTE_PIPELINE = {
    "quote": "",
    "auto": "auto_personal",
    "motorcycle": "motor_cycle",
    "commercial_auto": "commercial_auto",
    "general_liability": "general_liability",
    "business": "business_owners_policy",
    "home": "home_owners",
}


def phone_digits(value: str) -> str:
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) > 10:
        digits = digits[-10:]
    return digits


def voice_organization() -> Organization:
    """The office this call belongs to. Never refuse a call only because several offices exist."""
    raw = str(getattr(settings, "VOICE_ORGANIZATION_ID", "") or "").strip()
    if raw:
        try:
            org_id = int(raw)
        except ValueError as exc:
            raise VoiceDeskError("VOICE_ORGANIZATION_ID must be a number.") from exc
        org = Organization.objects.filter(pk=org_id).first()
        if org is None:
            raise VoiceDeskError("VOICE_ORGANIZATION_ID does not match an office.")
        return org
    from django.db.models import Count

    rows = Organization.objects.filter(is_active=True).annotate(client_count=Count("clients"))
    xpress = rows.filter(name__icontains="xpress").order_by("-client_count", "id").first()
    if xpress is not None:
        return xpress
    org = rows.order_by("-client_count", "id").first() or Organization.objects.order_by("id").first()
    if org is None:
        raise VoiceDeskError("No office is on this server.")
    return org


def start_call(caller_number: str, zoom_call_id: str = "") -> tuple[PhoneCall, bool]:
    org = voice_organization()
    zoom_id = (zoom_call_id or "").strip()[:128]
    if zoom_id:
        existing = PhoneCall.objects.filter(organization=org, zoom_call_id=zoom_id).first()
        if existing is not None:
            return existing, False
    digits = phone_digits(caller_number)
    call = PhoneCall.objects.create(
        organization=org,
        zoom_call_id=zoom_id,
        caller_number=(caller_number or "").strip()[:40],
        caller_digits=digits if len(digits) == 10 else "",
    )
    return call, True


def lookup_call(call: PhoneCall, caller_number: str = "") -> PhoneCall:
    if caller_number:
        digits = phone_digits(caller_number)
        call.caller_number = caller_number.strip()[:40]
        call.caller_digits = digits if len(digits) == 10 else ""
        call.client = None
        call.save(update_fields=["caller_number", "caller_digits", "client", "updated_at"])
    return call


def clients_for_digits(organization, digits: str) -> list[Client]:
    if len(digits) != 10:
        return []
    tail = digits[-4:]
    found = []
    qs = Client.objects.filter(organization=organization, phone_number__contains=tail).only(
        "id", "first_name", "last_name", "phone_number"
    )
    for client in qs.iterator():
        if phone_digits(client.phone_number) == digits:
            found.append(client)
    found.sort(key=lambda row: row.id)
    return found


def save_call(call: PhoneCall, intent: str, summary: str, fields: dict) -> dict:
    office, stored_intent, service = classify_service(intent)
    if not isinstance(fields, dict):
        raise VoiceDeskError("fields must be an object.")
    cleaned = _clean_fields(fields)
    merged = dict(call.collected or {})
    merged.update(cleaned)
    merged["office"] = office
    merged["service"] = service
    call.collected = merged
    call.intent = stored_intent
    if summary:
        call.summary = str(summary).strip()[:4000]
    if office == "declined":
        if not call.summary:
            call.summary = "Asked about life insurance. Xpress Insurance Solutions does not write life insurance."
    if call.outcome != PhoneCall.Outcome.HANDED_OFF:
        call.outcome = PhoneCall.Outcome.SAVED
    call.save(update_fields=["collected", "intent", "summary", "outcome", "updated_at"])

    profile = _ensure_profile(call, force=False)
    note_id = _upsert_note(call)
    intake_id = _maybe_intake(call)
    _notify_inquiry(call, created=profile == "created")
    quote_lead = _upsert_quote_lead(call, profile)
    payload = {
        "call_id": call.id,
        "intent": call.intent,
        "service": service,
        "client_id": call.client_id,
        "profile_created": profile == "created",
        "intake_id": intake_id,
        "note_id": note_id,
        "missing": missing_fields(call),
        "service_record_created": False,
        "office": _office_card(call),
        "prices": "Do not give a price, a fee, a premium, a quote, or an estimate.",
        "quote_lead_id": quote_lead.id if quote_lead is not None else None,
    }
    link = payload["office"].get("intake_url") or ""
    payload["intake_url"] = link
    if office == "declined":
        payload["accepted"] = False
        payload["say"] = (
            "Xpress Insurance Solutions does not write life insurance. "
            "I can help with auto, motorcycle, commercial auto, general liability, or business insurance."
        )
    elif service in _QUOTE_PIPELINE and quote_lead is not None:
        still = payload["missing"]
        if still:
            payload["say"] = _next_quote_question(still[0])
        else:
            payload["say"] = "Someone from the office will call back with the figures."
            if link:
                payload["say"] += f" You can also finish the papers here: {link}."
    elif profile == "created" and link:
        payload["say"] = (
            f"The profile is open. Read this link to the caller so they can finish it: {link}. "
            "The office will call back with the cost."
        )
    return payload


def _next_quote_question(missing: str) -> str:
    questions = {
        "city": "What city is the vehicle kept in?",
        "vehicle": "What is the year, make, and model, or the VIN?",
        "coverage": "Do you want liability only, or full coverage?",
        "driver_license": "What is the driver license number?",
        "first_name": "What is your first and last name?",
        "last_name": "What is your first and last name?",
    }
    return questions.get(missing, "What else should I add to the quote?")


def _upsert_quote_lead(call: PhoneCall, profile: str):
    """Open one quote-pipeline lead for this call, then fill it as the caller continues."""
    from .insurance_quote_crm import sync_quote_lead_to_crm
    from .insurance_quote_distribution import auto_distribute_lead
    from .insurance_quote_pipeline_models import InsuranceQuoteLead
    from .realtime import publish_org_quote_event

    data = call.collected or {}
    service = data.get("service") or ""
    if service not in _QUOTE_PIPELINE:
        return None
    first, last = _stored_name(call)
    phone = str(data.get("asked_about_number") or data.get("phone_number") or call.caller_number or call.caller_digits or "")[:30]
    if not (first and last and phone):
        return None
    lead = None
    if data.get("quote_lead_id"):
        lead = InsuranceQuoteLead.objects.filter(pk=data["quote_lead_id"], organization=call.organization).first()
    opened = lead is None
    if lead is None:
        lead = InsuranceQuoteLead(
            organization=call.organization,
            client_name=f"{first} {last}"[:200],
            phone=phone,
            stage=InsuranceQuoteLead.Stage.ASSIGNED,
            assignment_mode=InsuranceQuoteLead.AssignmentMode.UNASSIGNED,
            heard_about=(
                InsuranceQuoteLead.HeardAbout.EXISTING_CLIENT
                if profile == "existing"
                else InsuranceQuoteLead.HeardAbout.OTHER
            ),
            state=(data.get("state") or "NY")[:2],
        )
    lead.client_name = f"{first} {last}"[:200]
    lead.phone = phone
    if data.get("email"):
        lead.email = str(data["email"])[:254]
    kind = (data.get("insurance_type") or _QUOTE_PIPELINE.get(service) or "").strip()
    if kind:
        lead.insurance_type = kind[:40]
    if data.get("make"):
        lead.vehicle_make = str(data["make"])[:80]
    if data.get("model"):
        lead.vehicle_model = str(data["model"])[:80]
    if data.get("year"):
        lead.vehicle_year = str(data["year"])[:4]
    if data.get("vin"):
        lead.vin = str(data["vin"])[:32]
    if data.get("driver_license"):
        lead.dl_number = str(data["driver_license"])[:40]
    if data.get("city"):
        lead.city = str(data["city"])[:100]
    if data.get("street_address"):
        lead.street_address = str(data["street_address"])[:200]
    if data.get("zip_code"):
        lead.zip_code = str(data["zip_code"])[:10]
    if data.get("state"):
        lead.state = str(data["state"])[:2]
    coverage = (data.get("coverage_type") or data.get("coverage") or "").strip().lower()
    if coverage in {"liability", "full"}:
        lead.coverage_type = coverage
    if data.get("dob"):
        try:
            lead.date_of_birth = datetime.strptime(str(data["dob"])[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    note = (call.summary or "").strip()
    if note and note not in (lead.notes or ""):
        lead.notes = f"{lead.notes}\n{note}".strip()[:4000]
    from django.db import transaction
    from .quote_automation_policy import stage_auto_quote

    with transaction.atomic():
        lead.save()
        stage_auto_quote(lead)
    if opened:
        auto_distribute_lead(lead)
        lead.refresh_from_db()
    sync_quote_lead_to_crm(lead)
    publish_org_quote_event(
        call.organization_id,
        "quote_pipeline.changed",
        {"lead_id": lead.id, "stage": lead.stage, "assigned_to_id": lead.assigned_to_id, "reason": "phone"},
    )
    collected = dict(call.collected or {})
    collected["quote_lead_id"] = lead.id
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])
    return lead


def handoff_call(call: PhoneCall, reason: str = "") -> dict:
    if call.task_id:
        call.task.refresh_from_db()
        return _handoff_payload(call)

    assignee = _assignee(call)
    if assignee is None:
        raise VoiceDeskError("No staff member is available to take this call.", status=409)

    queue = _queue_for_call(call)
    number = _queue_number(queue)
    title = _task_title(call)
    description = _task_body(call, reason)
    task = AgentTask.objects.create(
        organization=call.organization,
        assigned_to=assignee,
        title=title[:200],
        description=description,
        due_date=timezone.localdate(),
    )
    call.task = task
    call.handoff_queue = queue
    call.transfer_number = number
    call.outcome = PhoneCall.Outcome.HANDED_OFF
    if reason and not call.summary:
        call.summary = str(reason).strip()[:4000]
    call.save(update_fields=["task", "handoff_queue", "transfer_number", "outcome", "summary", "updated_at"])
    created = _ensure_profile(call, force=True) == "created"
    if call.client_id:
        _notify_inquiry(call, created=created)
    return _handoff_payload(call)


def finish_call(platform_call_id: str, caller_number: str, transcript: str = "", turns: list | None = None) -> dict:
    """When the agent is done, the caller has a client profile."""
    org = voice_organization()
    token = (platform_call_id or "").strip()[:128]
    call = PhoneCall.objects.filter(organization=org, zoom_call_id=token).first() if token else None
    if call is None:
        call, _created = start_call(caller_number, token)
    first, last = _stored_name(call)
    if not (first and last):
        first, last = name_from_speech(transcript, turns)
    intent = call.intent if call.intent != PhoneCall.Intent.UNKNOWN else intent_from_speech(transcript, turns)
    if not intent or intent == PhoneCall.Intent.UNKNOWN:
        intent = PhoneCall.Intent.OTHER
    fields = {}
    if first and last:
        fields["first_name"] = first
        fields["last_name"] = last
    payload = save_call(call, intent, call.summary or "Caller finished the phone call.", fields)
    call.refresh_from_db()
    if call.client_id is None:
        created = _ensure_profile(call, force=True) == "created"
        _notify_inquiry(call, created=created)
        payload["client_id"] = call.client_id
        payload["profile_created"] = created
    return payload


def match_payload(call: PhoneCall) -> dict:
    """Do not open a file from the caller id. The name and the number come first."""
    ask = (
        "Ask for their first and last name and wait. "
        "Then ask if the number they are calling from is the phone number on file for that name. "
        "Do not search before both answers. "
        "Then call find_client with the name and the number they confirmed. "
        "Any one of those details is enough to find a file. "
        "If several people come back, read the list once and ask which person, then call find_client with that client_id. "
        "After they confirm the person, call client_file, then save_call with the service. "
        "If the first detail misses, ask for a plate, a policy number, a VIN, or a driver license and search again."
    )
    return {
        "call_id": call.id,
        "caller_digits": call.caller_digits,
        "match": "ask" if len(call.caller_digits) == 10 else "none",
        "client": None,
        "candidates": [],
        "ask": ask,
    }


def find_client(
    call: PhoneCall,
    phone: str = "",
    first_name: str = "",
    last_name: str = "",
    plate_number: str = "",
    vin: str = "",
    driver_license: str = "",
    policy_number: str = "",
    email: str = "",
    client_id: str = "",
) -> dict:
    """Any one detail can find a file. The number they called from stays on the call."""
    if str(client_id or "").strip().isdigit():
        return _choose_listed_client(call, int(client_id))
    digits = phone_digits(phone)
    first = (first_name or "").strip()
    last = (last_name or "").strip()
    if first and not last and " " in first:
        parts = first.split()
        first, last = parts[0], parts[-1]
    plate = (plate_number or "").strip()
    vin = (vin or "").strip()
    license_number = (driver_license or "").strip()
    policy_number = (policy_number or "").strip()
    email = (email or "").strip()
    has_other = bool(first or last or plate or vin or license_number or policy_number or email)
    if digits and len(digits) != 10 and not has_other:
        return {
            "call_id": call.id,
            "match": "none",
            "say": "What is the full phone number?",
        }
    if not (len(digits) == 10 or has_other):
        return {
            "call_id": call.id,
            "match": "ask",
            "say": "What is the name, phone number, plate, policy number, VIN, or driver license?",
        }
    rows = _subject_clients(
        call.organization, digits, first, last, plate, vin, license_number, policy_number, email
    )
    collected = dict(call.collected or {})
    if len(digits) == 10:
        collected["asked_about_number"] = digits
    if plate:
        collected["asked_about_plate"] = plate[:50]
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])
    if len(rows) == 1:
        client = rows[0]
        call.client = client
        call.save(update_fields=["client", "updated_at"])
        return {
            "call_id": call.id,
            "match": "one",
            "client_id": client.id,
            "client": _public_client(client),
            "candidates": [_candidate_public(client)],
            "say": f"I found {_candidate_line(client)}. Is that the right person?",
        }
    if len(rows) > 1:
        shown = rows[:8]
        listing = " ".join(f"{index}. {_candidate_line(row)}" for index, row in enumerate(shown, start=1))
        return {
            "call_id": call.id,
            "match": "many",
            "client": None,
            "candidates": [_candidate_public(row) for row in shown],
            "say": f"I found more than one file. Which person is it? {listing}",
        }
    return {
        "call_id": call.id,
        "match": "none",
        "client": None,
        "candidates": [],
        "say": "I did not find a file with that. What is a plate, a policy number, a VIN, or a driver license I can try?",
    }


def _subject_clients(
    organization,
    digits: str,
    first: str,
    last: str,
    plate: str,
    vin: str = "",
    driver_license: str = "",
    policy_number: str = "",
    email: str = "",
) -> list[Client]:
    """A hit on any one detail is enough. The phone does not have to match the name."""
    from django.db.models import Q

    found: dict[int, Client] = {}

    def add(rows) -> None:
        for row in rows:
            if (row.first_name or "").strip().lower() == "caller":
                continue
            found[row.id] = row

    if len(digits) == 10:
        add(clients_for_digits(organization, digits))
    named = Client.objects.filter(organization=organization)
    if first and last:
        add(named.filter(first_name__iexact=first, last_name__iexact=last))
    elif last:
        add(named.filter(last_name__iexact=last))
    elif first:
        add(named.filter(first_name__iexact=first))
    if email:
        add(named.filter(email__iexact=email))
    if driver_license:
        add(named.filter(driver_license__iexact=driver_license))
        add(
            Client.objects.filter(
                organization=organization,
                insurance_policies__policy_drivers__license_number__iexact=driver_license,
            ).distinct()
        )
    if plate:
        add(
            Client.objects.filter(organization=organization, vehicles__plate_number__iexact=plate).distinct()
        )
        add(
            Client.objects.filter(
                organization=organization,
                insurance_policies__policy_vehicles__plate_number__iexact=plate,
            ).distinct()
        )
    if vin:
        add(Client.objects.filter(organization=organization).filter(Q(vehicles__vin__iexact=vin) | Q(insurance_policies__vin__iexact=vin)).distinct())
    if policy_number:
        add(
            Client.objects.filter(
                organization=organization,
                insurance_policies__policy_number__iexact=policy_number,
            ).distinct()
        )
    return [found[row_id] for row_id in sorted(found)]


def _candidate_public(client: Client) -> dict:
    plate = client.vehicles.exclude(plate_number="").values_list("plate_number", flat=True).first() or ""
    policy = client.insurance_policies.values_list("policy_number", flat=True).first() or ""
    tail = phone_digits(client.phone_number)[-4:]
    return {
        "id": client.id,
        "first_name": client.first_name,
        "last_name": client.last_name,
        "hint": plate or policy or (f"phone ending {tail}" if tail else ""),
    }


def _candidate_line(client: Client) -> str:
    card = _candidate_public(client)
    hint = f", {card['hint']}" if card["hint"] else ""
    return f"{card['first_name']} {card['last_name']}{hint}"


def _choose_listed_client(call: PhoneCall, client_id: int) -> dict:
    client = Client.objects.filter(pk=client_id, organization=call.organization).first()
    if client is None or (client.first_name or "").strip().lower() == "caller":
        return {
            "call_id": call.id,
            "match": "none",
            "say": "I do not have that choice. Which person on the list should I open?",
        }
    _link_client(call, client, "existing")
    if not (call.summary or "").strip():
        call.summary = "Caller selected this file."
        call.save(update_fields=["summary", "updated_at"])
    _upsert_note(call)
    _notify_inquiry(call, created=False)
    return {
        "call_id": call.id,
        "match": "one",
        "client_id": client.id,
        "client": _public_client(client),
        "say": f"I have the file for {client.first_name} {client.last_name}.",
    }


def missing_fields(call: PhoneCall) -> list[str]:
    data = call.collected or {}
    missing = []
    if not call.client_id:
        if not data.get("first_name"):
            missing.append("first_name")
        if not data.get("last_name"):
            missing.append("last_name")
    if call.intent == PhoneCall.Intent.PLATE_TRANSFER:
        if not data.get("plate_to_transfer"):
            missing.append("plate_to_transfer")
        if not data.get("vin"):
            missing.append("vin")
    elif call.intent == PhoneCall.Intent.REGISTRATION:
        if not data.get("vin") and not data.get("plate_number"):
            missing.append("vin")
    elif (data.get("service") or "") in _QUOTE_PIPELINE:
        if not data.get("city"):
            missing.append("city")
        if not (data.get("vin") or (data.get("year") and data.get("make"))):
            missing.append("vehicle")
        coverage = (data.get("coverage_type") or data.get("coverage") or "").strip().lower()
        if coverage not in {"liability", "full"}:
            missing.append("coverage")
        if not data.get("driver_license"):
            missing.append("driver_license")
    elif call.intent == PhoneCall.Intent.INSURANCE:
        has_vehicle = bool(data.get("vin") or (data.get("year") and data.get("make")))
        if not has_vehicle:
            missing.append("vehicle")
    return missing


def _same_name(client: Client, first: str, last: str) -> bool:
    return (client.first_name or "").strip().lower() == first.strip().lower() and (
        client.last_name or ""
    ).strip().lower() == last.strip().lower()


def _ensure_profile(call: PhoneCall, force: bool = False) -> str:
    """Attach the caller to a client. A finished call always gets a profile."""
    data = call.collected or {}
    first = (data.get("first_name") or "").strip()
    last = (data.get("last_name") or "").strip()
    if first and last and call.client_id and _same_name(call.client, first, last):
        return "existing"
    rows = clients_for_digits(call.organization, call.caller_digits) if len(call.caller_digits) == 10 else []
    if first and last:
        named = [row for row in rows if _same_name(row, first, last)]
        if len(named) == 1:
            return _link_client(call, named[0], "existing")
        if len(named) > 1:
            return ""
        if len(rows) == 1 and _is_phone_placeholder(rows[0], call):
            return _rename_placeholder(call, rows[0], first, last)
        same_name = [
            row
            for row in Client.objects.filter(
                organization=call.organization,
                first_name__iexact=first,
                last_name__iexact=last,
            )
            if (row.first_name or "").strip().lower() != "caller"
        ]
        if len(same_name) == 1:
            return _link_client(call, same_name[0], "existing")
        if len(same_name) > 1:
            return ""
        return _create_client(call, first, last)
    if call.client_id:
        return "existing"
    if force:
        phone = (call.caller_digits or call.caller_number or "Unknown")[:100]
        return _create_client(call, "Caller", phone)
    return ""


def _is_phone_placeholder(client: Client, call: PhoneCall) -> bool:
    if (client.first_name or "").strip().lower() != "caller":
        return False
    last = (client.last_name or "").strip()
    return last in {(call.caller_digits or ""), (call.caller_number or "")[:100]}


def _rename_placeholder(call: PhoneCall, client: Client, first: str, last: str) -> str:
    client.first_name = first[:100]
    client.last_name = last[:100]
    client.save(update_fields=["first_name", "last_name"])
    return _link_client(call, client, "existing")


def _link_client(call: PhoneCall, client: Client, status: str) -> str:
    if call.client_id != client.id:
        call.client = client
        call.save(update_fields=["client", "updated_at"])
    return status


def _create_client(call: PhoneCall, first: str, last: str) -> str:
    data = call.collected or {}
    phone = (call.caller_number or call.caller_digits or "")[:20]
    client = Client.objects.create(
        organization=call.organization,
        first_name=first[:100],
        last_name=last[:100],
        middle_name=(data.get("middle_name") or "")[:100],
        phone_number=phone,
        email=data.get("email") or None,
        source="other",
        driver_license=(data.get("driver_license") or "")[:50],
        dob=_date_or_none(data.get("dob")),
        building_no=(data.get("building_no") or "")[:20],
        street_address=(data.get("street_address") or "")[:200],
        apartment=(data.get("apartment") or "")[:50],
        city=(data.get("city") or "")[:100],
        state=((data.get("state") or "NY")[:2] or "NY"),
        zip_code=(data.get("zip_code") or "")[:10],
    )
    call.client = client
    call.save(update_fields=["client", "updated_at"])
    return "created"


def _notify_inquiry(call: PhoneCall, created: bool) -> None:
    if call.client_id is None:
        return
    kind, title = _inquiry_label(call)
    stamp = f"{call.client_id}:{kind}:{(call.collected or {}).get('service') or ''}"
    if (call.collected or {}).get("notified_inquiry") == stamp:
        return
    person = f"{call.client.first_name} {call.client.last_name}".strip()
    service = (call.collected or {}).get("service") or call.intent
    label = _SERVICE_LABELS.get(service, service.replace("_", " "))
    office_name = _office_card(call)["name"]
    if created:
        message = f"{person} is a new caller and needs {label}. Process this for {office_name}."
    else:
        message = f"{person} is requesting {label}. Process this for {office_name}."
    bells, email_to = _alert_lists(call)
    url = reverse("client-detail", args=[call.client_id])
    for membership in bells:
        Notification.objects.create(
            user=membership.user,
            organization=call.organization,
            client=call.client,
            event_type="phone_inquiry",
            level=Notification.Level.INFO,
            title=title,
            message=message,
            action_url=url,
            data={"call_id": call.id, "kind": kind, "intent": call.intent, "service": service, "office": (call.collected or {}).get("office") or ""},
        )
    send_push(
        [membership.user_id for membership in bells],
        organization_id=call.organization_id,
        title=title,
        body=message,
        data={"type": "phone_inquiry", "client_id": call.client_id, "call_id": call.id},
    )
    _email_inquiry(email_to, title, message, url)
    collected = dict(call.collected or {})
    collected["notified_inquiry"] = stamp
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])


def _email_inquiry(recipients, title: str, message: str, path: str) -> None:
    from django.core.mail import EmailMessage

    addresses = []
    for membership in recipients:
        email = (getattr(membership.user, "email", "") or "").strip()
        if email and email not in addresses:
            addresses.append(email)
    if not addresses:
        return
    base = str(getattr(settings, "SEO_SITE_URL", "https://www.regimanager.com")).rstrip("/")
    link = path if str(path).startswith("http") else f"{base}{path}"
    EmailMessage(subject=f"Regi: {title}", body=f"{message}\n\n{link}", to=addresses).send(fail_silently=True)


def _inquiry_label(call: PhoneCall) -> tuple[str, str]:
    office = (call.collected or {}).get("office") or ""
    if office == "plates":
        return "dmv", "Xpress Plates"
    if office == "insurance":
        return "insurance", "Xpress Insurance"
    if office == "hamza":
        return "hamza", "Xpress Insurance"
    if office == "declined":
        return "life", "Life insurance"
    if call.intent == PhoneCall.Intent.INSURANCE:
        return "insurance", "Xpress Insurance"
    if call.intent in {PhoneCall.Intent.REGISTRATION, PhoneCall.Intent.PLATE_TRANSFER}:
        return "dmv", "Xpress Plates"
    return "inquiry", "Xpress Business Group"


def _alert_lists(call: PhoneCall) -> tuple[list, list]:
    """Owners see every bell. Email goes only to the desk that handles the service."""
    qs = OrganizationMembership.objects.filter(organization=call.organization, is_active=True).select_related("user")
    owners = list(qs.filter(role=OrganizationMembership.Role.OWNER))
    kind, _title = _inquiry_label(call)
    agents = []
    if kind == "dmv":
        agents = list(qs.filter(can_use_psb_portal=True).exclude(role=OrganizationMembership.Role.OWNER))
    elif kind in {"insurance", "hamza", "life"}:
        agents = list(qs.filter(can_deal_with_insurance=True).exclude(role=OrganizationMembership.Role.OWNER))
    bells = []
    seen = set()
    for membership in owners + agents:
        if membership.user_id in seen:
            continue
        seen.add(membership.user_id)
        bells.append(membership)
    return bells, agents


def _stored_name(call: PhoneCall) -> tuple[str, str]:
    data = call.collected or {}
    return (data.get("first_name") or "").strip(), (data.get("last_name") or "").strip()


_NOT_A_NAME = {
    "registration",
    "register",
    "insurance",
    "transfer",
    "plate",
    "plates",
    "title",
    "dmv",
    "yes",
    "no",
    "yeah",
    "yep",
    "hello",
    "hi",
    "okay",
    "ok",
    "honda",
    "toyota",
    "ford",
    "nissan",
    "please",
    "thanks",
    "thank",
    "you",
}


def name_from_speech(transcript: str = "", turns: list | None = None) -> tuple[str, str]:
    spoken = _speech_turns(transcript, turns)
    for index, (role, text) in enumerate(spoken):
        if role == "agent" and "name" in text.lower() and index + 1 < len(spoken) and spoken[index + 1][0] == "user":
            found = _spoken_person_name(spoken[index + 1][1])
            if found[0]:
                return found
    for role, text in spoken:
        if role != "user":
            continue
        found = _spoken_person_name(text)
        if found[0]:
            return found
    return "", ""


def intent_from_speech(transcript: str = "", turns: list | None = None) -> str:
    found = ""
    for role, text in _speech_turns(transcript, turns):
        if role != "user":
            continue
        low = text.lower()
        if "life insurance" in low or "life policy" in low:
            found = "life_insurance"
        elif any(phrase in low for phrase in ("payment due", "monthly payment", "how much do i owe", "balance due")):
            found = "payment_due"
        elif "add a driver" in low or "add driver" in low:
            found = "add_driver"
        elif "add a vehicle" in low or "add vehicle" in low:
            found = "add_vehicle"
        elif "endorsement" in low:
            found = "endorsement"
        elif "plate transfer" in low or ("transfer" in low and "plate" in low):
            found = "plate_transfer"
        elif "surrender" in low:
            found = "surrender_plates"
        elif "duplicate title" in low:
            found = "duplicate_title"
        elif "duplicate plate" in low:
            found = "duplicate_plates"
        elif "new plate" in low:
            found = "new_plates"
        elif "title" in low:
            found = "title"
        elif "insurance" in low or "quote" in low:
            found = "insurance"
        elif any(word in low for word in ("registration", "register", "dmv")):
            found = "registration"
    return found


def _speech_turns(transcript: str, turns: list | None) -> list[tuple[str, str]]:
    spoken = []
    if isinstance(turns, list):
        for row in turns:
            if not isinstance(row, dict):
                continue
            role = str(row.get("role") or "").strip().lower()
            content = str(row.get("content") or "").strip()
            if role in {"agent", "user"} and content:
                spoken.append((role, content))
    if spoken:
        return spoken
    for line in (transcript or "").splitlines():
        text = line.strip()
        lower = text.lower()
        if lower.startswith("agent:"):
            spoken.append(("agent", text.split(":", 1)[1].strip()))
        elif lower.startswith("user:"):
            spoken.append(("user", text.split(":", 1)[1].strip()))
    return spoken


def _spoken_person_name(text: str) -> tuple[str, str]:
    raw = text.strip()
    lower = raw.lower()
    for marker in ("my name is ", "this is ", "i am ", "i'm "):
        if marker in lower:
            raw = raw[lower.index(marker) + len(marker) :]
            break
    words = []
    for piece in raw.replace(",", " ").split():
        word = "".join(ch for ch in piece if ch.isalpha() or ch in "'-")
        if len(word) < 2 or word.lower() in _NOT_A_NAME:
            if words:
                break
            continue
        words.append(word[:100])
        if len(words) == 3:
            break
    if len(words) < 2:
        return "", ""
    return words[0], " ".join(words[1:])


def _public_client(client: Client | None) -> dict | None:
    if client is None:
        return None
    return {"id": client.id, "first_name": client.first_name, "last_name": client.last_name}


def _clean_fields(fields: dict) -> dict:
    cleaned = {}
    for key, raw in fields.items():
        name = str(key).strip()
        if name in _DROPPED:
            continue
        if name == "ssn_last_4":
            if not _four_digits(raw):
                continue
            cleaned[name] = "".join(ch for ch in str(raw) if ch.isdigit())[:4]
            continue
        if name == "year":
            year = _year(raw)
            if year is not None:
                cleaned["year"] = year
            continue
        if name in _DATE_FIELDS:
            parsed = _iso_date(raw)
            if parsed is not None:
                cleaned[name] = parsed
            continue
        if name not in _TEXT_FIELDS:
            continue
        text = " ".join(str(raw or "").split())
        if not text:
            continue
        if name == "state":
            text = text.upper()
        if name == "vin":
            text = text.upper()
        cleaned[name] = text[: _TEXT_FIELDS[name]]
    return cleaned


def _four_digits(raw) -> bool:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return len(digits) == 4


def _year(raw):
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) != 4:
        return None
    year = int(digits)
    if year < 1900 or year > date.today().year + 2:
        return None
    return year


def _iso_date(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def _upsert_note(call: PhoneCall) -> int | None:
    if call.client_id is None:
        return None
    content = _task_body(call, "")
    if call.note_id:
        ClientNote.objects.filter(pk=call.note_id, client_id=call.client_id).update(content=content)
        return call.note_id
    note = ClientNote.objects.create(client=call.client, created_by=None, content=content)
    call.note = note
    call.save(update_fields=["note", "updated_at"])
    return note.id


def _maybe_intake(call: PhoneCall) -> int | None:
    if call.client_id or call.intake_id:
        return call.intake_id
    if call.intent not in {PhoneCall.Intent.REGISTRATION, PhoneCall.Intent.PLATE_TRANSFER}:
        return None
    data = call.collected or {}
    if not data.get("first_name") or not data.get("last_name") or not data.get("vin"):
        return None
    intake = ClientIntake.objects.create(
        organization=call.organization,
        status=ClientIntake.Status.PENDING,
        first_name=data["first_name"],
        last_name=data["last_name"],
        middle_name=data.get("middle_name", ""),
        email=data.get("email") or None,
        phone_number=call.caller_number[:20],
        dob=_date_or_none(data.get("dob")),
        driver_license=data.get("driver_license", ""),
        ssn_last_4=data.get("ssn_last_4", ""),
        building_no=data.get("building_no", ""),
        street_address=data.get("street_address", ""),
        apartment=data.get("apartment", ""),
        city=data.get("city", ""),
        state=(data.get("state") or "NY")[:2],
        zip_code=data.get("zip_code", ""),
        county=data.get("county", ""),
        vin=data["vin"],
        year=data.get("year"),
        make=data.get("make", ""),
        model=data.get("model", ""),
        source="other",
        intake_note=f"Opened from phone call #{call.id}. Staff still review this before a service is created.",
        transaction_type="Plate Transfer" if call.intent == PhoneCall.Intent.PLATE_TRANSFER else "Registration",
        plate_to_transfer=data.get("plate_to_transfer", ""),
        insurance_company=data.get("insurance_company", ""),
        insurance_policy_number=data.get("insurance_policy_number", ""),
        insurance_effective_date=_date_or_none(data.get("insurance_effective_date")),
    )
    call.intake = intake
    call.save(update_fields=["intake", "updated_at"])
    return intake.id


def _date_or_none(value):
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError:
        return None


def _assignee(call: PhoneCall):
    qs = OrganizationMembership.objects.filter(organization=call.organization, is_active=True).select_related("user")
    office = (call.collected or {}).get("office") or ""
    if office in {"insurance", "hamza"} or call.intent == PhoneCall.Intent.INSURANCE:
        agent = qs.filter(can_deal_with_insurance=True).order_by("id").first()
        if agent is not None:
            return agent
    if office == "plates" or call.intent in {PhoneCall.Intent.REGISTRATION, PhoneCall.Intent.PLATE_TRANSFER}:
        agent = qs.filter(role=OrganizationMembership.Role.AGENT, can_use_psb_portal=True).order_by("id").first()
        if agent is not None:
            return agent
    return qs.filter(role=OrganizationMembership.Role.OWNER).order_by("id").first() or qs.order_by("id").first()


def _queue_for_call(call: PhoneCall) -> str:
    office = (call.collected or {}).get("office") or ""
    if office == "plates":
        return "dmv"
    if office == "hamza":
        return "hamza"
    if office == "insurance":
        return "insurance"
    return _QUEUE_FOR.get(call.intent, "owner")


def _queue_number(queue: str) -> str:
    setting = {
        "dmv": "VOICE_QUEUE_DMV",
        "insurance": "VOICE_QUEUE_INSURANCE",
        "owner": "VOICE_QUEUE_OWNER",
        "hamza": "VOICE_QUEUE_HAMZA",
    }[queue]
    number = str(getattr(settings, setting, "") or "").strip()[:40]
    if queue == "hamza" and not number:
        number = str(getattr(settings, "VOICE_QUEUE_INSURANCE", "") or "").strip()[:40]
    return number


def _person_name(membership) -> str:
    user = membership.user
    full = (user.get_full_name() or "").strip()
    return full or user.username


def _task_title(call: PhoneCall) -> str:
    data = call.collected or {}
    if call.client_id:
        who = f"{call.client.first_name} {call.client.last_name}".strip()
    else:
        who = f"{data.get('first_name', '')} {data.get('last_name', '')}".strip() or call.caller_digits or "unknown caller"
    label = call.get_intent_display()
    return f"Phone: {label} — {who}"


def _task_body(call: PhoneCall, reason: str) -> str:
    data = call.collected or {}
    lines = [
        f"Phone call #{call.id}.",
        f"Caller: {call.caller_number or call.caller_digits or 'unknown'}.",
        f"Intent: {call.get_intent_display()}.",
        f"Service: {(data.get('service') or call.intent).replace('_', ' ')}.",
    ]
    card = _office_card(call)
    lines.append(f"Office: {card['name']}.")
    lines.append(f"Address: {card['address']}.")
    if card.get("intake_url"):
        lines.append(f"Intake: {card['intake_url']}")
    if call.summary:
        lines.append(f"Summary: {call.summary}")
    if reason:
        lines.append(f"Handoff: {str(reason).strip()[:500]}")
    for key in (
        "first_name",
        "last_name",
        "vin",
        "plate_number",
        "plate_to_transfer",
        "year",
        "make",
        "model",
        "driver_license",
        "insurance_company",
        "insurance_policy_number",
    ):
        if data.get(key):
            lines.append(f"{key}: {data[key]}")
    lines.append("The phone agent did not create a service record, take a payment, or bind a policy.")
    return "\n".join(lines)[:8000]


def _handoff_payload(call: PhoneCall) -> dict:
    assignee = call.task.assigned_to
    number = call.transfer_number
    return {
        "call_id": call.id,
        "task_id": call.task_id,
        "queue": call.handoff_queue,
        "transfer": bool(number),
        "transfer_number": number,
        "assignee": _person_name(assignee),
        "missing": missing_fields(call),
        "service_record_created": False,
        "office": _office_card(call),
        "transfer_to": _office_card(call)["name"],
    }


def classify_service(raw: str) -> tuple[str, str, str]:
    key = (raw or "").strip().lower().replace("-", " ").replace(" ", "_")
    found = _SERVICES.get(key)
    if found is None:
        raise VoiceDeskError(
            "intent must be a plates service, an insurance service other than life, a payment, an endorsement, or other."
        )
    return found


def _office_card(call: PhoneCall) -> dict:
    office = (call.collected or {}).get("office") or ""
    base = str(getattr(settings, "SEO_SITE_URL", "https://www.regimanager.com")).rstrip("/")
    token = call.organization.portal_token or ""
    insurance = office in {"insurance", "hamza", "declined"}
    if insurance:
        path = f"/insurance-intake/{token}/" if token else "/insurance-intake/"
        name = "Xpress Insurance Solutions"
        address = _INSURANCE_ADDRESS
    elif office == "owner":
        path = f"/intake/{token}/" if token else "/intake/"
        name = "Xpress Business Group"
        address = _PLATES_ADDRESS
    else:
        path = f"/intake/{token}/" if token else "/intake/"
        name = "Xpress Plates and Registration"
        address = _PLATES_ADDRESS
    return {
        "company": "Xpress Business Group",
        "name": name,
        "address": address,
        "intake_url": f"{base}{path}",
        "agent": "",
    }


def client_file(call: PhoneCall) -> dict:
    """The cars and driver license on the confirmed client's file."""
    _ensure_profile(call, force=False)
    call.refresh_from_db()
    if call.client_id is None or (call.client.first_name or "").strip().lower() == "caller":
        return {
            "client_id": call.client_id,
            "driver_license": "",
            "vehicles": [],
            "say": "Ask for their first and last name before you read a file.",
        }
    client = call.client
    vehicles = []
    cars = []
    for row in client.vehicles.all().order_by("id"):
        expires = row.registration_expiration_date.strftime("%B %d, %Y") if row.registration_expiration_date else ""
        vehicles.append(
            {
                "id": row.id,
                "year": row.year,
                "make": row.make,
                "model": row.model,
                "plate_number": row.plate_number,
                "vin": row.vin,
                "registration_expiration": expires,
            }
        )
        label = " ".join(
            part for part in (str(row.year or ""), row.make, row.model, row.plate_number) if part
        )
        if expires:
            label = f"{label}, registration expires {expires}"
        if label:
            cars.append(label)
    car_say = "The file has these vehicles: " + "; ".join(cars) + "." if cars else "The file has no vehicles yet."
    license_number = (client.driver_license or "").strip()
    license_say = (
        f"The driver license on the file is {license_number}."
        if license_number
        else "There is no driver license on the file yet."
    )
    return {
        "client_id": client.id,
        "first_name": client.first_name,
        "last_name": client.last_name,
        "driver_license": license_number,
        "vehicles": vehicles,
        "say": f"{car_say} {license_say} Ask them to confirm.",
    }


_POLICY_TYPE_SAY = {
    "auto_personal": "auto",
    "motor_cycle": "motorcycle",
    "commercial_auto": "commercial auto",
    "trucking": "trucking",
    "contractors": "contractors",
    "landscaping": "landscaping",
    "dealer_plates": "dealer plates",
    "home_owners": "home",
    "ho3": "home",
    "ho4": "renters",
    "ho6": "condo",
    "dwelling": "dwelling",
    "umbrella": "umbrella",
    "business_owners_policy": "business",
    "general_liability": "general liability",
    "workers_compensation": "workers compensation",
    "disability": "disability",
}


def insurance_file(call: PhoneCall) -> dict:
    """The policies, renewal dates, and payments already posted. Never a new quote."""
    _ensure_profile(call, force=False)
    call.refresh_from_db()
    if call.client_id is None or (call.client.first_name or "").strip().lower() == "caller":
        return {
            "client_id": call.client_id,
            "policies": [],
            "say": "Ask for their first and last name before you open an insurance file.",
        }
    collected = dict(call.collected or {})
    collected["office"] = "insurance"
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])
    client = call.client
    policies = []
    spoken = []
    for policy in (
        client.insurance_policies.select_related("insurance_company")
        .prefetch_related("policy_vehicles", "policy_drivers", "installments")
        .order_by("-id")
    ):
        row, line = _policy_for_voice(policy)
        policies.append(row)
        spoken.append(line)
    link = _office_card(call).get("intake_url") or ""
    if spoken:
        say = " ".join(spoken) + " Read only these facts. Do not add a price that is not in this result."
    else:
        say = (
            "The file has no insurance policy and no quote yet. "
            "Ask which coverage they need. Do not give a price. "
            f"They can start the papers here: {link}."
        )
    if link and spoken:
        say += f" If they need to send papers, read this link: {link}."
    return {
        "client_id": client.id,
        "first_name": client.first_name,
        "last_name": client.last_name,
        "policies": policies,
        "intake_url": link,
        "say": say.strip(),
    }


def _policy_for_voice(policy) -> tuple[dict, str]:
    company = policy.insurance_company.name if policy.insurance_company_id else ""
    kind = _POLICY_TYPE_SAY.get(policy.insurance_type, (policy.insurance_type or "insurance").replace("_", " "))
    is_quote = policy.stage == policy.StageChoices.QUOTE
    renews = policy.renewal_date or policy.end_date
    vehicles = [
        {
            "year": row.year,
            "make": row.make,
            "plate_number": row.plate_number,
            "vin": row.vin,
        }
        for row in policy.policy_vehicles.all()
    ]
    drivers = [
        {
            "name": row.name,
            "license_number": row.license_number,
            "excluded": row.is_excluded,
        }
        for row in policy.policy_drivers.all()
    ]
    payment = _posted_payment(policy)
    record = {
        "policy_number": policy.policy_number,
        "company": company,
        "type": kind,
        "stage": "quote" if is_quote else "policy",
        "status": policy.status,
        "starts": _spoken_date(policy.start_date),
        "ends": _spoken_date(policy.end_date),
        "renews": _spoken_date(renews),
        "vehicles": vehicles,
        "drivers": drivers,
        "payment_due": payment["due"] if payment else "",
        "amount_on_file": payment["amount"] if payment else "",
    }
    who = f"with {company}" if company else "on the file"
    if is_quote:
        line = (
            f"Quote {policy.policy_number} {who} is for {kind}. "
            "This is a quote on the file, not a bound policy. Do not read a price. "
            "A staff member will call back with the figures."
        )
    else:
        state = "inactive" if policy.status == policy.StatusChoices.INACTIVE else policy.status
        line = (
            f"Policy {policy.policy_number} {who} is {kind}. "
            f"The file shows it as {state}. "
            f"It runs from {record['starts']} through {record['ends']}."
        )
        if renews:
            today = timezone.localdate()
            when = _spoken_date(renews)
            if renews < today:
                line += f" The renewal date on the file, {when}, has passed. A staff member will confirm it."
            else:
                line += f" It renews on {when}."
        car_bits = []
        for row in vehicles:
            car_bits.append(" ".join(str(part) for part in (row["year"], row["make"], row["plate_number"]) if part))
        if car_bits:
            line += " Vehicles: " + "; ".join(bit for bit in car_bits if bit) + "."
        driver_bits = []
        for row in drivers:
            bit = row["name"]
            if row["license_number"]:
                bit += f", license {row['license_number']}"
            if row["excluded"]:
                bit += ", excluded"
            driver_bits.append(bit)
        if driver_bits:
            line += " Drivers: " + "; ".join(driver_bits) + "."
        if payment:
            line += (
                f" The next payment already on the file is {payment['amount']} due on {payment['due']}. "
                "This amount is already posted. It is not a new quote."
            )
        else:
            line += " Nothing is posted for the next payment. A staff member will confirm it. Do not estimate."
    return record, line


def _posted_payment(policy) -> dict | None:
    installment = policy.installments.filter(is_paid=False).order_by("due_date", "installment_number").first()
    if installment is not None:
        return {"due": _spoken_date(installment.due_date), "amount": f"{installment.total_due:.2f}"}
    receipt = (
        DailyPaymentTransaction.objects.filter(client_id=policy.client_id, insurance_policy_id=policy.id)
        .exclude(next_payment_due=None)
        .order_by("-transaction_date", "-id")
        .first()
    )
    if receipt is None or receipt.next_payment_amount is None:
        return None
    return {"due": _spoken_date(receipt.next_payment_due), "amount": f"{receipt.next_payment_amount:.2f}"}


def _spoken_date(value) -> str:
    if not value:
        return ""
    return value.strftime("%B %d, %Y")


def add_vehicle(call: PhoneCall, fields: dict) -> dict:
    """Put a vehicle on the client file. Staff still process the registration or the endorsement."""
    if not isinstance(fields, dict):
        fields = {}
    cleaned = _clean_fields(fields)
    merged = dict(call.collected or {})
    merged.update(cleaned)
    merged["office"] = "plates"
    merged["service"] = "add_vehicle"
    call.collected = merged
    if call.intent == PhoneCall.Intent.UNKNOWN:
        call.intent = PhoneCall.Intent.REGISTRATION
    call.save(update_fields=["collected", "intent", "updated_at"])
    _ensure_profile(call, force=False)
    call.refresh_from_db()
    if call.client_id is None or (call.client.first_name or "").strip().lower() == "caller":
        return {"added": False, "say": "Ask for their first and last name before adding a vehicle."}
    vin = (cleaned.get("vin") or "").strip().upper()
    if len(vin) < 5:
        return {"added": False, "say": "Ask for the VIN before adding the vehicle."}
    existing = call.client.vehicles.filter(vin__iexact=vin).first()
    if existing is not None:
        return {
            "added": False,
            "vehicle_id": existing.id,
            "say": "That vehicle is already on the file.",
        }
    vehicle = Vehicle.objects.create(
        client=call.client,
        vin=vin[:50],
        is_legacy_vin=len(vin) != 17,
        year=cleaned.get("year"),
        make=(cleaned.get("make") or "")[:100],
        model=(cleaned.get("model") or "")[:100],
        plate_number=(cleaned.get("plate_number") or "")[:50],
        color=(cleaned.get("color") or "")[:50],
    )
    label = " ".join(part for part in (str(vehicle.year or ""), vehicle.make, vehicle.model) if part) or vin
    ClientNote.objects.create(
        client=call.client,
        created_by=None,
        content=f"Phone call #{call.id} added vehicle {label}, VIN {vin}. Staff still process it.",
    )
    _notify_inquiry(call, created=False)
    link = _office_card(call).get("intake_url") or ""
    return {
        "added": True,
        "vehicle_id": vehicle.id,
        "intake_url": link,
        "say": (
            f"I added {label} to the file. Read this link to the caller so they can finish the papers: {link}. "
            "The office still has to process it. I did not give a price."
        ),
    }


def account_lookup(call: PhoneCall) -> dict:
    """Read the payment already posted on the file. This is not a quote."""
    _ensure_profile(call, force=False)
    call.refresh_from_db()
    payload = {
        "call_id": call.id,
        "client_id": call.client_id,
        "company": "Xpress Business Group",
        "office": _office_card(call),
        "amount_on_file": None,
        "payment_due": None,
        "say": "Nothing is posted on the file yet. A staff member will confirm it. Do not estimate.",
    }
    if call.client_id is None:
        return payload
    payment = (
        DailyPaymentTransaction.objects.filter(organization=call.organization, client_id=call.client_id)
        .order_by("-transaction_date", "-id")
        .first()
    )
    if payment is not None:
        if payment.next_payment_due:
            payload["payment_due"] = payment.next_payment_due.isoformat()
        if payment.next_payment_amount is not None:
            payload["amount_on_file"] = f"{payment.next_payment_amount:.2f}"
    due = payload["payment_due"]
    amount = payload["amount_on_file"]
    if amount and due:
        payload["say"] = f"The file shows {amount} due on {due}. This amount is already posted. It is not a new quote."
    elif due:
        payload["say"] = f"The file shows a payment due on {due}. A staff member will confirm the amount. Do not estimate."
    elif amount:
        payload["say"] = f"The file shows {amount} already posted. A staff member will confirm the due date. It is not a new quote."
    return payload


def confirm_license(call: PhoneCall, spoken: str) -> dict:
    """Compare a spoken license with the file. Never call a license fake."""
    _ensure_profile(call, force=False)
    call.refresh_from_db()
    given = _license_key(spoken)
    if len(given) < 5:
        return {"match": "incomplete", "say": "Ask for the full driver license number again."}
    stored = _licenses_on_file(call)
    if not stored:
        _flag_license(call, "The driver license is not on the file yet. Confirm it before processing.")
        return {
            "match": "not_on_file",
            "say": "That license is not on the file yet. A staff member will confirm it.",
        }
    if given in stored:
        return {"match": "matches", "say": "That driver license matches the file."}
    _flag_license(call, "The driver license the caller read does not match the file. Confirm it before processing.")
    return {
        "match": "does_not_match",
        "say": "That driver license does not match the file. A staff member will confirm it.",
    }


def _license_key(value: str) -> str:
    return "".join(ch for ch in (value or "").upper() if ch.isalnum())


def _licenses_on_file(call: PhoneCall) -> set[str]:
    if call.client_id is None:
        return set()
    found = set()
    if call.client.driver_license:
        key = _license_key(call.client.driver_license)
        if key:
            found.add(key)
    for row in InsurancePolicyDriver.objects.filter(policy__client_id=call.client_id).only("license_number"):
        key = _license_key(row.license_number)
        if key:
            found.add(key)
    return found


def _flag_license(call: PhoneCall, message: str) -> None:
    if call.client_id is None:
        return
    stamp = f"license:{call.client_id}"
    collected = dict(call.collected or {})
    if collected.get("notified_license") == stamp:
        return
    url = reverse("client-detail", args=[call.client_id])
    recipients, _email_to = _alert_lists(call)
    for membership in recipients:
        Notification.objects.create(
            user=membership.user,
            organization=call.organization,
            client=call.client,
            event_type="phone_inquiry",
            level=Notification.Level.INFO,
            title="Confirm driver license",
            message=message,
            action_url=url,
            data={"call_id": call.id, "kind": "license"},
        )
    ClientNote.objects.create(client=call.client, created_by=None, content=message)
    collected["notified_license"] = stamp
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])
