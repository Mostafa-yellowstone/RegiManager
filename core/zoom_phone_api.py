"""Zoom posts call events here. The secret token proves the request is from Zoom."""

from __future__ import annotations

import json

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .voice_desk import VoiceDeskError, voice_organization
from .zoom_phone import apply_zoom_element, elements_from, fresh, signed, validation_token, CALLEE_EVENTS


@csrf_exempt
@require_POST
def zoom_phone_webhook(request):
    secret = str(getattr(settings, "ZOOM_WEBHOOK_SECRET_TOKEN", "") or "").strip()
    if not secret:
        return JsonResponse({"error": "zoom webhook secret is not configured"}, status=401)
    timestamp = request.headers.get("x-zm-request-timestamp", "")
    signature = request.headers.get("x-zm-signature", "")
    if not fresh(timestamp) or not signed(secret, timestamp, request.body, signature):
        return JsonResponse({"error": "unauthorized"}, status=401)
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"error": "invalid json"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "invalid json"}, status=400)
    event = str(body.get("event") or "")
    if event == "endpoint.url_validation":
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        plain = str(payload.get("plainToken") or "")
        return JsonResponse({"plainToken": plain, "encryptedToken": validation_token(secret, plain)})
    if event not in CALLEE_EVENTS:
        return JsonResponse({"ok": True, "ignored": True})
    try:
        organization = voice_organization()
    except VoiceDeskError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    call_ids = []
    for element in elements_from(body):
        call = apply_zoom_element(organization, element)
        if call is not None:
            call_ids.append(call.id)
    return JsonResponse({"ok": True, "call_ids": call_ids})
