"""Machine API for the phone agent. Bearer key. It can open a call, look up a number, save what it heard, and hand the caller to a person."""

from __future__ import annotations

import hmac
import json

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .voice_desk import (
    VoiceDeskError,
    finish_call,
    handoff_call,
    lookup_call,
    match_payload,
    save_call,
    start_call,
    voice_organization,
)
from .voice_models import PhoneCall
from .voice_tools import agent_brief, arguments_of, dispatch_tool, tool_calls_from


def _authorized(request) -> tuple[bool, str]:
    expected = str(getattr(settings, "VOICE_AGENT_API_KEY", "") or "").strip()
    if not expected:
        return False, "voice agent key is not configured"
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return False, "unauthorized"
    given = header[7:].strip().encode()
    wanted = expected.encode()
    if len(given) != len(wanted) or not hmac.compare_digest(given, wanted):
        return False, "unauthorized"
    return True, ""


def _body(request) -> dict:
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _guard(request):
    ok, detail = _authorized(request)
    if not ok:
        return JsonResponse({"error": detail}, status=401)
    return None


def _open_call(call_id: int) -> PhoneCall | None:
    org = voice_organization()
    return (
        PhoneCall.objects.filter(pk=call_id, organization=org)
        .select_related("client", "task__assigned_to__user")
        .first()
    )


@csrf_exempt
@require_POST
def call_start(request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = _body(request)
    try:
        call, created = start_call(str(body.get("caller_number") or ""), str(body.get("zoom_call_id") or ""))
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    payload = match_payload(call)
    payload["created"] = created
    return JsonResponse(payload, status=201 if created else 200)


@csrf_exempt
@require_POST
def call_lookup(request, call_id: int):
    denied = _guard(request)
    if denied is not None:
        return denied
    try:
        call = _open_call(call_id)
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    if call is None:
        return JsonResponse({"error": "call not found"}, status=404)
    body = _body(request)
    number = str(body.get("caller_number") or "")
    call = lookup_call(call, number)
    return JsonResponse(match_payload(call))


@csrf_exempt
@require_POST
def call_save(request, call_id: int):
    denied = _guard(request)
    if denied is not None:
        return denied
    try:
        call = _open_call(call_id)
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    if call is None:
        return JsonResponse({"error": "call not found"}, status=404)
    body = _body(request)
    try:
        payload = save_call(
            call,
            str(body.get("intent") or ""),
            str(body.get("summary") or ""),
            body.get("fields") or {},
        )
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    return JsonResponse(payload)


@csrf_exempt
@require_POST
def call_handoff(request, call_id: int):
    denied = _guard(request)
    if denied is not None:
        return denied
    try:
        call = _open_call(call_id)
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    if call is None:
        return JsonResponse({"error": "call not found"}, status=404)
    body = _body(request)
    try:
        payload = handoff_call(call, str(body.get("reason") or ""))
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    return JsonResponse(payload)


@csrf_exempt
@require_POST
def agent_spec(request):
    """The speech platform reads this once, then calls /api/voice/tool/ during the call."""
    denied = _guard(request)
    if denied is not None:
        return denied
    return JsonResponse(agent_brief())


@csrf_exempt
@require_POST
def tool_call(request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = _body(request)
    rows, platform_call_id = tool_calls_from(body)
    if not rows:
        return JsonResponse({"error": "no tool call"}, status=400)
    results = []
    for row in rows:
        name, arguments, tool_id = arguments_of(row)
        try:
            result = dispatch_tool(name, arguments, platform_call_id)
        except VoiceDeskError as exc:
            result = {"error": str(exc)}
        results.append({"toolCallId": tool_id, "name": name, "result": result})
    if len(results) == 1 and not body.get("message"):
        return JsonResponse(results[0]["result"])
    return JsonResponse({"results": results})


@csrf_exempt
@require_POST
def retell_webhook(request):
    """Retell posts this when the call ends. The name in the transcript opens the client profile."""
    denied = _guard(request)
    if denied is not None and not _query_key_ok(request):
        return denied
    body = _body(request)
    event = str(body.get("event") or body.get("event_type") or "").strip().lower()
    if event in {"call_started", "call_start"}:
        return JsonResponse({"ok": True, "ignored": True})
    call = body.get("call") if isinstance(body.get("call"), dict) else {}
    if not call and body.get("call_id"):
        call = body
    status = str(call.get("call_status") or call.get("status") or "").strip().lower()
    ended = event in {"call_ended", "call_analyzed"} or status in {"ended", "analyzed", "completed"} or bool(
        call.get("disconnection_reason")
    )
    if not ended:
        return JsonResponse({"ok": True, "ignored": True})
    number = str(call.get("from_number") or call.get("from") or call.get("caller_number") or "")
    try:
        payload = finish_call(
            str(call.get("call_id") or call.get("id") or ""),
            number,
            str(call.get("transcript") or ""),
            call.get("transcript_object") if isinstance(call.get("transcript_object"), list) else None,
        )
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    return JsonResponse(payload)


def _query_key_ok(request) -> bool:
    expected = str(getattr(settings, "VOICE_AGENT_API_KEY", "") or "").strip()
    given = str(request.GET.get("key") or "").strip()
    if not expected or not given or len(given) != len(expected):
        return False
    return hmac.compare_digest(given.encode(), expected.encode())
