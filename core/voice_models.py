"""A phone call the voice agent opened. The agent collects. Staff still finish the work."""

from __future__ import annotations

from django.db import models


class PhoneCall(models.Model):
    class Intent(models.TextChoices):
        UNKNOWN = "unknown", "Unknown"
        REGISTRATION = "registration", "Registration"
        PLATE_TRANSFER = "plate_transfer", "Plate transfer"
        INSURANCE = "insurance", "Insurance"
        OTHER = "other", "Other"

    class Outcome(models.TextChoices):
        OPEN = "open", "Open"
        SAVED = "saved", "Saved"
        HANDED_OFF = "handed_off", "Handed off"
        CLOSED = "closed", "Closed"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="phone_calls",
    )
    zoom_call_id = models.CharField(max_length=128, blank=True, default="")
    caller_number = models.CharField(max_length=40, blank=True, default="")
    caller_digits = models.CharField(max_length=10, blank=True, default="", db_index=True)
    client = models.ForeignKey(
        "Client",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="phone_calls",
    )
    intent = models.CharField(
        max_length=32,
        choices=Intent.choices,
        default=Intent.UNKNOWN,
    )
    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        default=Outcome.OPEN,
        db_index=True,
    )
    collected = models.JSONField(default=dict, blank=True)
    summary = models.TextField(blank=True, default="")
    handoff_queue = models.CharField(max_length=32, blank=True, default="")
    transfer_number = models.CharField(max_length=40, blank=True, default="")
    zoom_log_id = models.CharField(max_length=128, blank=True, default="")
    zoom_result = models.CharField(max_length=40, blank=True, default="")
    recording_id = models.CharField(max_length=128, blank=True, default="")
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    intake = models.ForeignKey(
        "ClientIntake",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="phone_calls",
    )
    task = models.ForeignKey(
        "AgentTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="phone_calls",
    )
    note = models.ForeignKey(
        "ClientNote",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="phone_calls",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "zoom_call_id"],
                condition=~models.Q(zoom_call_id=""),
                name="uniq_phone_call_zoom_id",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "caller_digits"], name="phone_call_org_digits"),
            models.Index(fields=["organization", "-created_at"], name="phone_call_org_created"),
        ]

    def __str__(self):
        who = self.caller_digits or self.caller_number or "unknown"
        return f"PhoneCall({who}, {self.intent})"
