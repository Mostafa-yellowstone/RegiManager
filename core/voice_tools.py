"""One URL the voice platform calls. It starts, saves, and hands off. It does not open a service."""

from __future__ import annotations

import json

from .voice_desk import (
    VoiceDeskError,
    account_lookup,
    add_vehicle,
    client_file,
    confirm_license,
    find_client,
    handoff_call,
    insurance_file,
    match_payload,
    save_call,
    start_call,
)
from .voice_models import PhoneCall

INSTRUCTIONS = (
    "You are the receptionist for Xpress Business Group. Speak the caller's language. "
    "Say once, at the start, that the call may be recorded. "
    "Your first tool call is start_call. Do what the ask field says before anything else. "
    "Ask for the first and last name, then ask if this phone number belongs to that name, before find_client. "
    "After they confirm the person, call client_file. "
    "Read the vehicles and the driver license from client_file and ask them to confirm. "
    "If they want another vehicle, call add_vehicle with the VIN, year, make, model, and plate. "
    "Then ask which service they need. "
    "Plates, registration, title, duplicate title, new plates, duplicate plates, surrender plates, "
    "and plate transfer go to Xpress Plates and Registration at 800 Yonkers Ave, Yonkers, NY. "
    "Insurance quotes and every insurance type except life insurance go to Xpress Insurance Solutions "
    "at 787 Yonkers Ave, Yonkers, NY. Life insurance is not offered. "
    "Monthly payment, payment due, and endorsements stay on this same agent. "
    "Do not transfer to another AI agent. "
    "Endorsements include adding or removing a vehicle, replacing a vehicle, adding or removing a driver, "
    "an address change, and a coverage change. "
    "Call save_call with the service name. "
    "Call confirm_license when they give a driver license. If it matches, say it matches the file. "
    "If it does not, say a staff member will confirm it. Never say a license is fake. "
    "Call account_lookup for a payment that is already on the file. "
    "Never say a price, a fee, a premium, a quote, or an estimate. "
    "If they ask what a new registration or a new policy will cost, say a staff member will confirm the total. "
    "If the call gets difficult, give the intake_url for that office and say the office can also finish it by phone. "
    "Leave the note and the notification for the office. Do not say a service or a policy is finished. "
    "Call handoff_call only when they agree to speak with a person at the office."
)


def agent_brief() -> dict:
    return {
        "instructions": INSTRUCTIONS,
        "tools": [
            {
                "name": "start_call",
                "description": "Open the office file for this caller and see if the number is already a client.",
                "parameters": {"caller_number": "string", "zoom_call_id": "string, optional"},
            },
            {
                "name": "save_call",
                "description": "Store the service and the fields the caller just said. Adds the client to the CRM. Does not quote a price or finish a service.",
                "parameters": {
                    "call_id": "number from start_call",
                    "intent": "registration, plate_transfer, title, duplicate_title, new_plates, duplicate_plates, surrender_plates, insurance, quote, payment_due, monthly_payment, endorsement, add_vehicle, add_driver, or other",
                    "summary": "string",
                    "fields": "object of name, vin, plate, and similar",
                },
            },
            {
                "name": "account_lookup",
                "description": "Read the payment already posted on the client file. Not a quote.",
                "parameters": {"call_id": "number from start_call"},
            },
            {
                "name": "find_client",
                "description": "Find a file from any one detail: phone, first and last name, plate, VIN, policy number, driver license, or email. If several people match, read the list and call this again with client_id. Does not replace the number they called from.",
                "parameters": {
                    "call_id": "number from start_call",
                    "phone_number": "string, optional",
                    "first_name": "string, optional",
                    "last_name": "string, optional",
                    "plate_number": "string, optional",
                    "vin": "string, optional",
                    "policy_number": "string, optional",
                    "driver_license": "string, optional",
                    "email": "string, optional",
                    "client_id": "number from the list, after they pick a person",
                },
            },
            {
                "name": "insurance_file",
                "description": "After the caller confirms their name, read the policies, renewal dates, and the payment already posted. Not a new quote.",
                "parameters": {"call_id": "number from start_call"},
            },
            {
                "name": "client_file",
                "description": "After the caller confirms the name, read the vehicles, registration dates, and driver license on that file.",
                "parameters": {"call_id": "number from start_call"},
            },
            {
                "name": "add_vehicle",
                "description": "Add a vehicle to the confirmed client's file. Needs a VIN. Does not finish a registration.",
                "parameters": {"call_id": "number from start_call", "vin": "string", "year": "string", "make": "string", "model": "string", "plate_number": "string"},
            },
            {
                "name": "confirm_license",
                "description": "Check a spoken driver license against the file. Never call it fake.",
                "parameters": {"call_id": "number from start_call", "driver_license": "string"},
            },
            {
                "name": "handoff_call",
                "description": "Create the staff task and return the Zoom queue number to transfer to.",
                "parameters": {"call_id": "number", "reason": "string"},
            },
        ],
    }


def dispatch_tool(name: str, arguments: dict, platform_call_id: str = "") -> dict:
    args = arguments if isinstance(arguments, dict) else {}
    tool = (name or "").strip()
    if tool == "start_call":
        call, created = start_call(
            str(args.get("caller_number") or ""),
            str(args.get("zoom_call_id") or platform_call_id or ""),
        )
        payload = match_payload(call)
        payload["created"] = created
        return payload
    call = _open_for_tool(args, platform_call_id)
    if tool == "save_call":
        return save_call(
            call,
            str(args.get("intent") or ""),
            str(args.get("summary") or ""),
            fields_from_tool_args(args),
        )
    if tool == "account_lookup":
        return account_lookup(call)
    if tool == "find_client":
        fields = fields_from_tool_args(args)
        return find_client(
            call,
            phone=str(args.get("phone_number") or args.get("caller_number") or fields.get("phone_number") or ""),
            first_name=str(args.get("first_name") or fields.get("first_name") or ""),
            last_name=str(args.get("last_name") or fields.get("last_name") or ""),
            plate_number=str(args.get("plate_number") or fields.get("plate_number") or ""),
            vin=str(args.get("vin") or fields.get("vin") or ""),
            driver_license=str(args.get("driver_license") or fields.get("driver_license") or ""),
            policy_number=str(args.get("policy_number") or fields.get("policy_number") or ""),
            email=str(args.get("email") or fields.get("email") or ""),
            client_id=str(args.get("client_id") or fields.get("client_id") or ""),
        )
    if tool == "insurance_file":
        return insurance_file(call)
    if tool == "client_file":
        return client_file(call)
    if tool == "add_vehicle":
        return add_vehicle(call, fields_from_tool_args(args))
    if tool == "confirm_license":
        return confirm_license(call, str(args.get("driver_license") or args.get("license_number") or ""))
    if tool == "handoff_call":
        payload = handoff_call(call, str(args.get("reason") or ""))
        if payload.get("transfer"):
            who = payload.get("transfer_to") or "the office"
            payload["say"] = f"Transfer the live call to {who} at {payload['transfer_number']} now."
        else:
            payload["say"] = "Tell the caller someone from the office will call them back. Do not transfer."
        return payload
    raise VoiceDeskError(f"Unknown tool: {tool}")


def tool_calls_from(body: dict) -> tuple[list[dict], str]:
    """Accept either our own body or a Vapi-style tool-calls message."""
    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    platform_call = ""
    call = message.get("call") if isinstance(message.get("call"), dict) else body.get("call")
    if isinstance(call, dict):
        platform_call = str(call.get("call_id") or call.get("id") or "")
    raw = message.get("toolCallList") or body.get("toolCallList") or body.get("tools")
    if isinstance(raw, list) and raw:
        return [row for row in raw if isinstance(row, dict)], platform_call
    if body.get("name"):
        arguments = body.get("arguments") or body.get("parameters") or body.get("args") or {}
        if not isinstance(arguments, dict):
            arguments = {}
        if not arguments.get("caller_number") and isinstance(call, dict) and call.get("from_number"):
            arguments = {**arguments, "caller_number": call.get("from_number")}
        return [{"name": body.get("name"), "arguments": arguments}], platform_call
    return [], platform_call


def arguments_of(row: dict) -> tuple[str, dict, str]:
    tool_id = str(row.get("id") or row.get("toolCallId") or "")
    function = row.get("function") if isinstance(row.get("function"), dict) else {}
    name = str(function.get("name") or row.get("name") or "")
    raw = function.get("arguments", row.get("arguments", row.get("parameters", row.get("args", {}))))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return name, raw, tool_id


def fields_from_tool_args(args: dict) -> dict:
    """Retell often sends the name beside `fields`, or `fields` as a JSON string."""
    raw = args.get("fields")
    if isinstance(raw, str):
        text = raw.strip()
        try:
            parsed = json.loads(text or "{}")
        except ValueError:
            parsed = {"name": text} if text else {}
        raw = parsed if isinstance(parsed, dict) else {}
    merged = dict(raw) if isinstance(raw, dict) else {}
    for key, value in args.items():
        if key in {"call_id", "intent", "summary", "fields", "caller_number", "zoom_call_id"}:
            continue
        if value not in (None, "") and key not in merged:
            merged[key] = value
    _split_spoken_name(merged)
    return merged


def _split_spoken_name(merged: dict) -> None:
    if merged.get("first_name") and merged.get("last_name"):
        return
    blob = merged.get("full_name") or merged.get("caller_name") or merged.get("name") or ""
    parts = [part for part in str(blob).replace(",", " ").split() if part]
    if len(parts) < 2:
        return
    merged.setdefault("first_name", parts[0])
    merged.setdefault("last_name", " ".join(parts[1:]))


def _open_for_tool(args: dict, platform_call_id: str) -> PhoneCall:
    try:
        return _call(args.get("call_id"), platform_call_id)
    except VoiceDeskError:
        number = str(args.get("caller_number") or "")
        if not platform_call_id and not number:
            raise
        call, _created = start_call(number, platform_call_id)
        return call


def _call(call_id, platform_call_id: str = "") -> PhoneCall:
    from .voice_desk import voice_organization

    org = voice_organization()
    call = None
    try:
        pk = int(call_id)
    except (TypeError, ValueError):
        pk = None
    if pk is not None:
        call = (
            PhoneCall.objects.filter(pk=pk, organization=org)
            .select_related("client", "task__assigned_to__user")
            .first()
        )
    token = str(call_id or platform_call_id or "").strip()
    if call is None and token:
        call = (
            PhoneCall.objects.filter(organization=org, zoom_call_id=token[:128])
            .select_related("client", "task__assigned_to__user")
            .first()
        )
    if call is None and platform_call_id and platform_call_id != token:
        call = (
            PhoneCall.objects.filter(organization=org, zoom_call_id=platform_call_id[:128])
            .select_related("client", "task__assigned_to__user")
            .first()
        )
    if call is None:
        raise VoiceDeskError("call not found", status=404)
    return call
