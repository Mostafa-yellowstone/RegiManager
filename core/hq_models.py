"""HQ organization foundation.

Departments, human placements, inactive AI role definitions,
and the request an owner saved with one employee.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class HqOfficeSettings(models.Model):
    """One row per organization. AI stays paused until a later milestone."""

    organization = models.OneToOneField(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_settings",
    )
    ai_paused = models.BooleanField(
        default=True,
        help_text="Organization-wide stop for AI execution. Milestone 1 has no executor, so this stays on.",
    )
    provider = models.CharField(
        max_length=40,
        default="none",
        help_text="Model provider name. none means the runtime must refuse to start.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "HQ office settings"
        verbose_name_plural = "HQ office settings"

    def __str__(self):
        return f"HQ settings · {self.organization_id}"


class HqDepartment(models.Model):
    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_departments",
    )
    code = models.CharField(max_length=2)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    department_type = models.CharField(max_length=40, default="operations")
    manager_membership = models.ForeignKey(
        "OrganizationMembership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_departments_managed",
    )
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_order", "code"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code"],
                name="uniq_hq_department_org_code",
            ),
        ]
        verbose_name = "HQ department"
        verbose_name_plural = "HQ departments"

    def __str__(self):
        return f"{self.code}. {self.name}"

    def clean(self):
        super().clean()
        manager = self.manager_membership
        if manager is None:
            return
        if manager.organization_id != self.organization_id:
            raise ValidationError({"manager_membership": "The manager must belong to this organization."})
        if not manager.is_active:
            raise ValidationError({"manager_membership": "The manager's membership is inactive."})


class HqDepartmentMembership(models.Model):
    class EmploymentStatus(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_LEAVE = "on_leave", "On leave"
        INACTIVE = "inactive", "Inactive"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_department_memberships",
    )
    department = models.ForeignKey(
        HqDepartment,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    organization_membership = models.ForeignKey(
        "OrganizationMembership",
        on_delete=models.CASCADE,
        related_name="hq_department_memberships",
    )
    job_title = models.CharField(max_length=120)
    reporting_manager = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="direct_reports",
    )
    employment_status = models.CharField(
        max_length=20,
        choices=EmploymentStatus.choices,
        default=EmploymentStatus.ACTIVE,
    )
    is_active = models.BooleanField(default=True)
    joined_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["department__display_order", "job_title", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["department", "organization_membership"],
                name="uniq_hq_department_member",
            ),
        ]
        verbose_name = "HQ department membership"
        verbose_name_plural = "HQ department memberships"

    def __str__(self):
        return f"{self.job_title} · {self.department_id}"

    def clean(self):
        super().clean()
        errors = {}
        if self.department_id and self.department.organization_id != self.organization_id:
            errors["department"] = "The department belongs to another organization."
        member = self.organization_membership
        if member is not None and member.organization_id != self.organization_id:
            errors["organization_membership"] = "That person belongs to another organization."
        if member is not None and not member.is_active:
            errors["organization_membership"] = "That person's membership is inactive."
        if self.department_id and not self.department.is_active:
            errors["department"] = "This department is inactive."
        manager = self.reporting_manager
        if manager is not None:
            if manager.organization_id != self.organization_id:
                errors["reporting_manager"] = "The reporting manager belongs to another organization."
            if self.pk and manager.pk == self.pk:
                errors["reporting_manager"] = "A person cannot report to themselves."
        if errors:
            raise ValidationError(errors)


class HqWorkforceRole(models.Model):
    class Autonomy(models.TextChoices):
        AUTONOMOUS = "autonomous", "Autonomous within low-risk boundaries"
        HYBRID = "hybrid", "Hybrid"
        SUPERVISED = "supervised", "Human-supervised"
        ASSISTED = "assisted", "AI-assisted"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_roles",
    )
    department = models.ForeignKey(
        HqDepartment,
        on_delete=models.CASCADE,
        related_name="roles",
    )
    code = models.CharField(max_length=64)
    title = models.CharField(max_length=160)
    autonomy = models.CharField(max_length=20, choices=Autonomy.choices)
    responsibility = models.CharField(max_length=280)
    is_active = models.BooleanField(
        default=False,
        help_text="Inactive until a later milestone turns a role on. Creating the catalog does not run it.",
    )
    display_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["department__display_order", "display_order", "title"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code"],
                name="uniq_hq_role_org_code",
            ),
        ]
        verbose_name = "HQ workforce role"
        verbose_name_plural = "HQ workforce roles"

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.department_id and self.department.organization_id != self.organization_id:
            raise ValidationError({"department": "The role's department belongs to another organization."})


class HqWorkforceMember(models.Model):
    """A person or an AI employee. AI rows are not created in this milestone."""

    class Kind(models.TextChoices):
        HUMAN = "human", "Human"
        AI = "ai", "AI"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_workforce_members",
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    department = models.ForeignKey(
        HqDepartment,
        on_delete=models.CASCADE,
        related_name="workforce_members",
    )
    department_membership = models.OneToOneField(
        HqDepartmentMembership,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="workforce_member",
    )
    role = models.ForeignKey(
        HqWorkforceRole,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="members",
    )
    display_name = models.CharField(max_length=160)
    supervisor_membership = models.ForeignKey(
        "OrganizationMembership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_supervised_members",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["department__display_order", "display_name"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(kind="human", department_membership__isnull=False, role__isnull=True)
                    | models.Q(kind="ai", department_membership__isnull=True, role__isnull=False)
                ),
                name="hq_member_kind_shape",
            ),
            models.UniqueConstraint(
                fields=["organization", "role"],
                condition=models.Q(kind="ai"),
                name="uniq_hq_ai_member_role",
            ),
        ]
        verbose_name = "HQ workforce member"
        verbose_name_plural = "HQ workforce members"

    def __str__(self):
        return self.display_name

    def clean(self):
        super().clean()
        errors = {}
        if self.department_id and self.department.organization_id != self.organization_id:
            errors["department"] = "The department belongs to another organization."
        if self.kind == self.Kind.HUMAN:
            if self.department_membership_id is None:
                errors["department_membership"] = "A human member needs a department membership."
            elif self.department_membership.organization_id != self.organization_id:
                errors["department_membership"] = "That membership belongs to another organization."
            if self.role_id is not None:
                errors["role"] = "A human member is not an AI role."
        elif self.kind == self.Kind.AI:
            if self.role_id is None:
                errors["role"] = "An AI member needs a role."
            elif self.role.organization_id != self.organization_id:
                errors["role"] = "That role belongs to another organization."
            if self.department_membership_id is not None:
                errors["department_membership"] = "An AI member does not use a human login."
        if self.supervisor_membership_id and self.supervisor_membership.organization_id != self.organization_id:
            errors["supervisor_membership"] = "The supervisor belongs to another organization."
        if errors:
            raise ValidationError(errors)


class HqFoundationEvent(models.Model):
    """Append-only history of department and membership changes."""

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_foundation_events",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_foundation_events",
    )
    event_type = models.CharField(max_length=40)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["organization", "created_at"], name="hq_foundation_evt_org_created"),
        ]
        verbose_name = "HQ foundation event"
        verbose_name_plural = "HQ foundation events"

    def __str__(self):
        return f"{self.event_type} · {self.organization_id}"


class HqAgentTurn(models.Model):
    """One request the owner made to an AI employee, and the answer that was saved."""

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        REFUSED = "refused", "Refused"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_agent_turns",
    )
    member = models.ForeignKey(
        HqWorkforceMember,
        on_delete=models.CASCADE,
        related_name="turns",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_agent_turns",
    )
    request_text = models.TextField()
    response_text = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["organization", "created_at"], name="hq_agent_turn_org_created"),
        ]
        verbose_name = "HQ agent turn"
        verbose_name_plural = "HQ agent turns"

    def __str__(self):
        return f"{self.member_id} · {self.status}"


class HqQuoteRelay(models.Model):
    """One quote the office checked on its own, then handed to the portal."""

    class Status(models.TextChoices):
        CHECKING = "checking", "Checking"
        RUNNING = "running", "Running"
        STOPPED = "stopped", "Stopped"
        BRIEFED = "briefed", "Briefed"

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="hq_quote_relays",
    )
    lead = models.ForeignKey(
        "InsuranceQuoteLead",
        on_delete=models.CASCADE,
        related_name="hq_quote_relays",
    )
    job = models.ForeignKey(
        "QuoteEngineJob",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_quote_relays",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hq_quote_relays",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CHECKING)
    blocked = models.BooleanField(default=False)
    steps = models.JSONField(default=list, blank=True)
    brief = models.TextField(blank=True, default="")
    brief_spoken = models.BooleanField(default=False)
    portal_code = models.CharField(max_length=80, blank=True, default="")
    portal_name = models.CharField(max_length=80, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["organization", "created_at"], name="hq_quote_relay_org_created"),
        ]

    def __str__(self):
        return f"{self.lead_id} · {self.status}"
