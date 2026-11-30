"""Comprehensive PSB backup (restore package + per-client readable tree).

Zip / folder layout:
  manifest.json + data.json + media/...   (admin restore)
  Clients/<Client True Name>/...          (documents named by title/custom_name)
  Spaces/... Staff/... Organization/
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
    """Filesystem-safe folder/file segment preserving readable words."""
    raw = str(value or "").strip()
    if not raw:
        return fallback[:max_len]
    # Keep letters/numbers/spaces/dashes/underscores/dots; collapse others.
    cleaned = []
    for ch in raw:
        if ch.isalnum() or ch in {" ", "-", "_", ".", "(", ")", "&", "'"}:
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    text = " ".join("".join(cleaned).split()).strip(" .")
    text = text.replace("/", "-").replace("\\", "-")
    if not text:
        text = slugify(raw) or fallback
    return text[:max_len]


def stable_backup_zip_name(organization) -> str:
    slug = slugify(organization.name) or f"org-{organization.pk}"
    return f"psb-backup-{slug}.zip"


def org_backup_dirname(organization) -> str:
    return safe_segment(organization.name, fallback=f"org-{organization.pk}")


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    parent = path.parent
    for i in range(2, 5000):
        candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
    return parent / f"{stem}-{os.getpid()}{suffix}"


def _preferred_object_title(obj) -> str:
    for attr in ("display_name", "title", "custom_name", "original_name", "name", "label"):
        if hasattr(obj, attr):
            value = getattr(obj, attr)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    value = ""
            text = str(value or "").strip()
            if text:
                return text
    if hasattr(obj, "get_document_type_display"):
        try:
            return str(obj.get_document_type_display())
        except Exception:
            pass
    return obj.__class__.__name__


def _copy_field_file(file_value, dest_file: Path) -> int:
    """Copy a FileField/ImageField to dest_file (full path including filename)."""
    if not file_value or not getattr(file_value, "name", None):
        return 0
    dest_file = Path(dest_file)
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    target = _unique_path(dest_file)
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


def _export_model_files(obj, folder: Path, *, preferred_name: str = "") -> tuple[int, int]:
    """
    Export FileField/ImageField values using the system's true document name
    (title / custom_name / original_name / display_name), not opaque storage IDs.
    """
    bytes_written = 0
    files = 0
    base_title = safe_segment(preferred_name or _preferred_object_title(obj), fallback="document")
    for field in obj.__class__._meta.local_fields:
        if not isinstance(field, (FileField, ImageField)):
            continue
        file_value = getattr(obj, field.name)
        if not file_value or not getattr(file_value, "name", None):
            continue
        original = Path(file_value.name).name
        ext = Path(original).suffix or ""
        # Prefer true name + original extension.
        filename = f"{base_title}{ext}" if ext else base_title
        # If multiple file fields exist on one model, disambiguate with field label.
        file_fields = [
            f.name for f in obj.__class__._meta.local_fields if isinstance(f, (FileField, ImageField))
        ]
        if len(file_fields) > 1:
            filename = f"{base_title} - {safe_segment(field.verbose_name or field.name)}{ext}"
        size = _copy_field_file(file_value, folder / filename)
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


def _client_folder_name(client, used: set[str]) -> str:
    base = safe_segment(getattr(client, "name", None) or f"{client.last_name} {client.first_name}", fallback="client")
    name = base
    if name.lower() in used:
        name = f"{base} ({client.id})"
    used.add(name.lower())
    return name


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
    used_names: set[str] = set()
    clients = Client.objects.filter(organization=organization).order_by("last_name", "first_name", "id")
    for client in clients.iterator(chunk_size=100):
        folder = partial / "Clients" / _client_folder_name(client, used_names)
        profile = {
            "id": client.id,
            "name": client.name,
            "email": client.email,
            "phone_number": getattr(client, "phone_number", "") or "",
            "created_at": getattr(client, "created_at", None),
        }
        bytes_written += _write_json(folder / "profile.json", profile)
        files += 1
        # Client-level docs (MV-82 etc.) using true field/document names.
        size, count = _export_model_files(client, folder / "Documents", preferred_name=client.name)
        bytes_written += size
        files += count

        for record in ServiceRecord.objects.filter(organization=organization, vehicle__client=client):
            service_type = (
                record.get_service_type_display()
                if hasattr(record, "get_service_type_display")
                else record.service_type
            )
            service_label = safe_segment(
                getattr(record, "receipt_number", None)
                or f"{service_type} {getattr(record, 'transaction_date', '')}".strip(),
                fallback="service",
            )
            service_dir = folder / "Services" / service_label
            for doc in ServiceDocument.objects.filter(service_record=record):
                size, count = _export_model_files(
                    doc,
                    service_dir,
                    preferred_name=getattr(doc, "display_name", None) or getattr(doc, "custom_name", "") or doc.document_type,
                )
                bytes_written += size
                files += count

        for policy in InsurancePolicy.objects.filter(organization=organization, client=client):
            policy_label = safe_segment(policy.policy_number or "policy", fallback="policy")
            policy_dir = folder / "Insurance" / policy_label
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
                size, count = _export_model_files(
                    doc,
                    policy_dir / "Documents",
                    preferred_name=doc.title or "insurance-document",
                )
                bytes_written += size
                files += count

        try:
            from .tlc_models import TLCPolicy, TLCPolicyDocument, TLCReceipt

            for policy in TLCPolicy.objects.filter(organization=organization, client=client):
                policy_label = safe_segment(getattr(policy, "policy_number", None) or "tlc-policy", fallback="tlc-policy")
                policy_dir = folder / "TLC" / policy_label
                bytes_written += _write_json(policy_dir / "policy.json", {"id": policy.id, "policy_number": getattr(policy, "policy_number", "")})
                files += 1
                for doc in TLCPolicyDocument.objects.filter(policy=policy):
                    size, count = _export_model_files(
                        doc,
                        policy_dir / "Documents",
                        preferred_name=_preferred_object_title(doc),
                    )
                    bytes_written += size
                    files += count
                for receipt in TLCReceipt.objects.filter(policy=policy):
                    size, count = _export_model_files(
                        receipt,
                        policy_dir / "Receipts",
                        preferred_name=_preferred_object_title(receipt),
                    )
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
                size, count = _export_model_files(
                    doc,
                    folder / "EZPass",
                    preferred_name=doc.title or doc.original_name or "ezpass-document",
                )
                bytes_written += size
                files += count

    return bytes_written, files


def _folder_label(value: str, used: set[str], *, fallback: str = "item") -> str:
    base = safe_segment(value, fallback=fallback)
    name = base
    if name.lower() in used:
        n = 2
        while f"{base} ({n})".lower() in used:
            n += 1
        name = f"{base} ({n})"
    used.add(name.lower())
    return name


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
    used_intake: set[str] = set()
    used_companies: set[str] = set()
    used_accounts: set[str] = set()
    used_spaces: set[str] = set()
    used_ezpass: set[str] = set()
    used_licenses: set[str] = set()
    used_tlc: set[str] = set()

    for intake in ClientIntake.objects.filter(organization=organization):
        label = _folder_label(
            f"{intake.first_name} {intake.last_name}".strip() or "intake",
            used_intake,
            fallback="intake",
        )
        size, count = _export_model_files(intake, spaces_root / "Intake" / label)
        bytes_written += size
        files += count

    for company in InsuranceCompany.objects.filter(organization=organization).order_by("name"):
        company_dir = spaces_root / "Insurance" / "Companies" / _folder_label(company.name, used_companies, fallback="company")
        bytes_written += _write_json(company_dir / "company.json", {"id": company.id, "name": company.name})
        files += 1
        for doc in InsuranceCompanyDocument.objects.filter(insurance_company=company):
            size, count = _export_model_files(
                doc,
                company_dir / "Documents",
                preferred_name=doc.title or "company-document",
            )
            bytes_written += size
            files += count

    for account in BankAccount.objects.filter(organization=organization):
        account_dir = (
            spaces_root
            / "Insurance"
            / "Banking"
            / _folder_label(account.account_name or "account", used_accounts, fallback="account")
        )
        for tx in BankTransaction.objects.filter(bank_account=account):
            size, count = _export_model_files(
                tx,
                account_dir / "Attachments",
                preferred_name=_preferred_object_title(tx),
            )
            bytes_written += size
            files += count

    for space in Space.objects.filter(organization=organization).order_by("label", "key"):
        space_dir = spaces_root / _folder_label(
            space.label or space.key or f"space-{space.id}",
            used_spaces,
            fallback="space",
        )
        size, count = _export_model_files(space, space_dir / "Branding")
        bytes_written += size
        files += count
        for row in SpaceDocumentRecord.objects.filter(space=space):
            size, count = _export_model_files(
                row,
                space_dir / "Documents",
                preferred_name=_preferred_object_title(row),
            )
            bytes_written += size
            files += count
        for row in SpaceImportantDocument.objects.filter(space=space):
            size, count = _export_model_files(
                row,
                space_dir / "Important Docs",
                preferred_name=_preferred_object_title(row),
            )
            bytes_written += size
            files += count
        for row in KnowledgeHubMaterial.objects.filter(space=space):
            size, count = _export_model_files(
                row,
                space_dir / "Knowledge Hub",
                preferred_name=_preferred_object_title(row),
            )
            bytes_written += size
            files += count

    for batch in EZPassBatch.objects.filter(organization=organization):
        size, count = _export_model_files(
            batch,
            spaces_root / "EZPass" / "Batches" / _folder_label(_preferred_object_title(batch), used_ezpass, fallback="batch"),
            preferred_name=_preferred_object_title(batch),
        )
        bytes_written += size
        files += count

    for doc in EZPassClientDocument.objects.filter(organization=organization):
        size, count = _export_model_files(
            doc,
            spaces_root
            / "EZPass"
            / "Client Docs"
            / _folder_label(doc.customer_name or "customer", used_ezpass, fallback="customer"),
            preferred_name=doc.title or doc.original_name or "ezpass-document",
        )
        bytes_written += size
        files += count

    for license_row in AgencyLicense.objects.filter(organization=organization):
        label = getattr(license_row, "title", None) or getattr(license_row, "name", None) or f"license-{license_row.id}"
        lic_dir = spaces_root / "Licenses" / _folder_label(label, used_licenses, fallback="license")
        for doc in AgencyLicenseDocument.objects.filter(license=license_row):
            size, count = _export_model_files(
                doc,
                lic_dir,
                preferred_name=_preferred_object_title(doc),
            )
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
                / _folder_label(getattr(policy, "policy_number", None) or "tlc", used_tlc, fallback="tlc")
            )
            bytes_written += _write_json(policy_dir / "policy.json", {"id": policy.id})
            files += 1
            for doc in TLCPolicyDocument.objects.filter(policy=policy):
                size, count = _export_model_files(
                    doc,
                    policy_dir / "Documents",
                    preferred_name=_preferred_object_title(doc),
                )
                bytes_written += size
                files += count
            for receipt in TLCReceipt.objects.filter(policy=policy):
                size, count = _export_model_files(
                    receipt,
                    policy_dir / "Receipts",
                    preferred_name=_preferred_object_title(receipt),
                )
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

    used_staff: set[str] = set()
    for membership in OrganizationMembership.objects.filter(organization=organization).select_related("user"):
        person = membership.user.get_full_name() or membership.user.username
        member_dir = partial / "Staff" / _folder_label(person, used_staff, fallback="staff")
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
    Build the comprehensive PSB backup zip used by portal + admin:

      manifest.json + data.json + media/...   (disaster-recovery restore)
      Clients/<Client Name>/...               (per-client readable tree)
      Spaces/... Staff/... Organization/...

    Document files use true system names (title/custom_name/original_name), not storage IDs.
    """
    def _progress(stage: str, percent: int | None = None, **extra):
        if callable(on_progress):
            try:
                on_progress(stage, percent, **extra)
            except Exception:
                logger.exception("Backup progress callback failed")

    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="psb-backup-tree-"))
    try:
        _progress("collecting", 8)
        manifest, data, media_files = build_backup_payload(organization)
        _progress("collecting", 18, files_total=len(media_files))
        manifest = dict(manifest)
        manifest["layout"] = "comprehensive-v2"
        manifest["includes"] = ["restore-package", "per-client-tree", "spaces-tree"]

        # Root restore package (compatible with existing admin restore).
        _write_json(staging / "manifest.json", manifest)
        _write_json(staging / "data.json", data)
        media_total = max(len(media_files), 1)
        for media_index, (arcname, content) in enumerate(media_files, start=1):
            target = staging / arcname
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            if media_index == 1 or media_index == media_total or media_index % 20 == 0:
                pct = 18 + int(14 * (media_index / media_total))
                _progress("collecting", pct, files_done=media_index, files_total=media_total)

        _progress("packing", 35, files_total=len(media_files))
        bytes_written = 0
        files = 2 + len(media_files)
        size, count = _write_client_tree(organization, staging)
        bytes_written += size
        files += count
        _progress("packing", 55, files=files)
        size, count = _write_spaces_tree(organization, staging)
        bytes_written += size
        files += count
        _progress("packing", 70, files=files)
        size, count = _write_staff_and_org(organization, staging)
        bytes_written += size
        files += count

        _progress("packing", 80, files=files)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            all_files = [p for p in staging.rglob("*") if p.is_file()]
            total = max(len(all_files), 1)
            for index, path in enumerate(all_files, start=1):
                zf.write(path, arcname=str(path.relative_to(staging)).replace("\\", "/"))
                if index == 1 or index == total or index % 40 == 0:
                    pct = 80 + int(15 * (index / total))
                    _progress("packing", pct, files_done=index, files_total=total)

        size = zip_path.stat().st_size
        # Stay on packing until the job layer marks ready/success with file_path set.
        _progress("packing", 95, bytes=size, files=files)
        return {
            "path": str(zip_path),
            "bytes": size,
            "files": files,
            "manifest": manifest,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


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
