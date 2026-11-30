"""Owner portal views for PSB backup settings, run-now, status, and zip download."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_POST

from .http import deny_access
from .insurance_permissions import is_org_owner, membership_for_org
from .models import Organization, OrganizationMembership
from .organization_backup_models import OrganizationBackupSettings
from .psb_folder_backup import (
    BackupError,
    backup_settings_for,
    build_readable_backup_zip,
    run_organization_backup,
)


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
def psb_backup_run_now(request):
    org_id = (request.POST.get("organization_id") or "").strip()
    if not org_id.isdigit():
        return JsonResponse({"ok": False, "detail": "Choose a PSB."}, status=400)
    org = _require_owner_org(request, int(org_id))
    path = (request.POST.get("destination_path") or "").strip()
    row = backup_settings_for(org)
    if path:
        row.destination_path = path[:500]
        row.save(update_fields=["destination_path", "updated_at"])
    if not row.destination_path:
        return JsonResponse({"ok": False, "detail": "Set a destination path first."}, status=400)

    from .tasks import run_psb_folder_backup

    run_psb_folder_backup.delay(org.id, request.user.id)
    row.refresh_from_db()
    return JsonResponse(
        {
            "ok": True,
            "detail": "Backup started. This page will refresh the status automatically.",
            "settings": _serialize_settings(backup_settings_for(org)),
        }
    )


@login_required
@require_GET
def psb_backup_download(request):
    org_id = (request.GET.get("organization_id") or "").strip()
    if not org_id.isdigit():
        messages.error(request, "Choose a PSB.")
        return redirect("dashboard")
    org = _require_owner_org(request, int(org_id))
    try:
        payload, filename = build_readable_backup_zip(org)
    except BackupError as exc:
        messages.error(request, str(exc))
        return redirect("dashboard")
    except Exception:
        messages.error(request, "Could not build the backup zip.")
        return redirect("dashboard")
    response = HttpResponse(payload, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "no-store, private"
    return response
