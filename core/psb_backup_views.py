"""Owner portal views for PSB backup settings, run-now, status, and zip download."""

from __future__ import annotations

import logging
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_POST

from .http import deny_access
from .insurance_permissions import is_org_owner, membership_for_org
from .models import Organization, OrganizationMembership
from .organization_backup_models import OrganizationBackupSettings
from .psb_backup_jobs import get_job, pop_job_file, start_backup_prepare_job
from .psb_folder_backup import (
    BackupError,
    backup_settings_for,
    build_backup_zip_temp_path,
)

logger = logging.getLogger(__name__)


def _owner_orgs(request):
    from .access import organizations_for_user

    orgs = organizations_for_user(request)
    owner_ids = OrganizationMembership.objects.filter(
        user=request.user,
        role=OrganizationMembership.Role.OWNER,
        is_active=True,
        organization__in=orgs,
    ).values_list("organization_id", flat=True)
    return orgs.filter(id__in=owner_ids)


def _require_owner_org(request, org_id: int) -> Organization:
    org = get_object_or_404(_owner_orgs(request), id=org_id)
    membership = membership_for_org(request.user, org)
    if not is_org_owner(request.user, org, membership):
        deny_access("Owner access required for PSB backup.")
    return org


def _serialize_settings(row: OrganizationBackupSettings) -> dict:
    return {
        "organization_id": row.organization_id,
        "enabled": row.enabled,
        "destination_path": row.destination_path,
        "schedule_hour": row.schedule_hour,
        "last_status": row.last_status,
        "last_error": row.last_error,
        "last_bytes": row.last_bytes,
        "last_file_count": row.last_file_count,
        "last_started_at": row.last_started_at.isoformat() if row.last_started_at else None,
        "last_finished_at": row.last_finished_at.isoformat() if row.last_finished_at else None,
    }


@login_required
@require_GET
def psb_backup_status(request):
    org_id = (request.GET.get("organization_id") or "").strip()
    if not org_id.isdigit():
        return JsonResponse({"detail": "Choose a PSB."}, status=400)
    org = _require_owner_org(request, int(org_id))
    return JsonResponse({"ok": True, "settings": _serialize_settings(backup_settings_for(org))})


@login_required
@require_POST
def psb_backup_save_settings(request):
    org_id = (request.POST.get("organization_id") or "").strip()
    if not org_id.isdigit():
        messages.error(request, "Choose a PSB.")
        return redirect("dashboard")
    org = _require_owner_org(request, int(org_id))
    row = backup_settings_for(org)
    row.enabled = (request.POST.get("enabled") or "").lower() in {"1", "true", "on", "yes"}
    row.destination_path = (request.POST.get("destination_path") or "").strip()[:500]
    try:
        hour = int(request.POST.get("schedule_hour") or row.schedule_hour or 2)
    except (TypeError, ValueError):
        hour = 2
    row.schedule_hour = max(0, min(23, hour))
    if row.enabled and not row.destination_path:
        messages.error(request, "Set a destination path before turning automated backup on.")
        return redirect("dashboard")
    row.save(update_fields=["enabled", "destination_path", "schedule_hour", "updated_at"])
    messages.success(request, "Backup settings saved.")
    wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    if wants_json:
        return JsonResponse({"ok": True, "settings": _serialize_settings(row)})
    return redirect("dashboard")


@login_required
@require_POST
def psb_backup_prepare(request):
    """Start a background backup job (local download or server save) with progress stages."""
    try:
        org_id = (request.POST.get("organization_id") or "").strip()
        if not org_id.isdigit():
            return JsonResponse({"ok": False, "detail": "Choose a PSB."}, status=400)
        org = _require_owner_org(request, int(org_id))
        mode = (request.POST.get("mode") or "download").strip().lower()
        path = (request.POST.get("destination_path") or "").strip()
        if mode == "server":
            row = backup_settings_for(org)
            if path:
                row.destination_path = path[:500]
                row.save(update_fields=["destination_path", "updated_at"])
            path = row.destination_path
            if not path:
                return JsonResponse(
                    {
                        "ok": False,
                        "detail": "Server path is empty. To save on your PC, use Browse folder & save backup.",
                    },
                    status=400,
                )
        else:
            path = ""

        job_id = start_backup_prepare_job(
            organization_id=org.id,
            user_id=request.user.id,
            destination_path=path,
        )
        job = get_job(job_id) or {"job_id": job_id, "stage": "starting", "percent": 2, "label": "Starting backup"}
        return JsonResponse({"ok": True, "job_id": job_id, "job": job})
    except PermissionDenied as exc:
        return JsonResponse({"ok": False, "detail": str(exc) or "Owner access required."}, status=403)
    except Http404:
        return JsonResponse({"ok": False, "detail": "PSB not found."}, status=404)
    except Exception as exc:
        logger.exception("PSB backup prepare failed to start")
        return JsonResponse(
            {"ok": False, "detail": f"Could not start backup: {exc}"[:500]},
            status=500,
        )


@login_required
@require_GET
def psb_backup_job_status(request):
    job_id = (request.GET.get("job_id") or "").strip()
    if not job_id:
        return JsonResponse({"ok": False, "detail": "Missing job."}, status=400)
    job = get_job(job_id)
    if not job:
        return JsonResponse({"ok": False, "detail": "Job not found or expired."}, status=404)
    org_id = job.get("organization_id")
    if not org_id:
        return JsonResponse({"ok": False, "detail": "Invalid job."}, status=400)
    _require_owner_org(request, int(org_id))
    return JsonResponse({"ok": True, "job": job})


@login_required
@require_POST
def psb_backup_run_now(request):
    """Start a server-path backup job (progress via job status)."""
    try:
        org_id = (request.POST.get("organization_id") or "").strip()
        if not org_id.isdigit():
            return JsonResponse({"ok": False, "detail": "Choose a PSB."}, status=400)
        org = _require_owner_org(request, int(org_id))
        path = (request.POST.get("destination_path") or "").strip()
        row = backup_settings_for(org)
        if path:
            row.destination_path = path[:500]
            row.save(update_fields=["destination_path", "updated_at"])
        path = row.destination_path
        if not path:
            return JsonResponse(
                {
                    "ok": False,
                    "detail": "Server path is empty. To save on your PC, use Browse folder & save backup.",
                },
                status=400,
            )
        job_id = start_backup_prepare_job(
            organization_id=org.id,
            user_id=request.user.id,
            destination_path=path,
        )
        job = get_job(job_id) or {"job_id": job_id, "stage": "starting", "percent": 2, "label": "Starting backup"}
        return JsonResponse({"ok": True, "job_id": job_id, "job": job})
    except PermissionDenied as exc:
        return JsonResponse({"ok": False, "detail": str(exc) or "Owner access required."}, status=403)
    except Http404:
        return JsonResponse({"ok": False, "detail": "PSB not found."}, status=404)
    except Exception as exc:
        logger.exception("PSB backup run-now failed to start")
        return JsonResponse(
            {"ok": False, "detail": f"Could not start backup: {exc}"[:500]},
            status=500,
        )


@login_required
@require_GET
def psb_backup_job_download(request):
    """Stream a prepared zip for a ready download job."""
    job_id = (request.GET.get("job_id") or "").strip()
    if not job_id:
        messages.error(request, "Missing backup job.")
        return redirect("dashboard")
    job = get_job(job_id)
    if not job:
        messages.error(request, "Backup job expired. Start again.")
        return redirect("dashboard")
    org_id = job.get("organization_id")
    if not org_id:
        messages.error(request, "Invalid backup job.")
        return redirect("dashboard")
    _require_owner_org(request, int(org_id))
    popped = pop_job_file(job_id)
    if not popped:
        messages.error(request, "Backup file is not ready yet.")
        return redirect("dashboard")
    tmp_path, filename = popped
    try:
        handle = open(tmp_path, "rb")
        response = FileResponse(handle, as_attachment=True, filename=filename, content_type="application/zip")
        original_close = response.close

        def close_with_cleanup():
            try:
                original_close()
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        response.close = close_with_cleanup
        response["Cache-Control"] = "no-store, private"
        return response
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        logger.exception("PSB backup job download failed for job %s", job_id)
        messages.error(request, "Could not download the backup zip.")
        return redirect("dashboard")


@login_required
@require_GET
def psb_backup_download(request):
    """Legacy direct download (sync). Prefer prepare + job download for progress UI."""
    org_id = (request.GET.get("organization_id") or "").strip()
    if not org_id.isdigit():
        messages.error(request, "Choose a PSB.")
        return redirect("dashboard")
    org = _require_owner_org(request, int(org_id))
    tmp_path = None
    try:
        tmp_path, filename = build_backup_zip_temp_path(org)
        handle = open(tmp_path, "rb")
        response = FileResponse(handle, as_attachment=True, filename=filename, content_type="application/zip")
        original_close = response.close

        def close_with_cleanup():
            try:
                original_close()
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        response.close = close_with_cleanup
        response["Cache-Control"] = "no-store, private"
        return response
    except BackupError as exc:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        messages.error(request, str(exc))
        return redirect("dashboard")
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        logger.exception("PSB backup download failed for org %s", org.pk)
        messages.error(request, "Could not build the backup zip. Try again or check server logs.")
        return redirect("dashboard")
