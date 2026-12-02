"""HTTP API used only by the office runner program. Bearer token per device. Outbound calls from the PC; nothing here reaches the PC."""
from __future__ import annotations

import json

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .quote_engine import runner_queue as rq
from .quote_engine_models import QuoteEngineJob, RunnerDevice


def _device(request):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    dev = RunnerDevice.objects.filter(token_hash=RunnerDevice.hash_token(auth[7:].strip()), enabled=True).select_related("organization").first()
    if dev:
        RunnerDevice.objects.filter(id=dev.id).update(last_seen_at=timezone.now())
    return dev


def _body(request) -> dict:
    try:
        data = json.loads(request.body or b"{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _job(dev, job_id):
    return QuoteEngineJob.objects.filter(id=job_id, runner=dev).select_related("credential", "lead").first()


def _deny():
    return JsonResponse({"error": "unauthorized"}, status=401)


def _why_denied(request) -> str:
    """Say what is wrong with the token, so the PC can print it. Reveals nothing about other devices."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return "no token was sent"
    dev = RunnerDevice.objects.filter(token_hash=RunnerDevice.hash_token(auth[7:].strip())).first()
    if dev is None:
        return f"this token is not known to Regi at {request.get_host()} (copied wrong, deleted, or the device was created on another site)"
    return "this runner device is switched off in Regi (Enabled is unticked)"


@csrf_exempt
@require_http_methods(["GET", "POST"])
def ping(request):
    """Lets the PC check its token and see which organization it serves. Does not take any job."""
    dev = _device(request)
    if dev is None:
        return JsonResponse({"error": "unauthorized", "detail": _why_denied(request)}, status=401)
    return JsonResponse({"ok": True, "device": dev.name, "organization": dev.organization.name, "organization_id": dev.organization_id})


@csrf_exempt
@require_http_methods(["POST"])
def claim(request):
    dev = _device(request)
    if dev is None:
        return _deny()
    return JsonResponse({"job": rq.claim_next(dev)})


@csrf_exempt
@require_http_methods(["POST"])
def event(request, job_id: int):
    dev = _device(request)
    if dev is None:
        return _deny()
    job = _job(dev, job_id)
    if job is None or job.status not in QuoteEngineJob.ACTIVE_RUNNER_STATUSES:
        return JsonResponse({"error": "not an active job of this runner"}, status=404)
    b = _body(request)
    try:
        rq.record_event(job, str(b.get("status", "")), str(b.get("message", "")), b.get("steps_done"), b.get("question"))
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["GET"])
def control(request, job_id: int):
    dev = _device(request)
    if dev is None:
        return _deny()
    job = _job(dev, job_id)
    if job is None:
        return JsonResponse({"error": "not found"}, status=404)
    return JsonResponse(rq.control_state(job))


@csrf_exempt
@require_http_methods(["POST"])
def result(request, job_id: int):
    dev = _device(request)
    if dev is None:
        return _deny()
    job = _job(dev, job_id)
    if job is None or job.status not in QuoteEngineJob.ACTIVE_RUNNER_STATUSES:
        return JsonResponse({"error": "not an active job of this runner"}, status=404)
    results = _body(request).get("results")
    if not isinstance(results, list):
        return JsonResponse({"error": "results must be a list"}, status=400)
    n = rq.finish(job, [r for r in results if isinstance(r, dict)])
    return JsonResponse({"ok": True, "options_added": n})
