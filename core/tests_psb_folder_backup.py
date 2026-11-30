"""Tests for readable PSB folder backup, overwrite, automation, and owner ACL."""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client as TestClient, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Client,
    InsuranceCompany,
    InsuranceCompanyDocument,
    Organization,
    OrganizationMembership,
)
from core.organization_backup_models import OrganizationBackupSettings
from core.psb_folder_backup import (
    BACKUP_ROOT_NAME,
    BackupError,
    backup_settings_for,
    build_readable_backup_zip,
    org_backup_dirname,
    preflight_destination,
    run_organization_backup,
    save_backup_zip_to_destination,
    stable_backup_zip_name,
    write_organization_backup_tree,
)
from core.tasks import dispatch_due_psb_folder_backups, run_psb_folder_backup

User = get_user_model()


class PSBFolderBackupTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Folder Backup PSB",
            city="Albany",
            state="NY",
            email="folder-backup@example.com",
        )
        self.owner = User.objects.create_user(username="folder_owner", password="pass12345")
        OrganizationMembership.objects.create(
            organization=self.org,
            user=self.owner,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )
        self.agent = User.objects.create_user(username="folder_agent", password="pass12345")
        OrganizationMembership.objects.create(
            organization=self.org,
            user=self.agent,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Ada",
            last_name="Lovelace",
            phone_number="5551112222",
            email="ada@example.com",
        )
        self.company = InsuranceCompany.objects.create(
            organization=self.org,
            name="Acme Carrier",
        )
        InsuranceCompanyDocument.objects.create(
            insurance_company=self.company,
            title="Carrier packet",
            document=SimpleUploadedFile("carrier.pdf", b"%PDF-carrier-doc"),
        )
        self.http = TestClient()

    def test_folder_tree_includes_client_and_space_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = write_organization_backup_tree(self.org, tmp)
            root = Path(result["path"])
            self.assertTrue(root.exists())
            self.assertTrue((root / "_meta" / "manifest.json").exists())
            self.assertTrue((root / "_meta" / "data.json").exists())
            client_dirs = [p for p in (root / "Clients").iterdir() if p.is_dir()]
            self.assertEqual(len(client_dirs), 1)
            self.assertEqual(client_dirs[0].name, "Ada Lovelace")
            self.assertTrue((client_dirs[0] / "profile.json").exists())
            company_dirs = list((root / "Spaces" / "Insurance" / "Companies").iterdir())
            self.assertEqual(len(company_dirs), 1)
            self.assertEqual(company_dirs[0].name, "Acme Carrier")
            files = [p for p in company_dirs[0].rglob("*") if p.is_file() and p.name != "company.json"]
            self.assertGreaterEqual(len(files), 1)
            self.assertTrue(any(p.suffix.lower() == ".pdf" for p in files))
            self.assertTrue(any("Carrier packet" in p.name for p in files))
            staff = root / "Staff"
            self.assertTrue(staff.exists())
            self.assertTrue((root / "Organization" / "organization.json").exists())
            manifest = json.loads((root / "_meta" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["layout"], "folder-tree-v1")

    def test_overwrite_replaces_prior_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = save_backup_zip_to_destination(self.org, tmp)
            first_path = Path(first["path"])
            self.assertTrue(first_path.is_file())
            first_path.write_bytes(b"yesterday-marker-not-a-real-zip")
            second = save_backup_zip_to_destination(self.org, tmp)
            self.assertEqual(Path(first["path"]), Path(second["path"]))
            self.assertNotEqual(Path(second["path"]).read_bytes()[:20], b"yesterday-marker-not")
            with zipfile.ZipFile(second["path"]) as zf:
                names = zf.namelist()
            self.assertIn("manifest.json", names)
            self.assertIn("data.json", names)
            partials = list(Path(tmp, BACKUP_ROOT_NAME).glob("*.partial"))
            self.assertEqual(partials, [])

    def test_download_zip_contains_full_payload(self):
        payload, filename = build_readable_backup_zip(self.org)
        self.assertTrue(filename.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            names = zf.namelist()
            self.assertIn("manifest.json", names)
            self.assertIn("data.json", names)
            self.assertTrue(any(n.startswith("Clients/Ada Lovelace/") for n in names))
            self.assertTrue(any("Carrier packet" in n for n in names))
            manifest = json.loads(zf.read("manifest.json"))
        self.assertEqual(manifest["layout"], "comprehensive-v2")
        self.assertIn("per-client-tree", manifest.get("includes", []))

    def test_invalid_path_fails_without_deleting_good_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = save_backup_zip_to_destination(self.org, tmp)
            good_path = Path(good["path"])
            self.assertTrue(good_path.exists())
            settings_row = backup_settings_for(self.org)
            settings_row.destination_path = tmp
            settings_row.save(update_fields=["destination_path"])

            with self.assertRaises(BackupError):
                run_organization_backup(self.org, force_path="")
            self.assertTrue(good_path.exists())
            settings_row.refresh_from_db()
            self.assertEqual(settings_row.last_status, OrganizationBackupSettings.Status.FAILED)

    def test_preflight_rejects_relative_path(self):
        with self.assertRaises(BackupError):
            preflight_destination("relative/backups")

    def test_disabled_automation_skips(self):
        row = backup_settings_for(self.org)
        row.enabled = False
        row.destination_path = "/tmp/unused"
        row.schedule_hour = timezone.localtime().hour
        row.save()
        result = dispatch_due_psb_folder_backups()
        self.assertIn("Queued 0", result)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_dispatch_queues_enabled_org(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = backup_settings_for(self.org)
            row.enabled = True
            row.destination_path = tmp
            row.schedule_hour = timezone.localtime().hour
            row.last_status = OrganizationBackupSettings.Status.IDLE
            row.last_finished_at = None
            row.save()
            result = dispatch_due_psb_folder_backups()
            self.assertIn("Queued 1", result)
            row.refresh_from_db()
            self.assertEqual(row.last_status, OrganizationBackupSettings.Status.SUCCESS)
            expected = Path(tmp) / BACKUP_ROOT_NAME / stable_backup_zip_name(self.org)
            self.assertTrue(expected.is_file())

    @override_settings(PSB_BACKUP_INLINE_JOBS=True, SECURE_SSL_REDIRECT=False)
    def test_run_now_endpoint_owner_only(self):
        import time

        from core.psb_backup_jobs import get_job

        with tempfile.TemporaryDirectory() as tmp:
            url = reverse("psb-backup-run")
            self.http.login(username="folder_agent", password="pass12345")
            response = self.http.post(
                url,
                {"organization_id": str(self.org.pk), "destination_path": tmp},
            )
            # Owner queryset hides the org from agents (404) or deny_access (403).
            self.assertIn(response.status_code, (403, 404))

            self.http.logout()
            self.http.login(username="folder_owner", password="pass12345")
            response = self.http.post(
                url,
                {"organization_id": str(self.org.pk), "destination_path": tmp},
            )
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertTrue(payload["ok"])
            self.assertIn("job_id", payload)
            job = None
            for _ in range(80):
                job = get_job(payload["job_id"])
                if job and job.get("stage") in {"success", "failed"}:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(job)
            self.assertEqual(job["stage"], "success")
            settings_row = backup_settings_for(self.org)
            settings_row.refresh_from_db()
            self.assertEqual(settings_row.last_status, OrganizationBackupSettings.Status.SUCCESS)
            self.assertTrue((Path(tmp) / BACKUP_ROOT_NAME / stable_backup_zip_name(self.org)).is_file())

    def test_download_endpoint_streams_zip(self):
        self.http.login(username="folder_owner", password="pass12345")
        response = self.http.get(
            reverse("psb-backup-download"),
            {"organization_id": str(self.org.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("attachment", response["Content-Disposition"])
        payload = b"".join(response.streaming_content)
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            self.assertIn("manifest.json", zf.namelist())
            self.assertIn("data.json", zf.namelist())

    @override_settings(
        PSB_BACKUP_INLINE_JOBS=False,
        CELERY_TASK_ALWAYS_EAGER=True,
        SECURE_SSL_REDIRECT=False,
    )
    def test_prepare_returns_immediately_without_blocking(self):
        """HTTP prepare must not build the zip inline (avoids gateway timeouts)."""
        import time

        from core.psb_backup_jobs import get_job

        self.http.login(username="folder_owner", password="pass12345")
        started = time.perf_counter()
        response = self.http.post(
            reverse("psb-backup-prepare"),
            {"organization_id": str(self.org.pk), "mode": "download"},
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("job_id", payload)
        # Should return almost immediately even while zip builds in a thread.
        self.assertLess(elapsed, 2.5)
        job = get_job(payload["job_id"])
        self.assertIsNotNone(job)
        self.assertIn(job.get("stage"), {"starting", "collecting", "packing", "ready", "success", "failed"})

    def test_status_endpoint_owner_only(self):
        url = reverse("psb-backup-status")
        self.http.login(username="folder_agent", password="pass12345")
        response = self.http.get(url, {"organization_id": str(self.org.pk)})
        self.assertIn(response.status_code, (403, 404))

        self.http.logout()
        self.http.login(username="folder_owner", password="pass12345")
        response = self.http.get(url, {"organization_id": str(self.org.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])

    def test_concurrent_lock_blocks_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = backup_settings_for(self.org)
            row.destination_path = tmp
            row.last_status = OrganizationBackupSettings.Status.RUNNING
            row.last_started_at = timezone.now()
            row.save()
            with self.assertRaises(BackupError):
                run_organization_backup(self.org)
            final = Path(tmp) / BACKUP_ROOT_NAME / stable_backup_zip_name(self.org)
            self.assertFalse(final.exists())

    def test_task_marks_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = backup_settings_for(self.org)
            row.destination_path = tmp
            row.save(update_fields=["destination_path"])
            msg = run_psb_folder_backup(self.org.id, self.owner.id)
            self.assertIn("Backup ok", msg)
            row.refresh_from_db()
            self.assertEqual(row.last_status, OrganizationBackupSettings.Status.SUCCESS)
            self.assertGreater(row.last_file_count, 0)
