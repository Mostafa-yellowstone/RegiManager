"""Background prepare jobs for PSB backup zip with progress stages."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import uuid
from pathlib import Path

from django.core.cache import cache
from django.db import close_old_connections

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 60 * 60
STAGE_LABELS = {
    "starting": "Starting backup",
    "collecting": "Collecting records & documents",
    "packing": "Packing files into zip",
    "saving": "Saving zip to server path",
    "ready": "Ready — saving to your folder",
    "success": "Backup complete",
    "failed": "Backup failed",
}
ROADMAP_STAGES = ("starting", "collecting", "packing", "ready", "success")


def job_cache_key(job_id: str) -> str:
    return f"psb-backup-job:{job_id}"


def get_job(job_id: str) -> dict | None:
    data = cache.get(job_cache_key(job_id))
    return data if isinstance(data, dict) else None


def _set_job(job_id: str, **fields):
    key = job_cache_key(job_id)
    current = cache.get(key) or {}
    if not isinstance(current, dict):
        current = {}
    current.update(fields)
    stage = current.get("stage") or "starting"
    current["label"] = STAGE_LABELS.get(stage, current.get("label") or stage)
    current["roadmap"] = list(ROADMAP_STAGES)
    cache.set(key, current, timeout=JOB_TTL_SECONDS)


def start_backup_prepare_job(*, organization_id: int, user_id: int | None = None, destination_path: str = "") -> str:
    """Start a background zip build. Returns job_id for polling."""
    job_id = uuid.uuid4().hex
    _set_job(
        job_id,
        organization_id=organization_id,
        user_id=user_id,
        destination_path=(destination_path or "").strip(),
        stage="starting",
        percent=2,
        error="",
        file_path="",
        filename="",
        bytes=0,
        files=0,
        id=job_id,
    )
    job_kwargs = {
        "job_id": job_id,
        "organization_id": organization_id,
        "user_id": user_id,
        "destination_path": (destination_path or "").strip(),
    }
    # SQLite (tests/local) locks if another thread writes; run inline there.
    from django.db import connection

    if connection.vendor == "sqlite":
        _run_prepare_job(**job_kwargs)
    else:
        thread = threading.Thread(
            target=_run_prepare_job,
            kwargs=job_kwargs,
            daemon=True,
            name=f"psb-backup-{job_id[:8]}",
        )
        thread.start()
    return job_id


def _run_prepare_job(*, job_id: str, organization_id: int, user_id: int | None, destination_path: str):
    close_old_connections()
    tmp_path = None
    try:
        from django.contrib.auth import get_user_model

        from .models import Organization
        from .psb_folder_backup import (
            BackupError,
            backup_settings_for,
            estimate_backup_bytes,
            mark_backup_result,
            preflight_destination,
            stable_backup_zip_name,
            try_acquire_backup_lock,
            write_full_backup_zip_file,
        )

        org = Organization.objects.filter(id=organization_id).first()
        if org is None:
            _set_job(job_id, stage="failed", percent=100, error="PSB not found.")
            return

        user = None
        if user_id:
            user = get_user_model().objects.filter(id=user_id).first()

        def on_progress(stage: str, percent: int | None = None, **extra):
            payload = {"stage": stage}
            if percent is not None:
                payload["percent"] = max(0, min(100, int(percent)))
            # Keep only serializable extras.
            for key in ("files_done", "files_total", "bytes", "files"):
                if key in extra:
                    payload[key] = extra[key]
            _set_job(job_id, **payload)

        on_progress("collecting", 8)

        if destination_path:
            settings_row = backup_settings_for(org)
            if not try_acquire_backup_lock(settings_row, user=user):
                raise BackupError("A backup is already running for this PSB. Try again later.")
            try:
                estimated = estimate_backup_bytes(org)
                backup_root = preflight_destination(destination_path, estimated_bytes=estimated)
                filename = stable_backup_zip_name(org)
                final_zip = backup_root / filename
                partial_zip = backup_root / f"{filename}.partial"
                if partial_zip.exists():
                    partial_zip.unlink()
                on_progress("packing", 40)
                result = write_full_backup_zip_file(org, partial_zip, on_progress=on_progress)
                on_progress("saving", 92)
                if final_zip.exists():
                    final_zip.unlink()
                partial_zip.rename(final_zip)
                mark_backup_result(
                    settings_row,
                    ok=True,
                    path=str(final_zip),
                    bytes_written=result["bytes"],
                    files=result["files"],
                    error=f"Saved zip to {final_zip}",
                )
                _set_job(
                    job_id,
                    stage="success",
                    percent=100,
                    file_path=str(final_zip),
                    filename=filename,
                    bytes=result["bytes"],
                    files=result["files"],
                    error=f"Saved zip to {final_zip}",
                )
            except Exception as exc:
                mark_backup_result(settings_row, ok=False, error=str(exc)[:2000])
                raise
            return

        fd, name = tempfile.mkstemp(prefix="psb-backup-", suffix=".zip")
        os.close(fd)
        tmp_path = Path(name)
        filename = stable_backup_zip_name(org)
        result = write_full_backup_zip_file(org, tmp_path, on_progress=on_progress)
        _set_job(
            job_id,
            stage="ready",
            percent=100,
            file_path=str(tmp_path),
            filename=filename,
            bytes=result["bytes"],
            files=result["files"],
            error="",
        )
        tmp_path = None
    except Exception as exc:
        logger.exception("PSB backup prepare job %s failed", job_id)
        if tmp_path and Path(tmp_path).exists():
            try:
                Path(tmp_path).unlink()
            except OSError:
                pass
        _set_job(job_id, stage="failed", percent=100, error=str(exc)[:2000], file_path="")
    finally:
        close_old_connections()


def pop_job_file(job_id: str) -> tuple[Path, str] | None:
    """Return (path, filename) for a ready download job."""
    data = get_job(job_id)
    if not data or data.get("stage") not in {"ready", "success"}:
        return None
    path = (data.get("file_path") or "").strip()
    filename = (data.get("filename") or "").strip() or "psb-backup.zip"
    if not path or not Path(path).is_file():
        return None
    # Mark success and clear path after handoff so cleanup is owned by the response.
    _set_job(job_id, stage="success", file_path="")
    return Path(path), filename
