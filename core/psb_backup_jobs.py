"""Background prepare jobs for PSB backup zip with progress stages.

Job state lives only on the local filesystem so progress never blocks on Redis
timeouts (which caused gateway 502 / "Server error while starting backup").
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import uuid
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections

logger = logging.getLogger(__name__)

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


def _job_dir() -> Path:
    configured = (getattr(settings, "PSB_BACKUP_JOB_DIR", "") or "").strip()
    if configured:
        root = Path(configured)
    else:
        # Prefer project-local folder so all gunicorn workers share the same path.
        base = Path(getattr(settings, "BASE_DIR", tempfile.gettempdir()))
        root = base / "tmp" / "psb-backup-jobs"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _job_path(job_id: str) -> Path:
    safe = "".join(ch for ch in (job_id or "") if ch.isalnum())
    if not safe:
        safe = "invalid"
    return _job_dir() / f"{safe}.json"


def get_job(job_id: str) -> dict | None:
    path = _job_path(job_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        logger.exception("Could not read backup job file %s", path)
        return None


def _set_job(job_id: str, **fields):
    current = get_job(job_id) or {}
    if not isinstance(current, dict):
        current = {}
    current.update(fields)
    stage = current.get("stage") or "starting"
    if "label" not in fields or not fields.get("label"):
        current["label"] = STAGE_LABELS.get(stage, current.get("label") or stage)
    current["roadmap"] = list(ROADMAP_STAGES)
    current["id"] = job_id
    path = _job_path(job_id)
    tmp = path.with_suffix(".json.tmp")
    raw = json.dumps(current, default=str)
    try:
        tmp.write_text(raw, encoding="utf-8")
        tmp.replace(path)
    except Exception:
        logger.exception("Could not persist backup job file for %s", job_id)
        try:
            path.write_text(raw, encoding="utf-8")
        except Exception:
            logger.exception("Fallback write failed for backup job %s", job_id)
    return current


def _start_prepare_thread(**job_kwargs):
    thread = threading.Thread(
        target=_run_prepare_job,
        kwargs=job_kwargs,
        daemon=True,
        name=f"psb-backup-{str(job_kwargs.get('job_id', ''))[:8]}",
    )
    thread.start()
    return thread


def start_backup_prepare_job(*, organization_id: int, user_id: int | None = None, destination_path: str = "") -> str:
    """
    Start a zip build and return job_id immediately for roadmap polling.

    Always runs in a local background thread (not Celery). Queuing to Celery left
    jobs stuck at "starting 2%" whenever the worker was down or not consuming.
    """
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
        label=STAGE_LABELS["starting"],
        heartbeat_at="",
    )
    job_kwargs = {
        "job_id": job_id,
        "organization_id": organization_id,
        "user_id": user_id,
        "destination_path": (destination_path or "").strip(),
    }
    # Unit tests only: run synchronously so assertions can read the finished job.
    if bool(getattr(settings, "PSB_BACKUP_INLINE_JOBS", False)):
        _run_prepare_job(**job_kwargs)
        return job_id

    _start_prepare_thread(**job_kwargs)
    return job_id


def _run_prepare_job(*, job_id: str, organization_id: int, user_id: int | None, destination_path: str):
    close_old_connections()
    tmp_path = None
    stop_heartbeat = threading.Event()
    try:
        from django.contrib.auth import get_user_model
        from django.utils import timezone as dj_tz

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

        # Immediate heartbeat so the roadmap leaves 2% even before DB work starts.
        _set_job(
            job_id,
            stage="starting",
            percent=4,
            label="Backup worker started…",
            heartbeat_at=dj_tz.now().isoformat(),
            alive=True,
        )

        org = Organization.objects.filter(id=organization_id).first()
        if org is None:
            _set_job(job_id, stage="failed", percent=100, error="PSB not found.", label=STAGE_LABELS["failed"], alive=False)
            return

        user = None
        if user_id:
            user = get_user_model().objects.filter(id=user_id).first()

        def on_progress(stage: str, percent: int | None = None, **extra):
            payload = {
                "stage": stage,
                "label": STAGE_LABELS.get(stage, stage),
                "heartbeat_at": dj_tz.now().isoformat(),
                "alive": True,
            }
            if percent is not None:
                payload["percent"] = max(0, min(100, int(percent)))
            for key in ("files_done", "files_total", "bytes", "files"):
                if key in extra:
                    payload[key] = extra[key]
            _set_job(job_id, **payload)

        def _heartbeat_loop():
            soft = 10
            while not stop_heartbeat.wait(1.5):
                current = get_job(job_id) or {}
                stage = current.get("stage") or "starting"
                if stage in {"ready", "success", "failed"}:
                    break
                soft = min(int(current.get("percent") or soft) + 1, 34 if stage in {"starting", "collecting"} else 78)
                _set_job(
                    job_id,
                    heartbeat_at=dj_tz.now().isoformat(),
                    alive=True,
                    percent=max(int(current.get("percent") or 0), soft),
                    label=current.get("label") or STAGE_LABELS.get(stage, stage),
                    stage=stage,
                )

        threading.Thread(
            target=_heartbeat_loop,
            daemon=True,
            name=f"psb-backup-hb-{job_id[:8]}",
        ).start()

        on_progress("starting", 6)
        on_progress("collecting", 10)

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
                stop_heartbeat.set()
                _set_job(
                    job_id,
                    stage="success",
                    percent=100,
                    file_path=str(final_zip),
                    filename=filename,
                    bytes=result["bytes"],
                    files=result["files"],
                    error=f"Saved zip to {final_zip}",
                    label=STAGE_LABELS["success"],
                    alive=False,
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
        stop_heartbeat.set()
        _set_job(
            job_id,
            stage="ready",
            percent=100,
            file_path=str(tmp_path),
            filename=filename,
            bytes=result["bytes"],
            files=result["files"],
            error="",
            label=STAGE_LABELS["ready"],
            alive=False,
        )
        tmp_path = None
    except Exception as exc:
        logger.exception("PSB backup prepare job %s failed", job_id)
        if tmp_path and Path(tmp_path).exists():
            try:
                Path(tmp_path).unlink()
            except OSError:
                pass
        stop_heartbeat.set()
        _set_job(
            job_id,
            stage="failed",
            percent=100,
            error=str(exc)[:2000],
            file_path="",
            label=STAGE_LABELS["failed"],
            alive=False,
        )
    finally:
        stop_heartbeat.set()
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
    _set_job(job_id, stage="success", file_path="", label=STAGE_LABELS["success"])
    return Path(path), filename
