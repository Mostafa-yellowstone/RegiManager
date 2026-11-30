"""Owner-configured local/server backup settings for a PSB."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class OrganizationBackupSettings(models.Model):
    class Status(models.TextChoices):
        IDLE = "idle", "Idle"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"

    organization = models.OneToOneField(
        "Organization",
        on_delete=models.CASCADE,
        related_name="backup_settings",
    )
    enabled = models.BooleanField(
        default=False,
        help_text="When on, the server runs a daily backup to the destination path.",
    )
    destination_path = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Absolute folder on the server (or a mounted drive/share) where RegiManager-Backup zip files are written.",
    )
    schedule_hour = models.PositiveSmallIntegerField(
        default=2,
        help_text="Local hour (0–23) to run the automated backup.",
    )
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_finished_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.IDLE,
        db_index=True,
    )
    last_error = models.TextField(blank=True, default="")
    last_bytes = models.BigIntegerField(default=0)
    last_file_count = models.PositiveIntegerField(default=0)
    last_run_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="psb_backups_started",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "PSB Backup Settings"
        verbose_name_plural = "PSB Backup Settings"

    def __str__(self):
        return f"Backup settings for {self.organization_id}"
