"""History of quote engine runs. Stores validation issues and results only, never the request (it holds license numbers and VINs)."""
from django.conf import settings
from django.db import models


class QuoteEngineRun(models.Model):
    lead = models.ForeignKey("InsuranceQuoteLead", on_delete=models.CASCADE, related_name="engine_runs")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    line_of_business = models.CharField(max_length=20, blank=True, default="")
    blocked = models.BooleanField(default=False)
    issues = models.JSONField(default=list, blank=True)
    results = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class QuoteEngineJob(models.Model):
    """A quote run in the background. It can wait for a person to type the carrier login code.

    The code is stored encrypted only while it is needed and is cleared as soon as the run reads it.
    """

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        WAITING_OTP = "waiting_otp", "Waiting for the login code"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        # Runner (Windows PC) jobs only:
        QUEUED = "queued", "Queued for the runner"
        CLAIMED = "claimed", "Picked up by the runner"
        NEEDS_INPUT = "needs_input", "Needs an answer"
        NEEDS_APPROVAL = "needs_approval", "Needs spend approval"
        BLOCKED = "blocked", "Stopped by the portal"

    ACTIVE_RUNNER_STATUSES = ("queued", "claimed", "running", "waiting_otp", "needs_input", "needs_approval")

    lead = models.ForeignKey("InsuranceQuoteLead", on_delete=models.CASCADE, related_name="engine_jobs")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING, db_index=True)
    spend_approved = models.BooleanField(default=False)
    automatic = models.BooleanField(default=False)
    otp_carrier = models.CharField(max_length=60, blank=True, default="")
    otp_hint_email = models.CharField(max_length=200, blank=True, default="", help_text="Display only: where the code is sent.")
    otp_code_enc = models.TextField(blank=True, default="")
    otp_cancelled = models.BooleanField(default=False)
    otp_verification_requested_at = models.DateTimeField(null=True, blank=True)
    otp_verification_used_at = models.DateTimeField(null=True, blank=True)
    message = models.CharField(max_length=300, blank=True, default="")
    # Runner fields. The request (license numbers, VINs) is kept encrypted only while the job is active.
    carrier_key = models.CharField(max_length=40, blank=True, default="")
    credential = models.ForeignKey("CarrierCredential", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    runner = models.ForeignKey("RunnerDevice", on_delete=models.SET_NULL, null=True, blank=True, related_name="jobs")
    payload_enc = models.TextField(blank=True, default="")
    claimed_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    steps_done = models.JSONField(default=list, blank=True)
    pending_question = models.JSONField(default=dict, blank=True)
    cancel_requested = models.BooleanField(default=False)
    run = models.ForeignKey(QuoteEngineRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class RunnerDevice(models.Model):
    """A runner program on an office PC. It only calls out to this site with its token. The token is shown once; only its hash is kept."""

    organization = models.ForeignKey("Organization", on_delete=models.CASCADE, related_name="quote_runners")
    name = models.CharField(max_length=80)
    token_hash = models.CharField(max_length=64, unique=True)
    enabled = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    ONLINE_WITHIN_SECONDS = 180

    def __str__(self) -> str:
        return self.name

    @staticmethod
    def hash_token(token: str) -> str:
        import hashlib
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def issue(cls, organization, name: str):
        """Create a device. Returns (device, plain_token). The plain token cannot be recovered later."""
        import secrets
        token = "rgr_" + secrets.token_urlsafe(32)
        return cls.objects.create(organization=organization, name=name[:80], token_hash=cls.hash_token(token)), token

    def reset_token(self) -> str:
        """Replace the token. The old one stops working at once. Returns the new plain token, to be shown once."""
        import secrets
        token = "rgr_" + secrets.token_urlsafe(32)
        self.token_hash = self.hash_token(token)
        self.save(update_fields=["token_hash"])
        return token

    def is_online(self) -> bool:
        from django.utils import timezone
        return bool(self.enabled and self.last_seen_at and (timezone.now() - self.last_seen_at).total_seconds() <= self.ONLINE_WITHIN_SECONDS)


class QuoteRunNote(models.Model):
    """Extra information for one run. `override` is a whitelisted answer the automation may use. `note` is for people only: never interpreted."""

    class Kind(models.TextChoices):
        OVERRIDE = "override", "Answer used by the automation"
        NOTE = "note", "Note for people"

    job = models.ForeignKey(QuoteEngineJob, on_delete=models.CASCADE, related_name="notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.NOTE)
    key = models.CharField(max_length=40, blank=True, default="")
    value = models.CharField(max_length=120, blank=True, default="")
    text = models.CharField(max_length=500, blank=True, default="")
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
