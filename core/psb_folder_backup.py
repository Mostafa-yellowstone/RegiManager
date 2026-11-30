"""Human-readable PSB backup tree with atomic overwrite.

Layout:
  <destination>/RegiManager-Backup/<PSB-Slug>/
    _meta/manifest.json
    _meta/data.json
    Clients/<Name>__<id>/...
    Spaces/...
    Staff/
    Organization/
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from django.db.models import FileField, ImageField
from django.utils.text import slugify

from .psb_backup import build_backup_payload

logger = logging.getLogger(__name__)

BACKUP_ROOT_NAME = "RegiManager-Backup"
STALE_LOCK_SECONDS = 2 * 60 * 60
MIN_FREE_BYTES_BUFFER = 50 * 1024 * 1024


class BackupError(Exception):
    """User-facing backup failure."""


def backup_settings_for(organization):
    from .organization_backup_models import OrganizationBackupSettings

    row, _ = OrganizationBackupSettings.objects.get_or_create(organization=organization)
    return row


def safe_segment(value: str, *, fallback: str = "item", max_len: int = 80) -> str:
    text = slugify(str(value or "").strip()) or fallback
    return text[:max_len]


def stable_backup_zip_name(organization) -> str:
    slug = safe_segment(organization.name, fallback=f"org-{organization.pk}")
    return f"psb-backup-{slug}.zip"


def org_backup_dirname(organization) -> str:
    return safe_segment(organization.name, fallback=f"org-{organization.pk}")


def _copy_field_file(file_value, dest: Path) -> int:
    if not file_value or not getattr(file_value, "name", None):
        return 0
    filename = Path(file_value.name).name
    if not filename:
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = dest.parent / filename
    try:
        file_value.open("rb")
        try:
            with open(target, "wb") as out:
                shutil.copyfileobj(file_value, out, length=1024 * 1024)
        finally:
            file_value.close()
        return target.stat().st_size
    except Exception:
        logger.exception("Backup could not copy %s", file_value.name)
        return 0


def _export_model_files(obj, folder: Path) -> tuple[int, int]:
    bytes_written = 0
    files = 0
    for field in obj.__class__._meta.local_fields:
        if not isinstance(field, (FileField, ImageField)):
            continue
        size = _copy_field_file(getattr(obj, field.name), folder / field.name / "file")
        if size:
            bytes_written += size
            files += 1
    return bytes_written, files


def _write_json(path: Path, payload) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, default=str)
    path.write_text(raw, encoding="utf-8")
    return path.stat().st_size


def estimate_backup_bytes(organization) -> int:
    """Rough size estimate without loading every file into memory."""
    from .psb_backup import EXPORT_MODELS, _register

    _register()
    total = 2 * 1024 * 1024  # JSON / overhead buffer
    try:
        if getattr(organization, "logo", None) and organization.logo.name:
            try:
                total += int(organization.logo.size or 0)
            except Exception:
                total += 512 * 1024
        for _label, collector in EXPORT_MODELS:
            qs = collector(organization)
            model = qs.model
            file_fields = [
                f.name
                for f in model._meta.local_fields
                if isinstance(f, (FileField, ImageField))
            ]
            if not file_fields:
                continue
            for obj in qs.iterator(chunk_size=200):
                for fname in file_fields:
                    value = getattr(obj, fname, None)
                    if not value or not getattr(value, "name", None):
                        continue
                    try:
                        total += int(value.size or 0)
                    except Exception:
                        total += 64 * 1024
    except Exception:
        logger.exception("Backup size estimate failed for org %s; using fallback", organization.pk)
        total = max(total, 100 * 1024 * 1024)
    return total


def preflight_destination(destination_path: str, *, estimated_bytes: int = 0) -> Path:
    raw = (destination_path or "").strip()
    if not raw:
        raise BackupError(
            "Set a server destination path first — or use “Save to this computer” to download the zip to your PC."
        )
    # Windows drive letters on a Linux VPS are not your desk PC.
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha() and os.name != "nt":
        raise BackupError(
            f"{raw} looks like a folder on your Windows PC. The server cannot write there. "
            "Use “Save to this computer” to download the zip, then save it to that drive yourself."
        )
    root = Path(raw).expanduser()
    if not root.is_absolute():
        raise BackupError(
            "Server destination path must be absolute on the server (for example /mnt/backups). "
            "To save on your PC, use “Save to this computer” instead."
        )
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"Could not create destination folder: {exc}") from exc
    if not os.access(root, os.W_OK):
        raise BackupError("Destination folder is not writable.")
    backup_root = root / BACKUP_ROOT_NAME
    try:
        backup_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"Could not create {BACKUP_ROOT_NAME}: {exc}") from exc
    if estimated_bytes:
        try:
            usage = shutil.disk_usage(str(backup_root))
            needed = estimated_bytes + MIN_FREE_BYTES_BUFFER
            if usage.free < needed:
                raise BackupError(
                    f"Not enough free disk space. Need about {needed // (1024 * 1024)} MB free."
                )
        except BackupError:
            raise
        except OSError:
            pass
    return backup_root


def _write_client_tree(organization, partial: Path) -> tuple[int, int]:
    from .models import (
        Client,
        EZPassClientDocument,
        InsurancePolicy,
        InsurancePolicyDocument,
        ServiceDocument,
        ServiceRecord,
    )

    bytes_written = 0
    files = 0
    clients = Client.objects.filter(organization=organization).order_by("last_name", "first_name", "id")
    for client in clients.iterator(chunk_size=100):
        folder = partial / "Clients" / f"{safe_segment(client.name, fallback='client')}__{client.id}"
        profile = {
            "id": client.id,
            "name": client.name,
            "email": client.email,
            "phone_number": getattr(client, "phone_number", "") or "",
            "created_at": getattr(client, "created_at", None),
        }
        bytes_written += _write_json(folder / "profile.json", profile)
        files += 1
        size, count = _export_model_files(client, folder / "documents")
        bytes_written += size
        files += count

        for record in ServiceRecord.objects.filter(organization=organization, vehicle__client=client):
            for doc in ServiceDocument.objects.filter(service_record=record):
                size, count = _export_model_files(doc, folder / "documents" / "services" / str(record.id))
                bytes_written += size
                files += count

        for policy in InsurancePolicy.objects.filter(organization=organization, client=client):
            policy_dir = folder / "Insurance" / f"{safe_segment(policy.policy_number, fallback='policy')}__{policy.id}"
            bytes_written += _write_json(
                policy_dir / "policy.json",
                {
                    "id": policy.id,
                    "policy_number": policy.policy_number,
                    "stage": policy.stage,
                    "status": policy.status,
                    "premium": str(policy.premium or 0),
                },
            )
            files += 1
            for doc in InsurancePolicyDocument.objects.filter(policy=policy):
                size, count = _export_model_files(doc, policy_dir / "documents")
                bytes_written += size
                files += count

        try:
            from .tlc_models import TLCPolicy, TLCPolicyDocument, TLCReceipt

            for policy in TLCPolicy.objects.filter(organization=organization, client=client):
                policy_dir = folder / "TLC" / f"{safe_segment(getattr(policy, 'policy_number', ''), fallback='tlc')}__{policy.id}"
                bytes_written += _write_json(policy_dir / "policy.json", {"id": policy.id})
                files += 1
                for doc in TLCPolicyDocument.objects.filter(policy=policy):
                    size, count = _export_model_files(doc, policy_dir / "documents")
                    bytes_written += size
                    files += count
                for receipt in TLCReceipt.objects.filter(policy=policy):
                    size, count = _export_model_files(receipt, policy_dir / "receipts")
                    bytes_written += size
                    files += count
        except Exception:
            logger.exception("TLC client export failed for client %s", client.id)

        # E-ZPass client docs are keyed by customer name, not a Client FK.
        client_name = (client.name or "").strip().lower()
        if client_name:
            for doc in EZPassClientDocument.objects.filter(organization=organization):
                if (doc.customer_name or "").strip().lower() != client_name:
                    continue
                size, count = _export_model_files(doc, folder / "EZPass")
                bytes_written += size
                files += count

    return bytes_written, files


def _write_spaces_tree(organization, partial: Path) -> tuple[int, int]:
    from .models import (
        AgencyLicense,
        AgencyLicenseDocument,
        BankAccount,
        BankTransaction,
        ClientIntake,
        EZPassBatch,
        EZPassClientDocument,
        InsuranceCompany,
        InsuranceCompanyDocument,
        KnowledgeHubMaterial,
        Space,
        SpaceDocumentRecord,
        SpaceImportantDocument,
    )

    bytes_written = 0
    files = 0
    spaces_root = partial / "Spaces"

    for intake in ClientIntake.objects.filter(organization=organization):
        size, count = _export_model_files(
            intake,
            spaces_root
            / "Intake"
            / f"{safe_segment(f'{intake.first_name}-{intake.last_name}', fallback='intake')}__{intake.id}",
        )
        bytes_written += size
        files += count

    for company in InsuranceCompany.objects.filter(organization=organization).order_by("name"):
        company_dir = spaces_root / "Insurance" / "Companies" / f"{safe_segment(company.name)}__{company.id}"
        bytes_written += _write_json(company_dir / "company.json", {"id": company.id, "name": company.name})
        files += 1
        for doc in InsuranceCompanyDocument.objects.filter(insurance_company=company):
            size, count = _export_model_files(doc, company_dir / "documents")
            bytes_written += size
            files += count

    for account in BankAccount.objects.filter(organization=organization):
        account_dir = spaces_root / "Insurance" / "Banking" / f"{safe_segment(account.account_name)}__{account.id}"
        for tx in BankTransaction.objects.filter(bank_account=account):
            size, count = _export_model_files(tx, account_dir / "attachments" / str(tx.id))
            bytes_written += size
            files += count

    for space in Space.objects.filter(organization=organization).order_by("label", "key"):
        space_dir = spaces_root / safe_segment(space.key or space.label or f"space-{space.id}")
        size, count = _export_model_files(space, space_dir / "branding")
        bytes_written += size
        files += count
        for row in SpaceDocumentRecord.objects.filter(space=space):
            size, count = _export_model_files(row, space_dir / "Documents" / str(row.id))
            bytes_written += size
            files += count
        for row in SpaceImportantDocument.objects.filter(space=space):
            size, count = _export_model_files(row, space_dir / "ImportantDocs" / str(row.id))
            bytes_written += size
            files += count
        for row in KnowledgeHubMaterial.objects.filter(space=space):
            size, count = _export_model_files(row, space_dir / "KnowledgeHub" / str(row.id))
            bytes_written += size
            files += count

    for batch in EZPassBatch.objects.filter(organization=organization):
        size, count = _export_model_files(batch, spaces_root / "EZPass" / "Batches" / str(batch.id))
        bytes_written += size
        files += count

    for doc in EZPassClientDocument.objects.filter(organization=organization):
        size, count = _export_model_files(
            doc,
            spaces_root
            / "EZPass"
            / "ClientDocs"
            / f"{safe_segment(doc.customer_name or 'customer')}__{doc.id}",
        )
        bytes_written += size
        files += count

    for license_row in AgencyLicense.objects.filter(organization=organization):
        label = getattr(license_row, "title", None) or getattr(license_row, "name", None) or f"license-{license_row.id}"
        lic_dir = spaces_root / "Licenses" / f"{safe_segment(label, fallback='license')}__{license_row.id}"
        for doc in AgencyLicenseDocument.objects.filter(license=license_row):
            size, count = _export_model_files(doc, lic_dir)
            bytes_written += size
            files += count

    # Orphan TLC policies (no client) still belong in Spaces.
    try:
        from .tlc_models import TLCPolicy, TLCPolicyDocument, TLCReceipt

        for policy in TLCPolicy.objects.filter(organization=organization, client__isnull=True):
            policy_dir = (
                spaces_root
                / "TLC"
                / "Unassigned"
                / f"{safe_segment(getattr(policy, 'policy_number', ''), fallback='tlc')}__{policy.id}"
            )
            bytes_written += _write_json(policy_dir / "policy.json", {"id": policy.id})
            files += 1
            for doc in TLCPolicyDocument.objects.filter(policy=policy):
                size, count = _export_model_files(doc, policy_dir / "documents")
                bytes_written += size
                files += count
            for receipt in TLCReceipt.objects.filter(policy=policy):
                size, count = _export_model_files(receipt, policy_dir / "receipts")
                bytes_written += size
                files += count
    except Exception:
        logger.exception("TLC unassigned export failed for org %s", organization.id)

    return bytes_written, files


def _write_staff_and_org(organization, partial: Path) -> tuple[int, int]:
    from .models import OrganizationMembership

    bytes_written = 0
    files = 0
    org_dir = partial / "Organization"
    size, count = _export_model_files(organization, org_dir)
    bytes_written += size
    files += count
    bytes_written += _write_json(
        org_dir / "organization.json",
        {
            "id": organization.id,
            "name": organization.name,
            "city": organization.city,
            "state": organization.state,
            "email": organization.email,
            "psbc_license": organization.psbc_license,
        },
    )
    files += 1

    for membership in OrganizationMembership.objects.filter(organization=organization).select_related("user"):
        person = membership.user.get_full_name() or membership.user.username
        member_dir = partial / "Staff" / f"{safe_segment(person)}__{membership.id}"
        bytes_written += _write_json(
            member_dir / "membership.json",
            {
                "id": membership.id,
                "role": membership.role,
                "username": membership.user.username,
                "is_active": membership.is_active,
            },
        )
        files += 1
        size, count = _export_model_files(membership, member_dir / "files")
        bytes_written += size
        files += count
    return bytes_written, files


def write_full_backup_zip_file(organization, zip_path: Path, on_progress=None) -> dict:
    """
    Build the complete PSB backup zip (same payload as a download):
    manifest.json + data.json + all media files.
    Optional on_progress(stage, percent=None, **extra) for UI roadmaps.
    """
    def _progress(stage: str, percent: int | None = None, **extra):
        if callable(on_progress):
            try:
                on_progress(stage, percent, **extra)
            except Exception:
                logger.exception("Backup progress callback failed")

    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    _progress("collecting", 10)
    manifest, data, media_files = build_backup_payload(organization)
    manifest = dict(manifest)
    manifest["layout"] = "download-zip-v1"
    _progress("packing", 30, files_total=len(media_files))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, default=str))
        zf.writestr("data.json", json.dumps(data, indent=2, default=str))
        total = max(len(media_files), 1)
        for index, (arcname, content) in enumerate(media_files, start=1):
            zf.writestr(arcname, content)
            if index == 1 or index == total or index % 25 == 0:
                pct = 30 + int(60 * (index / total))
                _progress("packing", pct, files_done=index, files_total=total)
    size = zip_path.stat().st_size
    _progress("ready", 95, bytes=size, files=2 + len(media_files))
    return {
        "path": str(zip_path),
        "bytes": size,
        "files": 2 + len(media_files),
        "manifest": manifest,
    }


def write_organization_backup_tree(organization, destination_path: str) -> dict:
    """
    Compatibility helper: still builds a readable folder tree under
    destination_path/RegiManager-Backup/<slug>/. Prefer save_backup_zip_to_destination
    for run-now / automation.
    """
    estimated = estimate_backup_bytes(organization)
    backup_root = preflight_destination(destination_path, estimated_bytes=estimated)
    slug = org_backup_dirname(organization)
    final_dir = backup_root / slug
    partial_dir = backup_root / f"{slug}.partial"
    if partial_dir.exists():
        shutil.rmtree(partial_dir, ignore_errors=True)
    partial_dir.mkdir(parents=True, exist_ok=True)

    bytes_written = 0
    files = 0
    try:
        manifest, data, _media = build_backup_payload(organization)
        manifest = dict(manifest)
        manifest["layout"] = "folder-tree-v1"
        manifest["destination"] = str(final_dir)
        bytes_written += _write_json(partial_dir / "_meta" / "manifest.json", manifest)
        bytes_written += _write_json(partial_dir / "_meta" / "data.json", data)
        files += 2

        size, count = _write_client_tree(organization, partial_dir)
        bytes_written += size
        files += count
        size, count = _write_spaces_tree(organization, partial_dir)
        bytes_written += size
        files += count
        size, count = _write_staff_and_org(organization, partial_dir)
        bytes_written += size
        files += count

        if final_dir.exists():
            shutil.rmtree(final_dir)
        partial_dir.rename(final_dir)
    except Exception:
        shutil.rmtree(partial_dir, ignore_errors=True)
        raise

    return {
        "path": str(final_dir),
        "bytes": bytes_written,
        "files": files,
        "manifest": manifest,
    }


def save_backup_zip_to_destination(organization, destination_path: str) -> dict:
    """
    Build the full downloadable backup zip, then place it at the configured path:
      <destination>/RegiManager-Backup/psb-backup-<slug>.zip
    Writes to a .partial file first and only replaces the previous zip on success.
    """
    estimated = estimate_backup_bytes(organization)
    backup_root = preflight_destination(destination_path, estimated_bytes=estimated)
    filename = stable_backup_zip_name(organization)
    final_zip = backup_root / filename
    partial_zip = backup_root / f"{filename}.partial"
    if partial_zip.exists():
        partial_zip.unlink()
    try:
        result = write_full_backup_zip_file(organization, partial_zip)
        if final_zip.exists():
            final_zip.unlink()
        partial_zip.rename(final_zip)
        result["path"] = str(final_zip)
        result["manifest"] = dict(result["manifest"])
        result["manifest"]["destination"] = str(final_zip)
        return result
    except Exception:
        if partial_zip.exists():
            partial_zip.unlink(missing_ok=True)
        raise


def build_readable_backup_zip(organization) -> tuple[bytes, str]:
    """Build the same full backup zip used for download and path saves (in-memory)."""
    fd, name = tempfile.mkstemp(prefix="psb-backup-", suffix=".zip")
    os.close(fd)
    zip_path = Path(name)
    try:
        write_full_backup_zip_file(organization, zip_path)
        return zip_path.read_bytes(), stable_backup_zip_name(organization)
    finally:
        zip_path.unlink(missing_ok=True)


def build_backup_zip_temp_path(organization) -> tuple[Path, str]:
    """
    Write the full backup zip to a temp file and return (path, download_filename).
    Caller must delete the path when finished streaming.
    """
    fd, name = tempfile.mkstemp(prefix="psb-backup-", suffix=".zip")
    os.close(fd)
    zip_path = Path(name)
    try:
        write_full_backup_zip_file(organization, zip_path)
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    return zip_path, stable_backup_zip_name(organization)


def try_acquire_backup_lock(settings_row, *, user=None) -> bool:
    from django.utils import timezone as dj_tz

    from .organization_backup_models import OrganizationBackupSettings

    now = dj_tz.now()
    settings_row.refresh_from_db()
    if settings_row.last_status == OrganizationBackupSettings.Status.RUNNING and settings_row.last_started_at:
        age = (now - settings_row.last_started_at).total_seconds()
        if age < STALE_LOCK_SECONDS:
            return False
    settings_row.last_status = OrganizationBackupSettings.Status.RUNNING
    settings_row.last_started_at = now
    settings_row.last_error = ""
    settings_row.last_run_by = user
    settings_row.save(
        update_fields=["last_status", "last_started_at", "last_error", "last_run_by", "updated_at"]
    )
    return True


def mark_backup_result(settings_row, *, ok: bool, path: str = "", bytes_written: int = 0, files: int = 0, error: str = ""):
    from django.utils import timezone as dj_tz

    from .organization_backup_models import OrganizationBackupSettings

    settings_row.last_finished_at = dj_tz.now()
    settings_row.last_status = (
        OrganizationBackupSettings.Status.SUCCESS if ok else OrganizationBackupSettings.Status.FAILED
    )
    settings_row.last_bytes = int(bytes_written or 0)
    settings_row.last_file_count = int(files or 0)
    settings_row.last_error = (error or "")[:2000]
    if ok and path:
        # Keep the configured root; result path is recorded in the error/message field lightly.
        pass
    settings_row.save(
        update_fields=[
            "last_finished_at",
            "last_status",
            "last_bytes",
            "last_file_count",
            "last_error",
            "updated_at",
        ]
    )


def run_organization_backup(organization, *, user=None, force_path: str | None = None) -> dict:
    """Build the full backup zip (download package) and place it at the destination path."""
    settings_row = backup_settings_for(organization)
    path = (force_path if force_path is not None else settings_row.destination_path) or ""
    if not try_acquire_backup_lock(settings_row, user=user):
        raise BackupError("A backup is already running for this PSB. Try again later.")
    try:
        result = save_backup_zip_to_destination(organization, path)
        mark_backup_result(
            settings_row,
            ok=True,
            path=result["path"],
            bytes_written=result["bytes"],
            files=result["files"],
            error=f"Saved zip to {result['path']}",
        )
        return result
    except BackupError as exc:
        mark_backup_result(settings_row, ok=False, error=str(exc))
        raise
    except Exception as exc:
        logger.exception("PSB backup failed for org %s", organization.pk)
        mark_backup_result(settings_row, ok=False, error=str(exc)[:2000])
        raise BackupError(f"Backup failed: {exc}") from exc
