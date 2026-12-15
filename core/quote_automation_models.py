"""Machine identities for n8n. The token is shown once; only its hash is stored."""
from __future__ import annotations

import hashlib
import hmac
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone


class AutomationService(models.Model):
    """An organization-scoped service account. Separate from the phone key and the office runner."""

    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="automation_services")
    name = models.CharField(max_length=80)
    token_hash = models.CharField(max_length=64, unique=True)
    enabled = models.BooleanField(default=True)
    can_resolve = models.BooleanField(default=False)
    can_enqueue = models.BooleanField(default=False)
    can_read_status = models.BooleanField(default=False)
    revoked_at = models.DateTimeField(null=True, blank=True)
    rotated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="uniq_automation_service_name"),
        ]
        ordering = ["organization_id", "name"]

    def __str__(self) -> str:
        return self.name

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def issue(cls, organization, name: str, *, resolve: bool = True, enqueue: bool = True, status: bool = True):
        """Create a service. Returns (service, plain_token). The plain token cannot be recovered later."""
        token = "rga_" + secrets.token_urlsafe(32)
        service = cls.objects.create(
            organization=organization,
            name=name[:80],
            token_hash=cls.hash_token(token),
            can_resolve=resolve,
            can_enqueue=enqueue,
            can_read_status=status,
        )
        return service, token

    def rotate(self) -> str:
        """Replace the token and turn the service back on. The previous token stops working immediately."""
        token = "rga_" + secrets.token_urlsafe(32)
        self.token_hash = self.hash_token(token)
        self.enabled = True
        self.revoked_at = None
        self.rotated_at = timezone.now()
        self.save(update_fields=["token_hash", "enabled", "revoked_at", "rotated_at"])
        return token

    def revoke(self) -> None:
        self.enabled = False
        self.revoked_at = timezone.now()
        self.save(update_fields=["enabled", "revoked_at"])

    def token_matches(self, token: str) -> bool:
        return hmac.compare_digest(self.token_hash, self.hash_token(token or ""))


class QuoteAutomationPolicy(models.Model):
    """Owner switch for automatic quoting. Off until an owner or manager turns it on."""

    organization = models.OneToOneField(
        "Organization", on_delete=models.CASCADE, related_name="quote_automation_policy",
    )
    enabled = models.BooleanField(default=False)
    enabled_at = models.DateTimeField(null=True, blank=True)
    # Used only after an owner approves it. A saved dict with no approval time is ignored.
    coverage_template = models.JSONField(default=dict, blank=True)
    coverage_template_approved_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Quote automation · {self.organization_id}"


class QuoteAutomationCarrier(models.Model):
    """One carrier and line. Extra carriers can be added here without a new queue."""

    policy = models.ForeignKey(QuoteAutomationPolicy, on_delete=models.CASCADE, related_name="carriers")
    carrier_key = models.CharField(max_length=40)
    line_of_business = models.CharField(max_length=20)
    enabled = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["policy", "carrier_key", "line_of_business"],
                name="uniq_quote_automation_carrier",
            ),
        ]


class QuoteAutomationAudit(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="quote_automation_audits")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class QuoteAutomationOutbox(models.Model):
    """One automatic attempt per lead. The row is written before anything is sent to n8n."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="quote_automation_outbox")
    lead = models.ForeignKey("InsuranceQuoteLead", on_delete=models.CASCADE, related_name="automation_events")
    request_id = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=80)
    carrier = models.CharField(max_length=40)
    insurance_type = models.CharField(max_length=40)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=120, blank=True, default="")
    ack_code = models.CharField(max_length=40, blank=True, default="")
    job = models.ForeignKey(
        "QuoteEngineJob", on_delete=models.SET_NULL, null=True, blank=True, related_name="automation_events",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["lead", "idempotency_key"], name="uniq_quote_automation_attempt"),
        ]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="quote_auto_outbox_due"),
        ]


class AutomationIdempotencyKey(models.Model):
    """One successful enqueue per service and key. The same payload returns the same job."""

    service = models.ForeignKey(AutomationService, on_delete=models.CASCADE, related_name="idempotency_keys")
    key = models.CharField(max_length=80)
    payload_hash = models.CharField(max_length=64)
    job = models.ForeignKey("QuoteEngineJob", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["service", "key"], name="uniq_automation_idempotency_key"),
        ]
