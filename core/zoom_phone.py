"""Zoom Phone tells us a call finished. We attach duration and the recording id to the office file.

The voice agent still does the talking. This only closes the record Zoom already made.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from datetime import timedelta

from django.utils import timezone

from .voice_desk import clients_for_digits, phone_digits
from .voice_models import PhoneCall

CALLEE_EVENTS = {
    "phone.callee_call_element_completed",
    "phone.callee_call_history_completed",
    "phone.callee_call_log_completed",
}
_MAX_SKEW_SECONDS = 300


def signed(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    if not timestamp or not signature:
        return False
    message = b"v0:" + timestamp.encode() + b":" + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    expected = "v0=" + digest
    given = signature.encode()
    wanted = expected.encode()
    if len(given) != len(wanted):
        return False
    return hmac.compare_digest(given, wanted)


def fresh(timestamp: str, now: float | None = None) -> bool:
    try:
        sent = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    return abs(current - sent) <= _MAX_SKEW_SECONDS


def validation_token(secret: str, plain_token: str) -> str:
    return hmac.new(secret.encode(), plain_token.encode(), hashlib.sha256).hexdigest()


def elements_from(body: dict) -> list[dict]:
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    obj = payload.get("object") if isinstance(payload.get("object"), dict) else {}
    rows = obj.get("call_elements") or obj.get("call_logs") or obj.get("call_history") or []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def apply_zoom_element(organization, element: dict) -> PhoneCall | None:
    call_id = str(element.get("call_id") or "").strip()[:128]
    caller = str(element.get("caller_did_number") or element.get("caller_number") or "").strip()
    digits = phone_digits(caller)
    call = None
    if call_id:
        call = PhoneCall.objects.filter(organization=organization, zoom_log_id=call_id).first()
        if call is None:
            call = PhoneCall.objects.filter(organization=organization, zoom_call_id=call_id).first()
    if call is None and len(digits) == 10:
        since = timezone.now() - timedelta(hours=6)
        call = (
            PhoneCall.objects.filter(
                organization=organization,
                caller_digits=digits,
                ended_at__isnull=True,
                created_at__gte=since,
            )
            .order_by("-id")
            .first()
        )
    if call is None and not call_id and len(digits) != 10:
        return None
    if call is None:
        call = PhoneCall.objects.create(
            organization=organization,
            zoom_call_id=call_id,
            caller_number=caller[:40],
            caller_digits=digits if len(digits) == 10 else "",
        )
        rows = clients_for_digits(organization, digits)
        if len(rows) == 1:
            call.client = rows[0]
    if call_id:
        call.zoom_log_id = call_id
    talk = element.get("talk_time")
    if talk is None:
        talk = element.get("duration")
    if isinstance(talk, int) and talk >= 0:
        call.duration_seconds = talk
    result = str(element.get("result") or "").strip()
    if result:
        call.zoom_result = result[:40]
    recording = str(element.get("recording_id") or "").strip()
    if recording:
        call.recording_id = recording[:128]
    call.ended_at = timezone.now()
    if call.outcome == PhoneCall.Outcome.OPEN:
        call.outcome = PhoneCall.Outcome.CLOSED
    call.save()
    return call
