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
from .models import Client, ClientIntake, ClientNote, Notification, Organization, OrganizationMembership
from .owner_notifications import _owner_manager_memberships
from .push_notifications import send_push
from .voice_models import PhoneCall

class VoiceDeskError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


_INTENTS = {choice.value for choice in PhoneCall.Intent}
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
}
_DATE_FIELDS = ("dob", "insurance_effective_date")
_QUEUE_FOR = {
    PhoneCall.Intent.REGISTRATION: "dmv",
    PhoneCall.Intent.PLATE_TRANSFER: "dmv",
    PhoneCall.Intent.INSURANCE: "insurance",
}


def phone_digits(value: str) -> str:
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) > 10:
        digits = digits[-10:]
    return digits


def voice_organization() -> Organization:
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
    rows = list(Organization.objects.order_by("id")[:2])
    if len(rows) == 1:
        return rows[0]
    raise VoiceDeskError("Set VOICE_ORGANIZATION_ID. More than one office is on this server.")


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
    _attach_match(call, digits)
    return call, True


def lookup_call(call: PhoneCall, caller_number: str = "") -> PhoneCall:
    if caller_number:
        digits = phone_digits(caller_number)
        call.caller_number = caller_number.strip()[:40]
        call.caller_digits = digits if len(digits) == 10 else ""
        call.client = None
        _attach_match(call, digits)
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
    intent = (intent or "").strip().lower()
    if intent not in _INTENTS or intent == PhoneCall.Intent.UNKNOWN:
        raise VoiceDeskError("intent must be registration, plate_transfer, insurance, or other.")
    if not isinstance(fields, dict):
        raise VoiceDeskError("fields must be an object.")
    cleaned = _clean_fields(fields)
    merged = dict(call.collected or {})
    merged.update(cleaned)
    call.collected = merged
    call.intent = intent
    if summary:
        call.summary = str(summary).strip()[:4000]
    if call.outcome != PhoneCall.Outcome.HANDED_OFF:
        call.outcome = PhoneCall.Outcome.SAVED
    call.save(update_fields=["collected", "intent", "summary", "outcome", "updated_at"])

    profile = _ensure_profile(call, force=True)
    note_id = _upsert_note(call)
    intake_id = _maybe_intake(call)
    _notify_inquiry(call, created=profile == "created")
    return {
        "call_id": call.id,
        "intent": call.intent,
        "client_id": call.client_id,
        "profile_created": profile == "created",
        "intake_id": intake_id,
        "note_id": note_id,
        "missing": missing_fields(call),
        "service_record_created": False,
    }


def handoff_call(call: PhoneCall, reason: str = "") -> dict:
    if call.task_id:
        call.task.refresh_from_db()
        return _handoff_payload(call)

    assignee = _assignee(call)
    if assignee is None:
        raise VoiceDeskError("No staff member is available to take this call.", status=409)

    queue = _QUEUE_FOR.get(call.intent, "owner")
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
    digits = call.caller_digits
    if len(digits) != 10:
        return {
            "call_id": call.id,
            "caller_digits": digits,
            "match": "none",
            "client": None,
            "candidates": [],
            "detail": "Need a 10-digit caller number before looking up the office file.",
        }
    rows = clients_for_digits(call.organization, digits)
    if call.client_id and len(rows) == 1:
        client = rows[0]
    elif len(rows) == 1:
        client = rows[0]
    else:
        client = None
    if len(rows) == 1:
        kind = "one"
    elif len(rows) > 1:
        kind = "many"
    else:
        kind = "none"
    return {
        "call_id": call.id,
        "caller_digits": digits,
        "match": kind,
        "client": _public_client(client) if kind == "one" else None,
        "candidates": [_public_client(row) for row in rows[:5]] if kind == "many" else [],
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
    rows = clients_for_digits(call.organization, call.caller_digits) if len(call.caller_digits) == 10 else []
    if first and last:
        named = [row for row in rows if _same_name(row, first, last)]
        if len(named) == 1:
            return _link_client(call, named[0], "existing")
        if len(named) > 1:
            return ""
        if len(rows) == 1 and _is_phone_placeholder(rows[0], call):
            return _rename_placeholder(call, rows[0], first, last)
        return _create_client(call, first, last)
    if len(rows) == 1:
        return _link_client(call, rows[0], "existing")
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
    kind, title = _inquiry_label(call.intent)
    stamp = f"{call.client_id}:{kind}"
    if (call.collected or {}).get("notified_inquiry") == stamp:
        return
    person = f"{call.client.first_name} {call.client.last_name}".strip()
    service = call.get_intent_display()
    if created:
        message = f"{person} is a new caller and needs a {title.lower()}: {service}."
    else:
        message = f"{person} is requesting a {title.lower()}: {service}."
    recipients = list(_owner_manager_memberships(call.organization))
    assignee = _assignee(call)
    seen = {membership.user_id for membership in recipients}
    if assignee is not None and assignee.user_id not in seen:
        recipients.append(assignee)
    if not recipients:
        recipients = list(
            OrganizationMembership.objects.filter(organization=call.organization, is_active=True).select_related("user")
        )
    url = reverse("client-detail", args=[call.client_id])
    for membership in recipients:
        Notification.objects.create(
            user=membership.user,
            organization=call.organization,
            client=call.client,
            event_type="phone_inquiry",
            level=Notification.Level.INFO,
            title=title,
            message=message,
            action_url=url,
            data={"call_id": call.id, "kind": kind, "intent": call.intent},
        )
    send_push(
        [membership.user_id for membership in recipients],
        organization_id=call.organization_id,
        title=title,
        body=message,
        data={"type": "phone_inquiry", "client_id": call.client_id, "call_id": call.id},
    )
    collected = dict(call.collected or {})
    collected["notified_inquiry"] = stamp
    call.collected = collected
    call.save(update_fields=["collected", "updated_at"])


def _inquiry_label(intent: str) -> tuple[str, str]:
    if intent == PhoneCall.Intent.INSURANCE:
        return "insurance", "Insurance service"
    if intent in {PhoneCall.Intent.REGISTRATION, PhoneCall.Intent.PLATE_TRANSFER}:
        return "dmv", "DMV service"
    return "inquiry", "Service inquiry"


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
        if "plate transfer" in low or ("transfer" in low and "plate" in low):
            found = PhoneCall.Intent.PLATE_TRANSFER
        elif "insurance" in low:
            found = PhoneCall.Intent.INSURANCE
        elif any(word in low for word in ("registration", "register", "title", "dmv")):
            found = PhoneCall.Intent.REGISTRATION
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


def _attach_match(call: PhoneCall, digits: str) -> None:
    rows = clients_for_digits(call.organization, digits)
    if len(rows) == 1:
        call.client = rows[0]
        call.save(update_fields=["client", "updated_at"])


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
    if call.intent == PhoneCall.Intent.INSURANCE:
        agent = qs.filter(can_deal_with_insurance=True).order_by("id").first()
        if agent is not None:
            return agent
    if call.intent in {PhoneCall.Intent.REGISTRATION, PhoneCall.Intent.PLATE_TRANSFER}:
        agent = qs.filter(role=OrganizationMembership.Role.AGENT, can_use_psb_portal=True).order_by("id").first()
        if agent is not None:
            return agent
    return qs.filter(role=OrganizationMembership.Role.OWNER).order_by("id").first() or qs.order_by("id").first()


def _queue_number(queue: str) -> str:
    setting = {
        "dmv": "VOICE_QUEUE_DMV",
        "insurance": "VOICE_QUEUE_INSURANCE",
        "owner": "VOICE_QUEUE_OWNER",
    }[queue]
    return str(getattr(settings, setting, "") or "").strip()[:40]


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
    ]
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
    }
