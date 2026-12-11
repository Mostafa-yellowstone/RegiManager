"""One URL the voice platform calls. It starts, saves, and hands off. It does not open a service."""

from __future__ import annotations

import json

from .voice_desk import VoiceDeskError, handoff_call, match_payload, save_call, start_call
from .voice_models import PhoneCall

INSTRUCTIONS = (
    "You are the office receptionist on a live phone call. Speak the caller's language. "
    "Say once, at the start, that the call may be recorded. "
    "Your first tool call is start_call with the caller's number. "
    "If match is one, greet them by first name and ask if that is who is calling. Do not read any other file data. "
    "If match is many, ask for the last name. Do not guess which file is theirs. "
    "If match is none, ask for their first and last name. "
    "Decide the intent: registration, plate_transfer, insurance, or other. "
    "Call save_call as you learn fields. Ask only for the names in missing. "
    "Never ask for a full social security number. "
    "Do not give a final price, do not say a policy is bound, and do not say a DMV transaction is finished. "
    "When they ask for a person, or the missing list is empty, call handoff_call. "
    "If transfer is true, transfer the live call to transfer_number. "
    "If transfer is false, tell them someone from the office will call them back. "
    "Then stop."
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
                "description": "Store the intent and the fields the caller just said. Does not create a finished service.",
                "parameters": {
                    "call_id": "number from start_call",
                    "intent": "registration | plate_transfer | insurance | other",
                    "summary": "string",
                    "fields": "object of name, vin, plate, and similar",
                },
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
    if tool == "handoff_call":
        payload = handoff_call(call, str(args.get("reason") or ""))
        if payload.get("transfer"):
            payload["say"] = f"Transfer the live call to {payload['transfer_number']} now."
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
