"""Run scheduled (or forced) comprehensive PSB backups to a destination path.

Examples (cron / Task Scheduler — place output where you want at a fixed hour):

  # Daily at 02:00 server time — only orgs with automation enabled for this hour
  0 2 * * * cd /path/to/app && python manage.py run_psb_backups

  # Force every enabled org now (ignores schedule hour)
  python manage.py run_psb_backups --force

  # One PSB to an explicit folder (overrides saved destination for this run)
  python manage.py run_psb_backups --org 12 --path /mnt/backups/psb

  # Windows Task Scheduler example:
  #   Program: C:\\path\\to\\python.exe
  #   Arguments: manage.py run_psb_backups
  #   Start in: C:\\path\\to\\RegiManager
  #   Trigger: Daily at the hour you set in Backup PSB settings

Celery beat also calls dispatch_due_psb_folder_backups hourly; this command is the
standalone script equivalent for hosts without a worker, or for manual / cron runs.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.models import Organization
from core.organization_backup_models import OrganizationBackupSettings
from core.psb_folder_backup import BackupError, run_organization_backup


class Command(BaseCommand):
    help = (
        "Write comprehensive PSB backup zips (per-client true names + restore package) "
        "to each org's configured destination path."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--org",
            type=int,
            dest="org_id",
            default=None,
            help="Limit to one organization id.",
        )
        parser.add_argument(
            "--path",
            dest="destination_path",
            default="",
            help="Override destination path for this run (must be absolute on the server).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Run enabled orgs regardless of schedule_hour / already-ran-today.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List which backups would run without writing files.",
        )

    def handle(self, *args, **options):
        now = timezone.localtime()
        qs = OrganizationBackupSettings.objects.select_related("organization").order_by(
            "organization__name"
        )
        if options["org_id"]:
            qs = qs.filter(organization_id=options["org_id"])
            if not qs.exists():
                # Allow forcing a path for an org that has no settings row yet.
                if options["destination_path"]:
                    org = Organization.objects.filter(pk=options["org_id"]).first()
                    if not org:
                        raise CommandError(f"Organization {options['org_id']} not found.")
                    if options["dry_run"]:
                        self.stdout.write(f"[dry-run] would backup {org.name} -> {options['destination_path']}")
                        return
                    try:
                        result = run_organization_backup(org, force_path=options["destination_path"])
                    except BackupError as exc:
                        raise CommandError(str(exc)) from exc
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"{org.name}: {result.get('path')} ({result.get('files')} files)"
                        )
                    )
                    return
                raise CommandError(f"No backup settings for organization {options['org_id']}.")

        ran = 0
        skipped = 0
        failed = 0
        for row in qs:
            org = row.organization
            path = (options["destination_path"] or row.destination_path or "").strip()
            if not path:
                skipped += 1
                self.stdout.write(f"skip {org.name}: no destination path")
                continue
            if not options["force"] and not options["org_id"]:
                if not row.enabled:
                    skipped += 1
                    self.stdout.write(f"skip {org.name}: automation disabled")
                    continue
                if row.schedule_hour != now.hour:
                    skipped += 1
                    continue
                if (
                    row.last_finished_at
                    and timezone.localtime(row.last_finished_at).date() == now.date()
                    and row.last_status == OrganizationBackupSettings.Status.SUCCESS
                ):
                    skipped += 1
                    self.stdout.write(f"skip {org.name}: already succeeded today")
                    continue

            if options["dry_run"]:
                self.stdout.write(f"[dry-run] {org.name} @ {now.strftime('%H:00')} -> {path}")
                ran += 1
                continue

            self.stdout.write(f"Backing up {org.name} -> {path}")
            try:
                result = run_organization_backup(
                    org,
                    force_path=options["destination_path"] or None,
                )
                ran += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  ok: {result.get('path')} · {result.get('files')} files · "
                        f"{(result.get('bytes') or 0) / (1024 * 1024):.2f} MB"
                    )
                )
            except BackupError as exc:
                failed += 1
                self.stderr.write(self.style.ERROR(f"  failed: {exc}"))
            except Exception as exc:
                failed += 1
                self.stderr.write(self.style.ERROR(f"  failed: {exc}"))

        self.stdout.write(
            self.style.SUCCESS(f"Done. ran={ran} skipped={skipped} failed={failed}")
        )
        if failed:
            raise CommandError(f"{failed} backup(s) failed")
