from django.db import models
from django.contrib.auth.models import User
from django.utils.text import slugify
from django.utils import timezone
from django.utils.crypto import get_random_string
import secrets
import uuid
from decimal import Decimal

from .us_states import US_STATES, normalize_state_code
from .source_choices import FORM_SOURCE_CHOICES, INTAKE_SOURCE_CHOICES

def generate_invite_code():
    return get_random_string(8).upper()


class SoftDeleteManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class SoftDeleteModel(models.Model):
    deleted_at = models.DateTimeField(blank=True, null=True, db_index=True)

    objects = SoftDeleteManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True

    def delete(self, using=None, keep_parents=False):
        self.deleted_at = timezone.now()
        self.save()

    def hard_delete(self, using=None, keep_parents=False):
        super().delete(using=using, keep_parents=keep_parents)


class Organization(models.Model):
    name = models.CharField(max_length=120)
    logo = models.ImageField(upload_to="organization_logos/", blank=True, null=True)
    address_line = models.CharField(max_length=180, blank=True, default="")
    city = models.CharField(max_length=80, blank=True, default="")
    state = models.CharField(
        max_length=2,
        choices=US_STATES,
        default="NY",
        blank=True,
        help_text="Motor vehicle state for this PSB. Vehicle profiles show DMV forms for this state.",
    )
    phone_number = models.CharField(max_length=20, blank=True, default="", help_text="PSB contact number for clients.")
    email = models.EmailField(
        blank=True,
        default="",
        help_text="PSB contact email printed on service receipts below the license number.",
    )
    psbc_license = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text="PSB license number printed on service receipts under PSBC No.",
    )
    psbc_license_effective_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date the PSB license became effective.",
    )
    psbc_license_expiration_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date the PSB license expires.",
    )
    psbc_license_alert_days = models.PositiveSmallIntegerField(
        default=5,
        help_text="Show a renewal alert this many days before the PSB license expires.",
    )
    business_owner_name = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Full legal name of the business owner printed on service receipts. Only this field is used — not users with the Owner role.",
    )
    invite_code = models.CharField(max_length=20, unique=True, default=generate_invite_code)
    portal_token = models.CharField(max_length=64, unique=True, blank=True, null=True)
    client_app_portal_no = models.CharField(
        max_length=12,
        unique=True,
        blank=True,
        null=True,
        db_index=True,
        help_text="Short code clients type in the wallet app (e.g. 482917). Separate from the long intake portal_token.",
    )
    max_agents = models.IntegerField(default=5, help_text="Maximum number of agents allowed for this PSB.")
    is_automation_enabled = models.BooleanField(default=False, help_text="Enable Automation Hub features for this PSB.")
    is_public_intake_enabled = models.BooleanField(
        default=False,
        help_text="Enable the public client intake portal and owner intake CRM for this PSB.",
    )
    is_public_insurance_intake_enabled = models.BooleanField(
        default=False,
        help_text="Enable the public insurance intake portal and insurance agent intake queue.",
    )
    is_active = models.BooleanField(default=True, help_text="Enable or disable this PSB account.")
    has_psb_portal = models.BooleanField(
        default=True,
        verbose_name="PSB portal",
        help_text="DMV / PSB portal: dashboard, clients' DMV services, receipts, vehicles, Spaces. Turn off for insurance-only agencies.",
    )
    has_insurance = models.BooleanField(
        default=True,
        verbose_name="Insurance",
        help_text="Insurance area (policies, quotes, daily payments, finance, producers, e-signature, reports).",
    )
    show_hq = models.BooleanField(
        default=True,
        verbose_name="Show HQ",
        help_text="Show HQ in this organization's portal. Turn off to remove it from navigation and close it for staff sessions.",
    )
    show_office = models.BooleanField(
        default=True,
        verbose_name="Show Office",
        help_text="Show Office in this organization's portal. Turn off to remove it from navigation and close it for staff sessions.",
    )
    is_halloween_theme_enabled = models.BooleanField(
        default=True,
        verbose_name="Enable Halloween Theme & Animations",
        help_text="Master toggle to enable spooky Halloween theme, spider descent, character icons, and scary logo system-wide.",
    )
    is_thanksgiving_theme_enabled = models.BooleanField(
        default=False,
        verbose_name="Enable Thanksgiving Theme & Animations",
        help_text="Master toggle to enable the Thanksgiving harvest theme, falling leaves, and turkey animations system-wide.",
    )
    show_review_button = models.BooleanField(default=False, verbose_name="Show Review Button on Success Page", help_text="Add a custom review button to the intake completion page.")
    review_link = models.URLField(max_length=500, blank=True, null=True, verbose_name="Review/Custom Link", help_text="The URL that the review button will link to.")
    insurance_show_review_button = models.BooleanField(
        default=False,
        verbose_name="Show Review Button on Insurance Intake Success",
        help_text="Add a review button to the insurance intake completion page.",
    )
    insurance_review_link = models.URLField(
        max_length=500,
        blank=True,
        null=True,
        verbose_name="Insurance Review Link",
        help_text="URL for the review button on the insurance intake success page.",
    )
    insurance_intake_display_name = models.CharField(
        max_length=160,
        blank=True,
        default="",
        help_text="Public name shown on the insurance intake portal (e.g. Xpress Insurance Solutions). Falls back to PSB name.",
    )
    insurance_intake_tagline = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Subtitle shown under the name on the public insurance intake portal.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("name", "address_line", "city", "state")
        verbose_name = "PSB"
        verbose_name_plural = "PSBs"

    def save(self, *args, **kwargs):
        if not self.portal_token:
            self.portal_token = get_random_string(32)
        if not self.client_app_portal_no:
            self.client_app_portal_no = self._generate_client_app_portal_no()
        self.state = normalize_state_code(self.state)
        super().save(*args, **kwargs)

    @classmethod
    def _generate_client_app_portal_no(cls) -> str:
        """6-digit wallet portal number — short enough to dictate over the phone."""
        for _ in range(40):
            candidate = "".join(secrets.choice("23456789") for _ in range(6))
            if not cls.objects.filter(client_app_portal_no=candidate).exists():
                return candidate
        return get_random_string(6, allowed_chars="23456789")

    def __str__(self):
        location = ", ".join(part for part in [self.city, self.state] if part)
        return f"{self.name} ({location})" if location else self.name


class OrganizationMembership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Manager"
        ACCOUNTANT = "accountant", "Accountant"
        INSURANCE_AGENT = "insurance_agent", "Insurance Agent"
        AGENT = "agent", "Agent"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="organization_memberships",
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.AGENT)
    can_view_reports = models.BooleanField(default=False, help_text="Can this agent view PSB reports?")
    can_view_net_profit = models.BooleanField(default=False, help_text="Can this agent view net profit?")
    can_manage_referrals = models.BooleanField(default=False, help_text="Can this agent manage referral partners?")
    can_trigger_automation = models.BooleanField(default=False, help_text="Can this user manually trigger the automation scan?")
    is_active = models.BooleanField(default=True, help_text="Enable or disable this agent in this PSB.")
    signature = models.ImageField(upload_to="agent_signatures/", blank=True, null=True, help_text="Agent signature image to be displayed on receipts.")
    can_view_spaces = models.BooleanField(
        default=False,
        help_text="Can this member (including PSB owners) view the main Spaces page?",
    )
    can_use_psb_portal = models.BooleanField(
        default=True,
        verbose_name="PSB portal access",
        help_text="Can open the DMV / PSB portal (only if the PSB has the PSB portal turned on).",
    )
    can_use_insurance = models.BooleanField(
        default=False,
        verbose_name="Insurance access",
        help_text="Can open the Insurance area (only if the PSB has Insurance turned on). Owners always can.",
    )
    can_deal_with_insurance = models.BooleanField(default=False, help_text="Can this agent deal with insurance and appear in the insurance workspace?")
    can_deal_with_motorclub = models.BooleanField(
        default=False,
        help_text="Can this member sell and manage Motor Club roadside memberships?",
    )
    can_deal_with_defense_driving = models.BooleanField(
        default=False,
        help_text="Can this member manage Defense Driving Course enrollments and packages?",
    )
    can_manage_staff = models.BooleanField(
        default=False,
        help_text="Can this member manage Staff space employee profiles and documents?",
    )
    can_deal_with_tlc = models.BooleanField(
        default=False,
        help_text="Can this member manage TLC policy profitability records?",
    )
    can_assign_agent_tasks = models.BooleanField(
        default=False,
        help_text="Lead agents: can create and assign portal checklist tasks to other agents.",
    )
    profile_photo = models.ImageField(
        upload_to="agent_profiles/",
        blank=True,
        null=True,
        help_text="Agent profile photo shown on the agent portal home.",
    )
    can_delete_receipt = models.BooleanField(default=False, help_text="Can this agent delete/remove receipt records from the service list?")
    can_delete_vehicle = models.BooleanField(
        default=False,
        help_text="Can this agent remove vehicles from a client profile?",
    )
    can_issue_refund = models.BooleanField(
        default=False,
        help_text="Can this agent issue refunds from vehicle transaction history?",
    )
    can_view_commission = models.BooleanField(
        default=False,
        help_text="Deprecated: use can_view_banking for commission and finance access.",
    )
    can_view_banking = models.BooleanField(
        default=False,
        help_text=(
            "Can this agent access Banking & Companies in the insurance space, "
            "manage commission fields, edit any insurance policy, and mark daily bank payments as cleared?"
        ),
    )
    can_manage_news = models.BooleanField(default=False, help_text="Can this agent add, edit, or delete news/announcements?")
    can_manage_knowledge_hub = models.BooleanField(default=False, help_text="Can this agent add or delete materials in the Knowledge Hub?")
    can_manage_documents = models.BooleanField(
        default=False,
        help_text="Can this agent create folders, document types, and records in the Documents space?",
    )
    can_manage_email_marketing = models.BooleanField(
        default=False,
        help_text="Can this agent manage email marketing lists, CRM contacts, and campaigns?",
    )
    accessible_spaces = models.ManyToManyField(
        "Space",
        blank=True,
        related_name="permitted_memberships",
        help_text="Specific spaces this member (including PSB owners) can open.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("organization", "user")
        ordering = ["organization__name", "user__username"]
        verbose_name = "Agent"
        verbose_name_plural = "Agents"

    def __str__(self):
        return f"{self.user.username} - {self.organization.name} ({self.get_role_display()})"


class CustomSourceType(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="custom_sources")
    label = models.CharField(max_length=100)
    
    def __str__(self):
        return self.label


class Referral(SoftDeleteModel):
    CATEGORY_CHOICES = [
        ("dealer", "Car Dealer"),
        ("travel", "Travel Agency"),
        ("broker", "Broker"),
        ("customer", "Customer"),
        ("custom", "Custom"),
    ]
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="referrals")
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default="dealer")
    name = models.CharField(max_length=150)
    address = models.TextField(blank=True, default="")
    phone_no = models.CharField(max_length=50, blank=True, default="")
    email = models.EmailField(blank=True, null=True)
    website = models.URLField(blank=True, null=True)
    is_partner = models.BooleanField(default=False)
    initial_balance = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    referral_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text="Per-service fee paid to this referral partner, deducted from processing fee profit.",
    )

    def __str__(self):
        return f"{self.name} ({self.get_category_display()})"


def referral_document_upload_path(instance, filename):
    return f"referral_documents/{instance.referral.organization_id}/{instance.referral_id}/{filename}"


class ReferralDocument(models.Model):
    referral = models.ForeignKey(
        Referral,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    title = models.CharField(max_length=200, blank=True, default="")
    document = models.FileField(upload_to=referral_document_upload_path)
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_referral_documents",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Referral document"
        verbose_name_plural = "Referral documents"

    def __str__(self):
        return f"{self.referral.name} — {self.title or self.document.name}"

    @property
    def filename(self):
        return self.document.name.rsplit("/", 1)[-1] if self.document else ""


class ReferralCategoryOption(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="referral_category_options"
    )
    key = models.CharField(max_length=50)
    label = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("organization", "key")
        ordering = ["label"]

    def __str__(self):
        return self.label


class InsuranceTypeOption(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="insurance_type_options"
    )
    key = models.CharField(max_length=30)
    label = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("organization", "key")
        ordering = ["label"]
        verbose_name = "Insurance type option"
        verbose_name_plural = "Insurance type options"

    def __str__(self):
        return self.label


class CustomServiceType(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="custom_services"
    )
    key = models.CharField(max_length=60)
    label = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("organization", "key")
        ordering = ["label"]

    def __str__(self):
        return f"{self.label} ({self.organization.name})"


class Client(SoftDeleteModel):
    GENDER_CHOICES = [
        ("male", "Male"),
        ("female", "Female"),
        ("other", "Other"),
        ("prefer_not_to_say", "Prefer not to say"),
    ]
    
    US_STATES = US_STATES

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="clients")
    # Keep legacy "walk-in" selectable so older rows still edit cleanly in admin.
    SOURCE_CHOICES = list(FORM_SOURCE_CHOICES) + [("walk-in", "Walk-In (legacy)")]
    source = models.CharField(
        max_length=100,
        choices=SOURCE_CHOICES,
        default="walk_in",
    )
    referral = models.ForeignKey(Referral, on_delete=models.SET_NULL, null=True, blank=True, related_name="clients")
    
    first_name = models.CharField(max_length=100, db_index=True)
    last_name = models.CharField(max_length=100, db_index=True)
    middle_name = models.CharField(max_length=100, blank=True, default="")
    
    ssn = models.CharField(max_length=11, blank=True, default="")
    driver_license = models.CharField(max_length=50, blank=True, default="")
    dob = models.DateField(blank=True, null=True)
    phone_number = models.CharField(max_length=20, blank=True, default="", db_index=True)
    
    building_no = models.CharField(max_length=20, blank=True, default="")
    street_address = models.CharField(max_length=200, blank=True, default="")
    apartment = models.CharField(max_length=50, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=2, choices=US_STATES, default="NY")
    zip_code = models.CharField(max_length=10, blank=True, default="")
    county = models.CharField(max_length=100, blank=True, default="")
    
    # MV-82 Residential Address (if different from mailing)
    residence_building_no = models.CharField(max_length=20, blank=True, default="")
    residence_street_address = models.CharField(max_length=200, blank=True, default="")
    residence_apartment = models.CharField(max_length=50, blank=True, default="")
    residence_city = models.CharField(max_length=100, blank=True, default="")
    residence_zip_code = models.CharField(max_length=10, blank=True, default="")
    residence_county = models.CharField(max_length=100, blank=True, default="")

    email = models.EmailField(blank=True, null=True, db_index=True)
    gender = models.CharField(max_length=20, choices=GENDER_CHOICES, blank=True, null=True)
    
    # Commercial / Business plates flag
    is_commercial = models.BooleanField(default=False, help_text="Check if this is a commercial/business account")
    business_name = models.CharField(max_length=200, blank=True, default="", help_text="Business or company name (for commercial accounts)")
    business_ein = models.CharField(max_length=20, blank=True, default="", help_text="Employer Identification Number (EIN) for commercial accounts")
    
    # Uploaded Documents
    mv82_file = models.FileField(upload_to="client_docs/mv82/", blank=True, null=True)

    # Client mobile wallet app (PIN login — no SMS)
    app_access_enabled = models.BooleanField(
        default=False,
        help_text="Allow this client to sign in to the mobile wallet app.",
    )
    app_pin_hash = models.CharField(
        max_length=256,
        blank=True,
        default="",
        help_text="Hashed PIN for the client mobile app. Never store plaintext.",
    )
    external_key = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="Shared import key (Kintone unique column) that ties vehicles, transactions, and documents to this profile.",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def name(self):
        if self.is_commercial and self.business_name:
            return self.business_name
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(p.strip() for p in parts if p and p.strip())

    @property
    def full_display_name(self):
        if self.is_commercial and self.business_name:
            return self.business_name
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(p.strip() for p in parts if p and p.strip())

    @property
    def via_partner_label(self):
        """Dealer/referral partner name for profile display."""
        if self.referral_id and self.referral:
            return self.referral.name
        return ""

    @property
    def full_address(self):
        parts = [self.building_no, self.street_address, self.apartment, self.city, self.state, self.zip_code]
        return ", ".join([p for p in parts if p])

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        sync_fields = (
            "first_name",
            "last_name",
            "middle_name",
            "is_commercial",
            "business_name",
            "building_no",
            "street_address",
            "apartment",
            "city",
            "state",
            "zip_code",
        )
        previous = None
        if not is_new:
            previous = Client.objects.filter(pk=self.pk).values(*sync_fields).first()
        super().save(*args, **kwargs)
        if not is_new and previous:
            changed = any(getattr(self, field) != previous[field] for field in sync_fields)
            if changed:
                try:
                    from django.apps import apps

                    ServiceRecordModel = apps.get_model("core", "ServiceRecord")
                    ServiceRecordModel.objects.filter(vehicle__client=self).update(
                        client_name=self.name,
                        client_address=self.full_address,
                    )
                except Exception:
                    pass

    def delete(self, using=None, keep_parents=False):
        self.notifications.all().delete()
        super().delete(using=using, keep_parents=keep_parents)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"]),
            models.Index(fields=["organization", "last_name", "first_name"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "external_key"],
                condition=models.Q(deleted_at__isnull=True) & ~models.Q(external_key=""),
                name="uniq_client_external_key_per_org",
            ),
        ]

    def set_app_pin(self, raw_pin: str) -> None:
        from django.contrib.auth.hashers import make_password

        pin = "".join(ch for ch in (raw_pin or "") if ch.isdigit())
        self.app_pin_hash = make_password(pin) if pin else ""

    def check_app_pin(self, raw_pin: str) -> bool:
        from django.contrib.auth.hashers import check_password

        pin = "".join(ch for ch in (raw_pin or "") if ch.isdigit())
        if not self.app_pin_hash or not pin:
            return False
        return check_password(pin, self.app_pin_hash)


class ClientAppSession(models.Model):
    """Opaque session token for the client mobile wallet app."""

    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="app_sessions",
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    device_label = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Client app session"
        verbose_name_plural = "Client app sessions"

    def __str__(self):
        return f"ClientAppSession({self.client_id}, …{self.token[-6:]})"

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class Vehicle(SoftDeleteModel):
    VEHICLE_TYPES = [
        ("passenger", "Passenger Car"),
        ("truck", "Truck"),
        ("motorcycle", "Motorcycle"),
        ("bus", "Bus"),
        ("trailer", "Trailer"),
        ("moped", "Moped"),
        ("boat", "Boat"),
        ("jetski", "Jetski"),
        ("mobile_home", "Mobile Home"),
        ("snowmobile", "Snowmobile"),
        ("atv", "ATV"),
        ("dump", "Dump"),
        ("other", "Other"),
    ]
    BODY_TYPES = [
        ("2door", "2-Doors"),
        ("4door", "4-Doors"),
        ("truck", "Truck"),
        ("van", "Van"),
        ("coupe", "Coupe"),
        ("convertible", "Convertible"),
        ("suv", "SUV"),
        ("suburban", "Suburban"),
        ("pickup_truck", "Pick Up Truck"),
        ("motorcycle", "Motorcycle"),
        ("van_truck", "Van Truck"),
        ("flat_bed_truck", "Flat bed truck"),
        ("tank_truck", "Tank Truck"),
        ("tow", "Tow"),
        ("limo", "Limo"),
        ("light_trailer", "Light Trailer"),
        ("wagon", "Wagon"),
        ("tractor", "Tractor"),
        ("na", "N/A"),
        ("other", "Other"),
    ]
    FUEL_TYPES = [
        ("gas", "Gasoline"),
        ("diesel", "Diesel"),
        ("electric", "Electric"),
        ("hybrid", "Hybrid"),
        ("natural_gas", "Natural Gas"),
        ("other", "Other"),
    ]

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="vehicles")
    vehicle_type = models.CharField(max_length=50, choices=VEHICLE_TYPES, default="passenger")
    vin = models.CharField(max_length=50, db_index=True)
    is_legacy_vin = models.BooleanField(
        default=False,
        help_text="Pre-1981 or non-standard VIN (fewer than 17 characters). Skips NHTSA decode.",
    )
    plate_number = models.CharField(max_length=50, blank=True, default="", db_index=True)
    
    year = models.IntegerField(blank=True, null=True)
    make = models.CharField(max_length=100, blank=True, default="")
    model = models.CharField(max_length=100, blank=True, default="")
    
    body_type = models.CharField(max_length=50, choices=BODY_TYPES, blank=True, null=True)
    color = models.CharField(max_length=50, blank=True, default="")
    weight = models.CharField(max_length=50, blank=True, default="")
    fuel_type = models.CharField(max_length=50, choices=FUEL_TYPES, default="gas")
    
    cylinders = models.CharField(max_length=20, blank=True, default="")
    seats = models.CharField(max_length=20, blank=True, default="")
    
    vehicle_number = models.CharField(max_length=50, blank=True, default="", help_text="Internal vehicle number")
    dl_number = models.CharField(max_length=50, blank=True, default="", help_text="Driver license number for this vehicle/owner")
    
    registration_effective_date = models.DateField(blank=True, null=True)
    registration_expiration_date = models.DateField(blank=True, null=True)
    
    PLATE_TYPES = [
        ("personal", "Personal Plates"),
        ("commercial", "Commercial Plates"),
        ("motorcycle", "Motorcycle plates"),
        ("atv", "ATV plates"),
        ("trailer", "Trailer Plates"),
    ]
    plate_type = models.CharField(max_length=20, choices=PLATE_TYPES, default="personal")
    
    insurance_company = models.CharField(max_length=150, blank=True, default="")
    insurance_policy_number = models.CharField(max_length=100, blank=True, default="")
    insurance_effective_date = models.DateField(blank=True, null=True)
    insurance_expiration_date = models.DateField(blank=True, null=True)
    insurance_monthly_payment = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Optional monthly insurance payment",
    )
    is_priority = models.BooleanField(default=False)
    
    # MV-82 Technical Fields
    odometer_reading = models.CharField(max_length=50, blank=True, default="")
    odometer_status = models.CharField(max_length=50, blank=True, default="")
    max_gross_weight = models.CharField(max_length=50, blank=True, default="")
    num_axles = models.CharField(max_length=20, blank=True, default="")
    
    # MV-82 Owner/Co-Registrant Fields
    owner_name = models.CharField(max_length=200, blank=True, default="")
    owner_nys_id = models.CharField(max_length=50, blank=True, default="")
    owner_dob = models.DateField(blank=True, null=True)
    
    co_registrant_name = models.CharField(max_length=200, blank=True, default="")
    co_registrant_nys_id = models.CharField(max_length=50, blank=True, default="")
    co_registrant_dob = models.DateField(blank=True, null=True)
    
    # MV-82 Lien/Lease Fields
    has_lien = models.BooleanField(default=False)
    lienholder_name = models.CharField(max_length=200, blank=True, default="")
    lienholder_address = models.CharField(max_length=255, blank=True, default="")
    lien_filing_code = models.CharField(max_length=5, blank=True, default="")
    
    is_leased = models.BooleanField(default=False)
    lessor_name = models.CharField(max_length=200, blank=True, default="")
    lessor_address = models.CharField(max_length=255, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return f"{self.year} {self.make} {self.model} ({self.vin})"

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["client", "vin"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_active_vin_per_client"
            )
        ]


class ServiceRecord(SoftDeleteModel):
    SERVICE_TYPES = [
        ("vehicle_registration", "Vehicle Registration"),
        ("registration_renewal", "Registration Renewal"),
        ("duplicate_registration", "Duplicate Registration"),
        ("duplicate_title", "Duplicate Title"),
        ("title_only", "Title Only"),
        ("transfer_plate", "Plate Transfer"),
        ("new_plates", "New Plates"),
        ("replace_lost_item", "Replace lost or damage items"),
        ("surrender_plates", "Surrender plates"),
        ("motorcycle_registration", "Motorcycle Registration"),
        ("other", "Other"),
    ]
    TRANSACTION_TYPE_CHOICES = [
        ("OLRS", "OLRS"),
        ("transmittal", "Transmittal"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("refund", "Refund"),
    ]
    PAYMENT_METHODS = [
        ("cash", "Cash"),
        ("zelle", "Zelle"),
        ("checks", "Checks"),
        ("visa", "Visa"),
        ("mastercard", "Mastercard"),
        ("discover", "Discover"),
        ("diners_club", "Diners Club"),
        ("american_express", "American Express"),
    ]

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="service_records",
    )
    handled_by = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="service_records",
    )
    
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="service_records", null=True, blank=True)
    
    # Snapshot fields for receipt/history
    client_name = models.CharField(max_length=200, blank=True, default="")
    client_identifier = models.CharField(max_length=100, blank=True, default="")
    client_address = models.CharField(max_length=255, blank=True, default="")
    
    vehicle_number = models.CharField(max_length=100, blank=True, default="")
    plate_number = models.CharField(max_length=50, blank=True, default="")
    vin = models.CharField(max_length=100, blank=True, default="")
    
    license_number = models.CharField(max_length=100, blank=True, default="")
    driver_license_number = models.CharField(max_length=100, blank=True, default="")
    phone_no = models.CharField(max_length=20, blank=True, default="")
    email = models.EmailField(blank=True, null=True)
    
    terminal_number = models.CharField(max_length=80, blank=True, default="")
    transaction_type = models.CharField(max_length=80, choices=TRANSACTION_TYPE_CHOICES, default="OLRS")
    
    service_type = models.CharField(max_length=100, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", db_index=True)
    payment_method = models.CharField(max_length=50, choices=PAYMENT_METHODS, default="cash")
    payment_method_2 = models.CharField(max_length=50, choices=PAYMENT_METHODS, blank=True, null=True)
    paid_amount_2 = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    source = models.CharField(max_length=100, default="walk-in")
    referral = models.ForeignKey(Referral, on_delete=models.SET_NULL, null=True, blank=True, related_name="service_records")
    
    processing_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    referral_commission = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text="Referral partner share deducted from processing fee for this service.",
    )
    dmv_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sales_tax = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    dmv_sales_tax = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Sales tax portion for the DMV.")
    credit_card_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    other_fees = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Additional extra fees for PSB.")
    other_dmv_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Additional extra fees for DMV.")
    service_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    
    referral_balance = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Amount owed by the referral for this service.")
    is_referral_paid = models.BooleanField(default=False, help_text="Has the referral paid for this service?")
    expected_payment_date = models.DateField(blank=True, null=True, help_text="When is the referral expected to pay?")
    
    notes = models.TextField(blank=True, default="")
    receipt_number = models.CharField(max_length=60, unique=True, blank=True, db_index=True)
    transaction_date = models.DateField(default=timezone.now, help_text="Date printed on the receipt")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    created_timezone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="IANA timezone of the device that recorded the transaction (e.g. America/New_York, Africa/Cairo).",
    )
    updated_at = models.DateTimeField(auto_now=True)
    case_id = models.CharField(max_length=60, unique=True, blank=True, null=True, db_index=True)
    reminders_stopped = models.BooleanField(default=False)
    paid_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Amount actually paid by the client/referral at the time of service.")
    refunded_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="refund_entries",
    )

    @property
    def has_refund_entry(self) -> bool:
        return self.refund_entries.filter(status="refund").exists()

    @property
    def service_type_label(self):
        if self.service_type == "get_title":
            return "Title Only"
        # First check standard choices
        for key, label in self.SERVICE_TYPES:
            if self.service_type == key:
                return label
        # Then check custom services for this organization
        from .models import CustomServiceType
        custom = CustomServiceType.objects.filter(
            organization=self.organization, key=self.service_type
        ).first()
        if custom:
            return custom.label
        return self.service_type

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "created_at"]),
            models.Index(fields=["organization", "status", "created_at"]),
            models.Index(fields=["organization", "transaction_date"], name="core_svcrec_org_txdate_idx"),
        ]

    def _new_receipt_number(self) -> str:
        """RCPT-<utc seconds>-<org>-<random>; the suffix keeps same-second saves unique."""
        ts = timezone.now().strftime("%Y%m%d%H%M%S")
        base = f"RCPT-{ts}-{self.organization_id or 'ORG'}"
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        for _ in range(8):
            candidate = f"{base}-{get_random_string(4, allowed_chars=alphabet)}"
            if not ServiceRecord.all_objects.filter(receipt_number=candidate).exists():
                return candidate
        return f"{base}-{get_random_string(10, allowed_chars=alphabet)}"

    def get_payment_method_display(self):
        p1 = dict(self.PAYMENT_METHODS).get(self.payment_method, self.payment_method)
        if self.payment_method_2:
            p2 = dict(self.PAYMENT_METHODS).get(self.payment_method_2, self.payment_method_2)
            for key, val in self.PAYMENT_METHODS:
                if self.payment_method == key:
                    p1 = val
                if self.payment_method_2 == key:
                    p2 = val
            amt1 = (self.paid_amount or Decimal("0")) - (self.paid_amount_2 or Decimal("0"))
            amt2 = self.paid_amount_2 or Decimal("0")
            return f"{p1} (${amt1:.2f}) / {p2} (${amt2:.2f})"
        for key, val in self.PAYMENT_METHODS:
            if self.payment_method == key:
                return val
        return p1

    def save(self, *args, **kwargs):
        if self.vehicle:
            if not self.vehicle_number:
                self.vehicle_number = self.vehicle.vehicle_number or ""
            if not self.plate_number:
                self.plate_number = self.vehicle.plate_number or ""
            if not self.vin:
                self.vin = self.vehicle.vin or ""
            
            client = self.vehicle.client
            if client:
                if not self.client_name:
                    self.client_name = client.name
                if not self.client_address:
                    self.client_address = client.full_address
                if not self.phone_no:
                    self.phone_no = client.phone_number or ""
                if not self.email:
                    self.email = client.email
                if not self.driver_license_number:
                    self.driver_license_number = client.driver_license or ""

        if self._state.adding and not self.created_timezone:
            from .timezone_utils import active_timezone_name

            self.created_timezone = active_timezone_name()

        if not self.receipt_number:
            self.receipt_number = self._new_receipt_number()
        if not self.case_id:
            # Generate a unique case ID
            unique_part = get_random_string(6, allowed_chars='ABCDEFGHJKLMNPQRSTUVWXYZ23456789')
            self.case_id = f"CASE-{unique_part}"

        from .transaction_amounts import apply_transaction_amounts

        apply_transaction_amounts(self)

        from .referral_profit import commission_amount, resolve_referral_for_record

        linked_referral = resolve_referral_for_record(self)
        if linked_referral and (linked_referral.referral_fee or Decimal("0")) > 0:
            self.referral_commission = commission_amount(
                self.processing_fee,
                linked_referral.referral_fee,
            )
        elif not linked_referral:
            self.referral_commission = Decimal("0")

        super().save(*args, **kwargs)


    def __str__(self):
        return f"{self.service_type} - {self.vehicle or 'No Vehicle'}"

    @property
    def net_profit(self):
        from .referral_profit import net_processing_profit

        return net_processing_profit(self.processing_fee, self.referral_commission)


class ServiceRecordPayment(models.Model):
    """Individual payment applied toward a service receipt (initial or follow-up)."""

    ENTRY_OPENING = "opening"
    ENTRY_PAYMENT = "payment"
    ENTRY_REFUND = "refund"
    ENTRY_TYPE_CHOICES = [
        (ENTRY_OPENING, "Opening transaction"),
        (ENTRY_PAYMENT, "Payment"),
        (ENTRY_REFUND, "Refund"),
    ]

    service_record = models.ForeignKey(
        ServiceRecord,
        on_delete=models.CASCADE,
        related_name="payment_entries",
    )
    entry_type = models.CharField(
        max_length=20,
        choices=ENTRY_TYPE_CHOICES,
        default=ENTRY_PAYMENT,
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Grand total at opening (opening rows only).",
    )
    line_paid = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Amount paid on this line (down payment or payment).",
    )
    balance_after = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Outstanding balance remaining after this line.",
    )
    payment_method = models.CharField(
        max_length=50,
        choices=ServiceRecord.PAYMENT_METHODS,
        default="cash",
    )
    payment_date = models.DateField(default=timezone.now)
    cc_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    notes = models.CharField(max_length=255, blank=True, default="")
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_service_payments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "created_at", "id"]

    def get_payment_method_display(self):
        return dict(ServiceRecord.PAYMENT_METHODS).get(
            self.payment_method, self.payment_method
        )

    @property
    def is_opening(self):
        return self.entry_type == self.ENTRY_OPENING

    @property
    def display_paid(self):
        if self.is_opening:
            return self.line_paid or Decimal("0")
        return self.amount or Decimal("0")

    def __str__(self):
        if self.is_opening:
            return f"Opening ${self.line_total} — {self.service_record.receipt_number}"
        return f"${self.amount} — {self.service_record.receipt_number}"


class ServiceAuditLog(models.Model):
    ACTION_CHOICES = [
        ("created", "Created"),
        ("updated", "Updated"),
        ("status_changed", "Status Changed"),
    ]

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="service_audit_logs",
    )
    service_record = models.ForeignKey(
        ServiceRecord,
        on_delete=models.CASCADE,
        related_name="audit_logs",
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="service_audit_logs",
    )
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    details = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"]),
            models.Index(fields=["service_record", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.actor.username} {self.action} {self.service_record.receipt_number}"


class ServiceDocument(models.Model):
    DOCUMENT_TYPES = [
        ("title", "Title"),
        ("registration", "Registration"),
        ("bill_of_sale", "Bill of Sale"),
        ("driver_license", "Driver License"),
        ("insurance_id", "Insurance ID Card"),
        ("mv82", "MV82"),
        ("dtf802", "DTF 802"),
        ("reassignments", "Reassignments"),
        ("mv50", "MV50"),
        ("other", "Other docs"),
    ]

    vehicle = models.ForeignKey(
        Vehicle,
        on_delete=models.CASCADE,
        related_name="documents",
        null=True, blank=True
    )
    service_record = models.ForeignKey(
        ServiceRecord,
        on_delete=models.CASCADE,
        related_name="documents",
        null=True, blank=True
    )
    document_type = models.CharField(max_length=30, choices=DOCUMENT_TYPES)
    custom_name = models.CharField(
        max_length=150,
        blank=True,
        default="",
        help_text="Optional display title for this document (overrides the type label when set).",
    )
    file = models.FileField(upload_to="service_documents/")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    @property
    def display_name(self):
        name = (self.custom_name or "").strip()
        if name:
            return name
        return self.get_document_type_display()

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.get_document_type_display()} for {self.vehicle or self.service_record}"


class ReferralPayment(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]
    PAYMENT_TYPES = [
        ("debt", "Initial Debt"),
        ("payment", "Referral Payment"),
        ("adjustment", "Balance Adjustment"),
    ]
    
    referral = models.ForeignKey(Referral, on_delete=models.CASCADE, related_name="payments")
    service_record = models.ForeignKey(ServiceRecord, on_delete=models.SET_NULL, null=True, blank=True, related_name="referral_payments")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_date = models.DateField(default=timezone.now)
    payment_type = models.CharField(max_length=20, choices=PAYMENT_TYPES, default="payment")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="completed")
    reference_number = models.CharField(max_length=100, blank=True, help_text="Check #, Transaction ID, etc.")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-payment_date", "-created_at"]

    def __str__(self):
        return f"Payment {self.id} - {self.referral.name}"


class AutomationLog(models.Model):
    LOG_TYPES = [
        ("confirmation", "Confirmation"),
        ("reminder_45", "45-Day Reminder"),
        ("reminder_30", "30-Day Reminder"),
        ("reminder_15", "15-Day Reminder"),
        ("final_warning", "Final Warning"),
        ("expired_warning", "Expired Warning"),
        ("completed", "Process Completed"),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="automation_logs")
    service_record = models.ForeignKey(ServiceRecord, on_delete=models.SET_NULL, null=True, blank=True, related_name="automation_logs")
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="automation_logs")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="automation_logs")
    
    log_type = models.CharField(max_length=30, choices=LOG_TYPES)
    timestamp = models.DateTimeField(auto_now_add=True)
    sent_to = models.EmailField()
    details = models.TextField(blank=True)

    class Meta:
        ordering = ["-timestamp"]
        verbose_name = "Automation Log"
        verbose_name_plural = "Automation Logs"

    def __str__(self):
        return f"{self.get_log_type_display()} - {self.client.name} - {self.timestamp}"


class FinanceStrategyNote(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="finance_strategy_note",
    )
    content = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"FinanceStrategyNote({self.user.username})"


class ClientNote(models.Model):
    client = models.ForeignKey("Client", on_delete=models.CASCADE, related_name="notes")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="created_client_notes")
    assigned_to = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_client_notes",
    )
    content = models.TextField()
    follow_up_date = models.DateField(blank=True, null=True, db_index=True)
    is_done = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="updated_client_notes"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="completed_client_notes"
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "-created_at"]),
            models.Index(fields=["follow_up_date", "is_done"]),
        ]

    def __str__(self):
        return f"ClientNote({self.client_id})"


class ClientNoteHistory(models.Model):
    """One entry per change to a client note; `changes` holds display-ready before/after values."""

    class Action(models.TextChoices):
        EDITED = "edited", "Edited"
        COMPLETED = "completed", "Marked done"
        REOPENED = "reopened", "Reopened"

    note = models.ForeignKey(ClientNote, on_delete=models.CASCADE, related_name="history")
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(max_length=20, choices=Action.choices)
    changes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["note", "-created_at"])]

    def __str__(self):
        return f"ClientNoteHistory({self.note_id}, {self.action})"


class Notification(models.Model):
    class Level(models.TextChoices):
        INFO = "info", "Info"
        WARNING = "warning", "Warning"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications", db_index=True)
    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        db_index=True,
    )
    client = models.ForeignKey(
        "Client",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        db_index=True,
    )
    note = models.ForeignKey("ClientNote", on_delete=models.CASCADE, related_name="notifications", null=True, blank=True)
    policy = models.ForeignKey(
        "InsurancePolicy",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        db_index=True,
    )
    insurance_company = models.ForeignKey(
        "InsuranceCompany",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        db_index=True,
    )
    event_type = models.CharField(max_length=40, blank=True, default="", db_index=True)
    title = models.CharField(max_length=140)
    message = models.TextField(blank=True, default="")
    action_url = models.CharField(
        max_length=400,
        blank=True,
        default="",
        help_text="Relative portal path opened when the user clicks this notification.",
    )
    data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured amounts shown as a breakdown in Pulse (premium, fees, commission).",
    )
    level = models.CharField(max_length=20, choices=Level.choices, default=Level.WARNING, db_index=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["is_read", "-created_at"]
        indexes = [
            models.Index(fields=["user", "is_read", "-created_at"]),
        ]

    def __str__(self):
        return f"Notification({self.user_id}, read={self.is_read})"


class SiteNews(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="site_news",
        help_text="Organization this announcement belongs to. It is shown only to that organization.",
    )
    published_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="published_site_news",
    )
    title = models.CharField(max_length=200)
    content = models.TextField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Site News"
        verbose_name_plural = "Site News"
        ordering = ["-created_at"]


class SiteNewsRead(models.Model):
    """Tracks which announcements a user has opened."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="site_news_reads")
    news = models.ForeignKey(SiteNews, on_delete=models.CASCADE, related_name="reads")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "news")
        indexes = [
            models.Index(fields=["user", "news"]),
        ]

    def __str__(self):
        return f"SiteNewsRead(user={self.user_id}, news={self.news_id})"


class ClientIntake(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending Review"
        PROCESSING = "processing", "In Progress"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="intakes")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    
    # Client Data
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True, default="")
    email = models.EmailField(blank=True, null=True)
    phone_number = models.CharField(max_length=20, blank=True, default="")
    dob = models.DateField(blank=True, null=True)
    gender = models.CharField(max_length=20, blank=True, null=True)
    driver_license = models.CharField(max_length=50, blank=True, default="")
    ssn_last_4 = models.CharField(max_length=4, blank=True, default="")

    # Commercial / Business Account
    is_commercial = models.BooleanField(default=False)
    business_name = models.CharField(max_length=200, blank=True, default="")
    business_ein = models.CharField(max_length=20, blank=True, default="")
    
    # Address Data
    building_no = models.CharField(max_length=20, blank=True, default="")
    street_address = models.CharField(max_length=200, blank=True, default="")
    apartment = models.CharField(max_length=50, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=2, default="NY", blank=True)
    zip_code = models.CharField(max_length=10, blank=True, default="")
    county = models.CharField(max_length=100, blank=True, default="")
    
    # Vehicle Data
    vin = models.CharField(max_length=50)
    year = models.IntegerField(blank=True, null=True)
    make = models.CharField(max_length=100, blank=True, default="")
    model = models.CharField(max_length=100, blank=True, default="")
    vehicle_type = models.CharField(max_length=50, default="passenger")
    body_type = models.CharField(max_length=50, blank=True, null=True)
    fuel_type = models.CharField(max_length=50, default="gas")
    color = models.CharField(max_length=50, blank=True, default="")
    weight = models.CharField(max_length=50, blank=True, default="")
    cylinders = models.CharField(max_length=20, blank=True, default="")
    
    # Dealer / referral partner (when source is dealer or referral)
    SOURCE_CHOICES = list(INTAKE_SOURCE_CHOICES)
    source = models.CharField(max_length=50, choices=SOURCE_CHOICES, default="google_search")

    # Linked Referral Space partner (when source is dealer or referral)
    selected_referral = models.ForeignKey(
        Referral,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="intakes",
    )
    partner_name = models.CharField(max_length=150, blank=True, default="")
    partner_phone = models.CharField(max_length=20, blank=True, default="")
    partner_email = models.EmailField(blank=True, null=True)
    partner_address = models.TextField(blank=True, default="")

    # Client note to create on profile approval
    intake_note = models.TextField(blank=True, default="")

    # Transaction Details
    transaction_type = models.CharField(max_length=100, default="Registration and Title")
    insurance_company = models.CharField(max_length=150, blank=True, default="")
    insurance_policy_number = models.CharField(max_length=100, blank=True, default="")
    insurance_effective_date = models.DateField(blank=True, null=True)
    insurance_expiration_date = models.DateField(blank=True, null=True)
    insurance_monthly_payment = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Optional monthly insurance payment",
    )
    
    # Document Uploads
    mv82_file = models.FileField(upload_to="intake_docs/mv82/", blank=True, null=True)
    dtf802_file = models.FileField(upload_to="intake_docs/dtf802/", blank=True, null=True)
    dtf803_file = models.FileField(upload_to="intake_docs/dtf803/", blank=True, null=True)
    other_docs = models.FileField(upload_to="intake_docs/other/", blank=True, null=True)
    insurance_id_card = models.FileField(
        upload_to="intake_docs/insurance_id/",
        blank=True,
        null=True,
        help_text="Insurance ID card (PDF only).",
    )
    driver_license_image = models.FileField(
        upload_to="intake_docs/license/",
        blank=True,
        null=True,
        help_text="Driver license photo used to read name, date of birth, and gender.",
    )
    title_image = models.FileField(
        upload_to="intake_docs/title/",
        blank=True,
        null=True,
        help_text="Title photo used to read the VIN.",
    )

    requested_services = models.JSONField(default=list, blank=True)

    # MV-82 Comprehensive Fields
    mv82_transaction_type = models.CharField(max_length=100, blank=True, default="")
    plate_to_transfer = models.CharField(max_length=50, blank=True, default="")
    is_registrant_owner = models.BooleanField(default=True)
    
    # Owner Information (If different from registrant)
    owner_name = models.CharField(max_length=200, blank=True, default="")
    owner_nys_id = models.CharField(max_length=50, blank=True, default="")
    owner_dob = models.DateField(blank=True, null=True)
    
    # Co-Registrant Information
    co_registrant_name = models.CharField(max_length=200, blank=True, default="")
    co_registrant_nys_id = models.CharField(max_length=50, blank=True, default="")
    co_registrant_dob = models.DateField(blank=True, null=True)
    
    # Technical Vehicle Details
    odometer_reading = models.CharField(max_length=50, blank=True, default="")
    odometer_status = models.CharField(max_length=50, blank=True, default="") # Actual, Exceeds, Not Actual
    max_gross_weight = models.CharField(max_length=50, blank=True, default="")
    seating_capacity = models.CharField(max_length=20, blank=True, default="")
    num_axles = models.CharField(max_length=20, blank=True, default="")
    
    # Residential Address (If different from Mailing Address)
    residence_address_same = models.BooleanField(default=True)
    residence_building_no = models.CharField(max_length=20, blank=True, default="")
    residence_street_address = models.CharField(max_length=200, blank=True, default="")
    residence_apartment = models.CharField(max_length=50, blank=True, default="")
    residence_city = models.CharField(max_length=100, blank=True, default="")
    residence_state = models.CharField(max_length=2, default="NY", blank=True)
    residence_zip_code = models.CharField(max_length=10, blank=True, default="")
    residence_county = models.CharField(max_length=100, blank=True, default="")
    
    # Lienholder Information
    has_lien = models.BooleanField(default=False)
    lien_filing_code = models.CharField(max_length=5, blank=True, default="")
    lienholder_name = models.CharField(max_length=200, blank=True, default="")
    lienholder_address = models.CharField(max_length=255, blank=True, default="")
    
    # Lease/Rental/Bus Information
    is_leased = models.BooleanField(default=False)
    lessor_name = models.CharField(max_length=200, blank=True, default="")
    lessor_address = models.CharField(max_length=255, blank=True, default="")
    is_rental = models.BooleanField(default=False)
    is_bus = models.BooleanField(default=False)

    # Internal Tracking
    additional_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    processed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="processed_intakes")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Client Intake"
        verbose_name_plural = "Client Intakes"

    @property
    def name(self):
        if self.is_commercial and self.business_name:
            return self.business_name
        parts = [self.first_name, getattr(self, "middle_name", ""), self.last_name]
        return " ".join(p.strip() for p in parts if p and p.strip())

    @property
    def estimated_sales_tax(self):
        from .intake_fee_estimates import get_fee_estimate

        return get_fee_estimate(self.additional_data, "estimated_sales_tax")

    @property
    def estimated_dmv_fees(self):
        from .intake_fee_estimates import get_fee_estimate

        return get_fee_estimate(self.additional_data, "estimated_dmv_fees")

    @property
    def has_fee_estimates(self):
        return self.estimated_sales_tax is not None or self.estimated_dmv_fees is not None

    def __str__(self):
        return f"Intake: {self.name} ({self.organization.name})"


class Space(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="spaces")
    key = models.CharField(max_length=60)
    kind = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="inventory uses the shared stock, sales, and invoice desk. Blank keeps the space's own page.",
    )
    label = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    logo = models.ImageField(
        upload_to="space_logos/",
        blank=True,
        null=True,
        help_text="Custom logo shown on the Spaces home cards and space documents/receipts.",
    )
    business_address = models.TextField(
        blank=True,
        default="",
        help_text="Address shown on space invoices, reports, and receipts",
    )
    business_phone = models.CharField(max_length=40, blank=True, default="")
    business_email = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("organization", "key")
        ordering = ["label"]

    def __str__(self):
        return f"{self.label} ({self.organization.name})"


class DocumentFolder(models.Model):
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="document_folders")
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="document_folders",
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
    )
    name = models.CharField(max_length=200)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="document_folders_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["space", "parent", "name"],
                name="unique_document_folder_name_per_parent",
            ),
        ]

    def __str__(self):
        return self.name


class SpaceDocumentType(models.Model):
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="document_types")
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="document_types",
    )
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("space", "name")

    def __str__(self):
        return self.name


class SpaceDocumentRecord(models.Model):
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="document_records")
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="document_records",
    )
    folder = models.ForeignKey(
        DocumentFolder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents",
    )
    document_type = models.ForeignKey(
        SpaceDocumentType,
        on_delete=models.PROTECT,
        related_name="records",
    )
    record_number = models.CharField(max_length=40, blank=True, default="", db_index=True)
    order_number = models.CharField(max_length=80, blank=True, default="")
    range_start = models.CharField(max_length=80, blank=True, default="")
    range_end = models.CharField(max_length=80, blank=True, default="")
    quantity = models.PositiveIntegerField(default=0)
    label = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Name shown for this document. Renaming also saves the attached file under this name.",
    )
    file = models.FileField(upload_to="space_documents/%Y/%m/", blank=True, null=True)
    notes = models.TextField(blank=True, default="")
    added_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="space_documents_added",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.record_number or self.display_name or f"DOC-{self.id}"

    @property
    def display_name(self):
        label = (self.label or "").strip()
        if label:
            return label
        stored = getattr(self.file, "name", "") or ""
        if stored:
            return stored.rsplit("/", 1)[-1]
        return self.record_number or ""

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        if is_new and not self.record_number:
            number = f"DOC-{self.organization_id}-{self.id:05d}"
            SpaceDocumentRecord.objects.filter(pk=self.pk).update(record_number=number)
            self.record_number = number


def space_important_document_upload_path(instance, filename):
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m")
    return (
        f"space_important_docs/{instance.organization_id}/"
        f"{instance.space_id}/{stamp}/{filename}"
    )


class SpaceImportantDocument(models.Model):
    """Space-level important documents (contracts, licenses, agreements) for Motor Club, DDC, etc."""

    class Category(models.TextChoices):
        CONTRACT = "contract", "Contract"
        LICENSE = "license", "License"
        AGREEMENT = "agreement", "Agreement"
        CERTIFICATE = "certificate", "Certificate"
        OTHER = "other", "Other"

    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="important_documents",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="space_important_documents",
    )
    title = models.CharField(max_length=200)
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.OTHER,
    )
    file = models.FileField(upload_to=space_important_document_upload_path)
    notes = models.TextField(blank=True, default="")
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_space_important_documents",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def file_extension(self):
        name = (self.file.name or "").rsplit(".", 1)
        return name[-1].lower() if len(name) > 1 else ""

    @property
    def is_previewable_image(self):
        return self.file_extension in {"jpg", "jpeg", "png", "gif", "webp"}

    @property
    def is_previewable_pdf(self):
        return self.file_extension == "pdf"


class KnowledgeHubMaterial(models.Model):
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="materials")
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sub_materials",
        help_text="Parent roadmap step for nesting sub-steps",
    )
    roadmap_name = models.CharField(
        max_length=100,
        default="General Roadmap",
        help_text="Name of the training roadmap this step belongs to",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    file = models.FileField(upload_to="knowledge_hub/", blank=True, null=True, help_text="Upload training PDF, document, or media file")
    external_url = models.URLField(blank=True, default="", help_text="Optional link to external video, course, or doc")
    step_number = models.PositiveIntegerField(default=1, help_text="Roadmap step order (1, 2, 3...)")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["step_number", "created_at"]
        verbose_name = "Knowledge Hub Material"
        verbose_name_plural = "Knowledge Hub Materials"

    def __str__(self):
        return f"{self.step_number}. {self.title}"


class InventoryCategory(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_categories")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_categories")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("space", "name")
        ordering = ["name"]

    def __str__(self):
        return self.name


class InventoryProduct(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_products")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_products")
    category = models.ForeignKey(
        InventoryCategory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
    )
    name = models.CharField(max_length=200)
    sku = models.CharField(max_length=80, blank=True, default="")
    description = models.TextField(blank=True, default="")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    cost_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Last unit cost from supplier",
    )
    primary_supplier = models.ForeignKey(
        "InventorySupplier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
    )
    quantity = models.IntegerField(default=0)
    low_stock_threshold = models.IntegerField(default=5)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    @property
    def total_value(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return self.name


class InventoryBuyer(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_buyers")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_buyers")
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class InventoryInvoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Credit/Debit Card"
        ZELLE = "zelle", "Zelle"
        CHECK = "check", "Check"
        OTHER = "other", "Other"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_invoices")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_invoices")
    invoice_number = models.CharField(max_length=40, unique=True)
    buyer = models.ForeignKey(
        InventoryBuyer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
    )
    buyer_name = models.CharField(max_length=200)
    buyer_phone = models.CharField(max_length=40, blank=True, default="")
    buyer_email = models.EmailField(blank=True, default="")
    buyer_address = models.TextField(blank=True, default="")
    invoice_date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    notes = models.TextField(blank=True, default="")
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    sales_tax = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_invoices_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-invoice_date", "-created_at"]

    def __str__(self):
        return f"{self.invoice_number} — {self.buyer_name}"


class InventoryInvoiceLine(models.Model):
    invoice = models.ForeignKey(InventoryInvoice, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(
        InventoryProduct,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoice_lines",
    )
    description = models.CharField(max_length=255)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        ordering = ["id"]

    def save(self, *args, **kwargs):
        self.line_total = Decimal(self.quantity) * self.unit_price
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.description} x{self.quantity}"


class InventoryStockMovement(models.Model):
    class MovementType(models.TextChoices):
        SALE = "sale", "Sale"
        RECEIVE = "receive", "Stock Received"
        ADJUSTMENT = "adjustment", "Manual Adjustment"
        RETURN = "return", "Return"

    product = models.ForeignKey(InventoryProduct, on_delete=models.CASCADE, related_name="stock_movements")
    movement_type = models.CharField(max_length=20, choices=MovementType.choices)
    quantity_change = models.IntegerField()
    quantity_after = models.IntegerField()
    reference = models.CharField(max_length=80, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_stock_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.product.name}: {self.quantity_change:+d}"


class InventorySupplier(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_suppliers")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_suppliers")
    name = models.CharField(max_length=200)
    company_name = models.CharField(max_length=200, blank=True, default="")
    contact_person = models.CharField(max_length=120, blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class InventoryPurchase(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="inventory_purchases")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="inventory_purchases")
    supplier = models.ForeignKey(InventorySupplier, on_delete=models.CASCADE, related_name="purchases")
    purchase_number = models.CharField(max_length=40, unique=True)
    purchase_date = models.DateField()
    notes = models.TextField(blank=True, default="")
    total_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_purchases_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-purchase_date", "-created_at"]

    def __str__(self):
        return f"{self.purchase_number} — {self.supplier.name}"


class InventoryPurchaseLine(models.Model):
    purchase = models.ForeignKey(InventoryPurchase, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(
        InventoryProduct,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_lines",
    )
    description = models.CharField(max_length=255)
    quantity = models.PositiveIntegerField(default=1)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        ordering = ["id"]

    def save(self, *args, **kwargs):
        self.line_total = Decimal(self.quantity) * self.unit_cost
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.description} x{self.quantity}"


def ezpass_batch_doc_upload_to(instance, filename):
    return f"ezpass_manifests/{instance.organization_id}/{filename}"


class EZPassBatch(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="ezpass_batches")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="ezpass_batches")
    batch_number = models.CharField(max_length=50)
    supplier_name = models.CharField(max_length=150, default="NYS Thruway Authority / E-ZPass NY")
    received_date = models.DateField(default=timezone.localdate)
    quantity = models.PositiveIntegerField(default=0)
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("25.00"))
    total_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tag_prefix = models.CharField(max_length=20, blank=True, default="")
    tag_range_start = models.CharField(max_length=40, blank=True, default="")
    tag_range_end = models.CharField(max_length=40, blank=True, default="")
    document = models.FileField(upload_to=ezpass_batch_doc_upload_to, blank=True, null=True, help_text="Manifest, packing slip, or delivery receipt")
    document_name = models.CharField(max_length=200, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ezpass_batches_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-received_date", "-created_at"]

    def __str__(self):
        return f"Batch {self.batch_number} ({self.quantity} tags)"


class EZPassTag(models.Model):
    class TagType(models.TextChoices):
        INTERIOR = "interior", "Interior Windshield"
        EXTERIOR = "exterior", "Exterior License Plate Mount"
        COMMERCIAL = "commercial", "Commercial / Fleet"
        MOTORCYCLE = "motorcycle", "Motorcycle"

    class Status(models.TextChoices):
        IN_STOCK = "in_stock", "In Stock"
        SOLD = "sold", "Assigned / Sold"
        DEFECTIVE = "defective", "Defective / Returned"
        LOST = "lost", "Lost / Damaged"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Credit / Debit Card"
        ZELLE = "zelle", "Zelle"
        CHECK = "check", "Check"
        OTHER = "other", "Other"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="ezpass_tags")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="ezpass_tags")
    batch = models.ForeignKey(
        EZPassBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tags",
    )
    tag_number = models.CharField(max_length=50, db_index=True)
    tag_type = models.CharField(max_length=20, choices=TagType.choices, default=TagType.INTERIOR)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_STOCK, db_index=True)

    # Financial details
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("25.00"), help_text="Cost paid to authority")
    retail_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("35.00"), help_text="Total price charged to customer")
    toll_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("25.00"), help_text="Pre-funded toll balance on tag")
    convenience_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("10.00"), help_text="Office retail fee")

    # Assignment & Customer Details
    customer_name = models.CharField(max_length=150, blank=True, default="")
    customer_phone = models.CharField(max_length=40, blank=True, default="")
    customer_email = models.EmailField(blank=True, default="")
    customer_address = models.TextField(blank=True, default="")
    plate_number = models.CharField(max_length=20, blank=True, default="")
    plate_state = models.CharField(max_length=10, blank=True, default="NY")
    vehicle_year = models.CharField(max_length=10, blank=True, default="")
    vehicle_make = models.CharField(max_length=50, blank=True, default="")
    vehicle_model = models.CharField(max_length=50, blank=True, default="")
    vehicle_vin = models.CharField(max_length=30, blank=True, default="")

    assigned_at = models.DateTimeField(null=True, blank=True)
    assigned_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_ezpass_tags",
    )
    invoice = models.ForeignKey(
        InventoryInvoice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ezpass_tags",
    )
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    notes = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-assigned_at", "-created_at"]
        unique_together = ("space", "tag_number")

    @property
    def profit(self):
        return self.retail_price - self.cost_price

    @property
    def is_in_stock(self):
        return self.status == self.Status.IN_STOCK


def ezpass_client_doc_upload_to(instance, filename):
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m")
    return f"ezpass_client_docs/{instance.organization_id}/{instance.space_id}/{stamp}/{filename}"


class EZPassClientDocument(models.Model):
    """A file attached to the customer of an issued E-ZPass tag (ID, registration, application…)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="ezpass_client_documents")
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name="ezpass_client_documents")
    tag = models.ForeignKey(
        EZPassTag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_documents",
    )
    customer_name = models.CharField(max_length=150, blank=True, default="", db_index=True)
    customer_phone = models.CharField(max_length=40, blank=True, default="")
    plate_number = models.CharField(max_length=20, blank=True, default="")
    title = models.CharField(max_length=200)
    file = models.FileField(upload_to=ezpass_client_doc_upload_to)
    original_name = models.CharField(max_length=255, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_ezpass_client_documents",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} ({self.customer_name})"

    @property
    def file_extension(self):
        name = (self.original_name or self.file.name or "").rsplit(".", 1)
        return name[-1].lower() if len(name) > 1 else ""


class UserSession(models.Model):
    """
    Tracks the single allowed active session per user.
    Stored in the database (not cache) so it works correctly on
    multi-worker production servers (gunicorn, etc.).
    """
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="active_session")
    session_key = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "core_user_session"

    def __str__(self):
        return f"{self.user.username} → {self.session_key[:8]}..."


class InsuranceWholesaler(models.Model):
    """A wholesaler (MGA / broker) the agency writes carriers through."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="insurance_wholesalers")
    name = models.CharField(max_length=120)
    contact_name = models.CharField(max_length=120, blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    notes = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="uniq_insurance_wholesaler_org_name"),
        ]
        verbose_name = "Insurance wholesaler"
        verbose_name_plural = "Insurance wholesalers"

    def __str__(self):
        return self.name


class InsuranceCompany(models.Model):
    class BrokerArrangement(models.TextChoices):
        BR = "br", "BR — Take broker fees"
        BC = "bc", "BC — No broker fees"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="insurance_companies")
    name = models.CharField(max_length=120)
    license_number = models.CharField(max_length=80, blank=True, default="")
    license_effective_date = models.DateField(null=True, blank=True)
    license_expiration_date = models.DateField(null=True, blank=True)
    license_alert_days = models.PositiveSmallIntegerField(
        default=5,
        help_text="Show a renewal alert this many days before the license expires.",
    )
    broker_arrangement = models.CharField(
        max_length=10,
        choices=BrokerArrangement.choices,
        blank=True,
        default="",
        help_text="BR = take broker fees; BC = do not take broker fees.",
    )
    naic = models.CharField(
        max_length=10,
        blank=True,
        default="",
        help_text="NAIC company code printed on the insurance identification card.",
    )
    quote_portal_url = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text="Carrier quoting site the agent opens after the rating packet is ready.",
    )
    quote_for_auto = models.BooleanField(
        default=False,
        help_text="Show this carrier when the team compares an auto quote.",
    )
    quote_for_commercial = models.BooleanField(
        default=False,
        help_text="Show this carrier when the team compares a commercial quote.",
    )
    wholesalers = models.ManyToManyField(
        InsuranceWholesaler,
        blank=True,
        related_name="companies",
        help_text="Wholesalers this carrier can be written through.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("organization", "name")
        verbose_name = "Insurance company"
        verbose_name_plural = "Insurance companies"

    def __str__(self):
        return self.name

    @property
    def takes_broker_fees(self) -> bool:
        return self.broker_arrangement == self.BrokerArrangement.BR

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        if self.license_alert_days is not None and self.license_alert_days < 1:
            raise ValidationError({"license_alert_days": "Alert days must be at least 1."})
        if self.license_alert_days is not None and self.license_alert_days > 365:
            raise ValidationError({"license_alert_days": "Alert days cannot exceed 365."})
        if (
            self.license_effective_date
            and self.license_expiration_date
            and self.license_expiration_date < self.license_effective_date
        ):
            raise ValidationError(
                {"license_expiration_date": "Expiration date cannot be before the effective date."}
            )


class InsurancePolicy(models.Model):
    class StageChoices(models.TextChoices):
        QUOTE = "quote", "Quote"
        BOUND = "bound", "Bound"
        ENDORSEMENT = "endorsement", "Endorsement"

    QUOTE_STAGES = frozenset({StageChoices.QUOTE})
    BOUND_STAGES = frozenset({StageChoices.BOUND})
    DEFAULT_COMMISSION_RATE = Decimal("10.00")

    class StatusChoices(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        PENDING = "pending", "Pending"
        REJECTED = "rejected", "Rejected"

    class SourceChoices(models.TextChoices):
        WALK_IN = "walk_in", "Walk-In"
        GOOGLE_SEARCH = "google_search", "Google Search"
        META_PLATFORM = "meta_platform", "Meta Platform"
        GOOGLE_CAMPAIGNS = "google_campaigns", "Google Campaigns"
        EXISTING_CLIENT = "existing_client", "Existing Client"
        LOST_CLIENT = "lost_client", "Lost Client"
        DEALER = "dealer", "Dealer"
        REFERRAL = "referral", "Referral"
        COLD_CALLING = "cold_calling", "Cold Calling"

    class BusinessTypeChoices(models.TextChoices):
        NEW_BUSINESS = "new_business", "New Business"
        RENEWAL = "renewal", "Renewal"
        AUTO_RENEWAL = "auto_renewal", "Auto-Renewal"
        REWRITE = "rewrite", "Rewrite"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="insurance_policies")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="insurance_policies")
    policy_number = models.CharField(max_length=100)
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policies",
    )
    wholesaler = models.ForeignKey(
        InsuranceWholesaler,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policies",
        help_text="Wholesaler the policy was written through; blank when written direct.",
    )
    premium = models.DecimalField(max_digits=12, decimal_places=2)
    broker_fee = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        default=None,
        help_text="Broker fee taken by the agent. Blank until it is entered.",
    )
    commission_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        default=None,
        help_text="Commission rate in percentage (e.g. 15.00 for 15%). Blank until it is entered.",
    )
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, default=None)
    INSURANCE_TYPE_CHOICES = [
        ("auto_personal", "AUTO PERSONAL"),
        ("motor_cycle", "MOTOR CYCLE"),
        ("commercial_auto", "COMMERCIAL AUTO"),
        ("trucking", "TRUCKING"),
        ("contractors", "CONTRACTORS"),
        ("landscaping", "LANDSCAPING"),
        ("dealer_plates", "DEALER PLATES"),
        ("home_owners", "HOME OWNERS"),
        ("ho3", "HO3"),
        ("ho4", "HO4"),
        ("ho6", "HO6"),
        ("dwelling", "DWELLING"),
        ("umbrella", "UMBRELLA"),
        ("business_owners_policy", "BUSINESS OWNERS POLICY"),
        ("general_liability", "GENERAL LIABILITY"),
        ("workers_compensation", "WORKERS COMPENSATION"),
        ("disability", "DISABILITY"),
    ]

    stage = models.CharField(max_length=20, choices=StageChoices.choices, default=StageChoices.QUOTE)
    status = models.CharField(max_length=20, choices=StatusChoices.choices, default=StatusChoices.ACTIVE)
    insurance_type = models.CharField(max_length=30, choices=INSURANCE_TYPE_CHOICES, blank=True, default="", help_text="Type of insurance policy")
    source = models.CharField(max_length=50, choices=SourceChoices.choices, default=SourceChoices.WALK_IN)
    business_type = models.CharField(max_length=50, choices=BusinessTypeChoices.choices, default=BusinessTypeChoices.NEW_BUSINESS)

    class PolicyPaymentMethod(models.TextChoices):
        CASH = "cash", "Cash"
        ZELLE = "zelle", "Zelle"
        CREDIT_CARD = "credit_card", "Credit Card"
        CHECKS = "checks", "Checks"

    payment_method = models.CharField(
        max_length=20,
        choices=PolicyPaymentMethod.choices,
        blank=True,
        default="",
        help_text="How the broker fee was collected",
    )
    bound_date = models.DateField(blank=True, null=True, help_text="Date the policy was bound")
    added_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="added_insurance_policies", help_text="Agent who added this policy/quote")
    
    start_date = models.DateField()
    end_date = models.DateField()
    renewal_date = models.DateField(
        blank=True,
        null=True,
        help_text="Renewal / next-term date (usually set from DEC expiration).",
    )
    named_insured = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Named insured from DEC (falls back to client name in overview).",
    )
    insured_address = models.CharField(max_length=500, blank=True, default="")
    vin = models.CharField(max_length=17, blank=True, default="")
    plate_number = models.CharField(max_length=50, blank=True, default="")
    driver_name = models.CharField(max_length=200, blank=True, default="")
    insurance_period_months = models.IntegerField(default=6, help_text="Total insurance period in months")
    inactive_date = models.DateField(blank=True, null=True, help_text="Date the policy became inactive")
    unearned_commission = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, blank=True)
    commission_received = models.BooleanField(
        default=False,
        help_text="When checked, this policy's commission counts toward Received Commission.",
    )
    producer = models.ForeignKey(
        "InsuranceProducer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="policies",
    )
    producer_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Producer percentage for this policy (starts from the producer's default).",
    )
    producer_rate_basis = models.CharField(max_length=20, blank=True, default="")
    producer_payout = models.CharField(max_length=20, blank=True, default="")
    producer_commission_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Total producer commission for the full term at the current premium.",
    )
    commission_paid = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Amount the carrier actually paid on the matched commission statement.",
    )

    class PhotoInspection(models.TextChoices):
        NOT_REQUIRED = "not_required", "Not required"
        REQUIRED = "required", "Required"
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        WAIVED = "waived", "Waived"

    photo_inspection_status = models.CharField(
        max_length=20,
        choices=PhotoInspection.choices,
        blank=True,
        default="",
    )
    photo_inspection_on = models.DateField(null=True, blank=True)
    compensation_disclosed_at = models.DateTimeField(null=True, blank=True)
    coverages_need_review = models.BooleanField(
        default=False,
        help_text="Set when a declaration is imported, until someone checks the limits against the PDF.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Insurance policy"
        verbose_name_plural = "Insurance policies"
        indexes = [
            models.Index(fields=["organization", "stage", "bound_date"], name="core_pol_org_stg_bound_idx"),
            models.Index(fields=["organization", "stage", "status"], name="core_inspol_org_stage_stat_idx"),
            models.Index(fields=["organization", "insurance_company", "stage"], name="core_inspol_org_co_stage_idx"),
        ]

    def __str__(self):
        return f"{self.policy_number} - {self.client.name if self.client else 'Unknown'}"

    def save(self, *args, **kwargs):
        # Convert dates to date objects if they are strings
        from datetime import date, datetime
        
        def _parse_date(val):
            if not val:
                return None
            if isinstance(val, (date, datetime)):
                if isinstance(val, datetime):
                    return val.date()
                return val
            try:
                return datetime.strptime(str(val).strip(), "%Y-%m-%d").date()
            except ValueError:
                return None

        self.start_date = _parse_date(self.start_date)
        self.end_date = _parse_date(self.end_date)
        self.inactive_date = _parse_date(self.inactive_date)
        self.renewal_date = _parse_date(self.renewal_date)
        if self.renewal_date is None and self.end_date:
            self.renewal_date = self.end_date

        if self.commission_rate is None or self.commission_rate <= Decimal("0.00"):
            if self.premium and self.premium > Decimal("0.00"):
                self.commission_rate = self.DEFAULT_COMMISSION_RATE
                self.commission_amount = Decimal(str(self.premium)) * (self.commission_rate / Decimal("100.00"))
            else:
                self.commission_amount = None
        else:
            premium = self.premium if self.premium is not None else Decimal("0.00")
            self.commission_amount = Decimal(str(premium)) * (Decimal(str(self.commission_rate)) / Decimal("100.00"))

        from .insurance_producers import producer_total_for_policy

        self.producer_commission_amount = producer_total_for_policy(self)
        
        from .insurance_commissions import calculate_unearned_commission

        if self.status == self.StatusChoices.INACTIVE:
            if self.stage == self.StageChoices.QUOTE:
                self.stage = self.StageChoices.BOUND
            self.unearned_commission = calculate_unearned_commission(
                self.commission_amount,
                self.start_date,
                self.end_date,
                self.inactive_date,
                insurance_period_months=self.insurance_period_months,
                premium=self.premium,
                commission_rate=self.commission_rate,
            )
        else:
            self.unearned_commission = Decimal("0.00")

        super().save(*args, **kwargs)


def insurance_policy_document_upload_to(instance, filename):
    return f"insurance_policy_documents/{instance.policy_id}/{filename}"


class InsurancePolicyDocument(models.Model):
    """Document attached to an insurance CRM policy (e.g. declaration page)."""

    class DocumentType(models.TextChoices):
        DECLARATION_PAGE = "declaration_page", "Declaration Page"
        ID_CARDS = "id_cards", "ID Cards"
        PAYMENT_RECEIPT = "payment_receipt", "Payment Receipt"
        OTHER = "other", "Other"

    policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    document_type = models.CharField(
        max_length=30,
        choices=DocumentType.choices,
        default=DocumentType.OTHER,
    )
    title = models.CharField(max_length=200)
    file = models.FileField(upload_to=insurance_policy_document_upload_to, blank=True, null=True)
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="insurance_policy_documents_uploaded",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Insurance policy document"
        verbose_name_plural = "Insurance policy documents"

    def __str__(self):
        return self.title


class InsurancePolicyInstallment(models.Model):
    """Light payment-schedule row for next-due display on insurance policies."""

    policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.CASCADE,
        related_name="installments",
    )
    installment_number = models.PositiveSmallIntegerField(
        help_text="0 = deposit / down payment; bills start at 1.",
    )
    due_date = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    installment_fee = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    is_paid = models.BooleanField(default=False)
    notes = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["due_date", "installment_number"]
        unique_together = ("policy", "installment_number")
        verbose_name = "Insurance policy installment"
        verbose_name_plural = "Insurance policy installments"

    @property
    def total_due(self):
        return (self.amount + self.installment_fee).quantize(Decimal("0.01"))

    @property
    def is_deposit(self) -> bool:
        if self.installment_number == 0:
            return True
        notes = (self.notes or "").strip().lower()
        return notes in {"deposit", "down payment"} or notes.startswith("deposit")

    @property
    def display_number(self) -> str:
        return "Deposit" if self.is_deposit else str(self.installment_number)

    def __str__(self):
        return f"{self.display_number} — {self.policy.policy_number}"


class InsurancePolicyVehicle(models.Model):
    """Vehicle listed on an insurance policy declaration schedule."""

    policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.CASCADE,
        related_name="policy_vehicles",
    )
    auto_number = models.PositiveSmallIntegerField(default=1)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    make = models.CharField(max_length=60, blank=True, default="")
    vin = models.CharField(max_length=17, blank=True, default="")
    plate_number = models.CharField(max_length=50, blank=True, default="")
    effective_date = models.DateField(null=True, blank=True)
    expiration_date = models.DateField(null=True, blank=True)
    lienholder_name = models.CharField(max_length=200, blank=True, default="")
    lienholder_address = models.CharField(max_length=300, blank=True, default="")
    dmv_vehicle = models.ForeignKey(
        "Vehicle",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="insurance_policy_vehicles",
    )

    class Meta:
        ordering = ["auto_number"]
        unique_together = ("policy", "auto_number")

    def __str__(self):
        return f"#{self.auto_number} {self.year or ''} {self.make} — {self.policy.policy_number}".strip()


class InsurancePolicyDriver(models.Model):
    """Driver listed on an insurance policy declaration schedule."""

    policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.CASCADE,
        related_name="policy_drivers",
    )
    name = models.CharField(max_length=200)
    date_of_birth = models.DateField(null=True, blank=True)
    license_number = models.CharField(max_length=40, blank=True, default="")
    license_state = models.CharField(max_length=2, blank=True, default="")
    relationship = models.CharField(max_length=40, blank=True, default="")
    is_excluded = models.BooleanField(default=False)
    sr22_required = models.BooleanField(default=False)
    sr22_state = models.CharField(max_length=2, blank=True, default="")
    sr22_filed_on = models.DateField(null=True, blank=True)
    effective_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} — {self.policy.policy_number}"


class DailyPaymentTransaction(models.Model):
    class PaymentType(models.TextChoices):
        NEW_BUSINESS = "new_business", "New Business"
        RENEWAL = "renewal", "Renewal"
        MONTHLY_PAYMENT = "monthly_payment", "Monthly Payment"
        ENDORSEMENT = "endorsement", "Endorsement"
        MISC = "misc", "Misc"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Cash"
        ZELLE = "zelle", "Zelle"
        CREDIT_CARD = "credit_card", "Client's Credit Card"
        CARD_TERMINAL = "card_terminal", "Credit Card Terminal"
        CHECKS = "checks", "Checks"
        PAYMENT_HUB = "payment_hub", "Payment Hub"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="daily_payment_transactions")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="daily_payment_transactions")
    insurance_policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="daily_payment_transactions",
    )
    insurance_company = models.ForeignKey(
        "InsuranceCompany",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="daily_payment_transactions",
    )
    policy_number = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Policy number shown on the payment receipt.",
    )
    coverage = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Coverage type shown on the payment receipt (e.g. Liability, Owned).",
    )
    next_payment_due = models.DateField(
        null=True,
        blank=True,
        help_text="Next installment due date shown on the receipt.",
    )
    next_payment_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Next installment amount shown on the receipt.",
    )
    remaining_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Remaining balance shown on the receipt.",
    )
    remaining_payments = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Number of remaining payments shown on the receipt.",
    )
    section_2119 = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Section 2119 fee amount shown on new business / renewal receipts.",
    )
    credit_card_fee = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional credit card fee; shown on the receipt only when greater than zero.",
    )
    broker_fee = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional service-other-than-insurance amount; shown on the receipt only when greater than zero.",
    )
    transaction_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_type = models.CharField(max_length=30, choices=PaymentType.choices)
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_daily_payments",
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_daily_payments",
    )
    updated_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    is_cleared = models.BooleanField(default=False, help_text="Bank has cleared this payment")
    cleared_date = models.DateField(null=True, blank=True, help_text="Date the bank cleared the amount")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-created_at"]
        verbose_name = "Daily payment"
        verbose_name_plural = "Daily payments"

    def __str__(self):
        return f"{self.transaction_date} — {self.client} — ${self.amount}"


class ClientChatMessage(models.Model):
    """Realtime chat message between a client (mobile wallet) and agency staff."""

    class SenderRole(models.TextChoices):
        CLIENT = "client", "Client"
        STAFF = "staff", "Staff"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="client_chat_messages",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="chat_messages",
        db_index=True,
    )
    sender_role = models.CharField(max_length=12, choices=SenderRole.choices, db_index=True)
    staff_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="client_chat_messages_sent",
    )
    body = models.TextField()
    is_read_by_staff = models.BooleanField(default=False, db_index=True)
    is_read_by_client = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["client", "created_at"]),
            models.Index(fields=["client", "is_read_by_staff"]),
        ]

    def __str__(self):
        return f"Chat({self.client_id}, {self.sender_role}, {self.id})"


class BankAccount(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="bank_accounts")
    account_name = models.CharField(max_length=120)
    bank_name = models.CharField(max_length=120, blank=True, default="")
    account_number = models.CharField(max_length=50, blank=True, default="")
    balance = models.DecimalField(max_digits=15, decimal_places=2, default=0.00)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["account_name"]
        verbose_name = "Bank account"
        verbose_name_plural = "Bank accounts"

    def __str__(self):
        return f"{self.account_name} ({self.bank_name}) - ${self.balance}"


class BankTransaction(models.Model):
    class TransactionType(models.TextChoices):
        # Legacy types (existing rows + commission refund modal).
        INCOME = "income", "Income"
        EXPENSE = "expense", "Expense"
        # Primary log-transaction types for Insurance Finance CRM.
        INCOME_CREDIT_TRANSFER = "income_credit_transfer", "Income + Credit Transfer"
        EXPENSE_DEBIT_TRANSFER = "expense_debit_transfer", "Expenses + Debit Transfer"
        CREDIT_TRANSFER = "credit_transfer", "Credit Transfer"
        DEBIT_TRANSFER = "debit_transfer", "Debit Transfer"

    bank_account = models.ForeignKey(BankAccount, on_delete=models.CASCADE, related_name="transactions")
    insurance_company = models.ForeignKey(InsuranceCompany, on_delete=models.SET_NULL, null=True, blank=True, related_name="transactions")
    transaction_type = models.CharField(max_length=30, choices=TransactionType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.CharField(max_length=100)
    description = models.TextField(blank=True, default="")
    date = models.DateField(default=timezone.now)
    attachment = models.FileField(
        upload_to="bank_transactions/%Y/%m/",
        blank=True,
        null=True,
        help_text="Optional receipt, invoice, or supporting document.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]
        verbose_name = "Bank transaction"
        verbose_name_plural = "Bank transactions"
        indexes = [
            models.Index(fields=["bank_account", "date"], name="core_banktx_acct_date_idx"),
        ]

    def __str__(self):
        return f"{self.transaction_type.upper()}: ${self.amount} ({self.category})"

    @classmethod
    def income_metric_types(cls):
        return {cls.TransactionType.INCOME, cls.TransactionType.INCOME_CREDIT_TRANSFER}

    @classmethod
    def expense_metric_types(cls):
        return {cls.TransactionType.EXPENSE, cls.TransactionType.EXPENSE_DEBIT_TRANSFER}

    @classmethod
    def credit_transfer_metric_types(cls):
        return {
            cls.TransactionType.CREDIT_TRANSFER,
            cls.TransactionType.INCOME_CREDIT_TRANSFER,
        }

    @classmethod
    def debit_transfer_metric_types(cls):
        return {
            cls.TransactionType.DEBIT_TRANSFER,
            cls.TransactionType.EXPENSE_DEBIT_TRANSFER,
        }

    @classmethod
    def credit_transaction_types(cls):
        return cls.income_metric_types() | cls.credit_transfer_metric_types()

    @classmethod
    def debit_transaction_types(cls):
        return cls.expense_metric_types() | cls.debit_transfer_metric_types()

    @classmethod
    def log_transaction_types(cls):
        """Types offered in the Insurance Finance log-transaction modal."""
        return {
            cls.TransactionType.INCOME_CREDIT_TRANSFER,
            cls.TransactionType.EXPENSE_DEBIT_TRANSFER,
            cls.TransactionType.CREDIT_TRANSFER,
            cls.TransactionType.DEBIT_TRANSFER,
        }

    @classmethod
    def is_credit_type(cls, transaction_type):
        return transaction_type in cls.credit_transaction_types()

    @property
    def is_credit(self):
        return self.is_credit_type(self.transaction_type)

    @property
    def attachment_name(self):
        if not self.attachment:
            return ""
        return self.attachment.name.rsplit("/", 1)[-1]

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        old_amount = Decimal("0.00")
        old_type = ""
        old_account_id = None
        if not is_new:
            old_obj = BankTransaction.objects.select_related("bank_account").get(pk=self.pk)
            old_amount = old_obj.amount
            old_type = old_obj.transaction_type
            old_account_id = old_obj.bank_account_id
            # Revert previous balance effect on the original account.
            old_account = old_obj.bank_account
            if self.is_credit_type(old_type):
                old_account.balance -= old_amount
            else:
                old_account.balance += old_amount
            old_account.save(update_fields=["balance"])

        super().save(*args, **kwargs)

        account = self.bank_account
        if old_account_id and old_account_id == account.id:
            # Reload after revert so we apply against the reverted balance.
            account.refresh_from_db(fields=["balance"])
        if self.is_credit:
            account.balance += self.amount
        else:
            account.balance -= self.amount
        account.save(update_fields=["balance"])

    def delete(self, *args, **kwargs):
        account = self.bank_account
        if self.is_credit:
            account.balance -= self.amount
        else:
            account.balance += self.amount
        account.save(update_fields=["balance"])
        super().delete(*args, **kwargs)


def insurance_company_document_upload_path(instance, filename):
    return f"insurance_company_docs/{instance.insurance_company.id}/{filename}"


class InsuranceCompanyDocument(models.Model):
    insurance_company = models.ForeignKey(
        InsuranceCompany,
        on_delete=models.CASCADE,
        related_name="documents"
    )
    title = models.CharField(max_length=200, blank=True, default="")
    document = models.FileField(upload_to=insurance_company_document_upload_path)
    document_date = models.DateField(blank=True, null=True, help_text="Date associated with this document")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Insurance company document"
        verbose_name_plural = "Insurance company documents"

    def __str__(self):
        return f"{self.insurance_company.name} — {self.title or self.document.name}"


class MotorclubConfig(models.Model):
    """Per-PSB profit split configuration for Motor Club tiers ($35 / $50 / $75 / $100)."""

    organization = models.OneToOneField(
        Organization,
        on_delete=models.CASCADE,
        related_name="motorclub_config",
    )
    tier_35_provider_take = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("20.00"),
        help_text="Amount the Motor Club provider keeps from the $35 plan.",
    )
    tier_50_provider_take = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("28.00"),
        help_text="Amount the Motor Club provider keeps from the $50 plan.",
    )
    tier_75_provider_take = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("42.00"),
        help_text="Amount the Motor Club provider keeps from the $75 plan.",
    )
    tier_100_provider_take = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("55.00"),
        help_text="Amount the Motor Club provider keeps from the $100 plan.",
    )
    provider_profit_notes = models.TextField(
        blank=True,
        default="",
        help_text="Notes about Motor Club provider / company profit expectations.",
    )
    psb_profit_notes = models.TextField(
        blank=True,
        default="",
        help_text="Notes about PSB profit goals for Motor Club sales.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Motor Club configuration"

    def __str__(self):
        return f"Motor Club config — {self.organization.name}"


class MotorclubB2BPartner(models.Model):
    """Agency or company selling Motor Club through a B2B partnership."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="motorclub_b2b_partners",
    )
    name = models.CharField(max_length=160)
    contact_name = models.CharField(max_length=120, blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return self.name


class MotorclubMembership(models.Model):
    """Roadside assistance membership sold via insurance client, B2B, or direct."""

    class TierChoices(models.IntegerChoices):
        TIER_35 = 35, "$35 / year"
        TIER_50 = 50, "$50 / year"
        TIER_75 = 75, "$75 / year"
        TIER_100 = 100, "$100 / year"

    class ChannelChoices(models.TextChoices):
        INSURANCE_CLIENT = "insurance_client", "Insurance Client"
        B2B = "b2b", "B2B Partner"
        DIRECT = "direct", "Direct / Walk-In"

    class StatusChoices(models.TextChoices):
        ACTIVE = "active", "Active"
        PENDING = "pending", "Pending"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="motorclub_memberships",
    )
    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="motorclub_memberships",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="motorclub_memberships",
    )
    b2b_partner = models.ForeignKey(
        MotorclubB2BPartner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="memberships",
    )
    insurance_policy = models.ForeignKey(
        InsurancePolicy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motorclub_memberships",
        help_text="Optional link when sold to an existing insurance client.",
    )
    channel = models.CharField(
        max_length=20,
        choices=ChannelChoices.choices,
        default=ChannelChoices.DIRECT,
    )
    tier = models.PositiveSmallIntegerField(choices=TierChoices.choices)
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.ACTIVE,
    )
    membership_number = models.CharField(max_length=40, blank=True, default="")
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    provider_profit = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Motor Club provider / company profit for this membership.",
    )
    psb_profit = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="PSB profit for this membership.",
    )
    notes = models.TextField(blank=True, default="")
    added_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="added_motorclub_memberships",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        label = self.membership_number or f"MC-{self.id}"
        return f"{label} — {self.client.name} (${self.tier})"

    @property
    def tier_price(self):
        return Decimal(str(self.tier))

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        if is_new and not self.membership_number:
            number = f"MC-{self.organization_id}-{self.id:05d}"
            MotorclubMembership.objects.filter(pk=self.pk).update(membership_number=number)
            self.membership_number = number


class DefenseDrivingPackage(models.Model):
    """Admin-configurable Defense Driving course package with profit split defaults."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="defense_driving_packages",
    )
    name = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    provider_take = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Amount the course provider keeps from the package price.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return f"{self.name} (${self.price})"

    @property
    def psb_profit_default(self):
        price = Decimal(str(self.price or 0))
        take = Decimal(str(self.provider_take or 0))
        if take > price:
            take = price
        return price - take


class DefenseDrivingEnrollment(models.Model):
    """Client enrollment in a Defense Driving Course package."""

    class ChannelChoices(models.TextChoices):
        INSURANCE_CLIENT = "insurance_client", "Insurance Client"
        DIRECT = "direct", "Direct / Walk-In"

    class StatusChoices(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        PENDING = "pending", "Pending"
        CANCELLED = "cancelled", "Cancelled"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="defense_driving_enrollments",
    )
    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="defense_driving_enrollments",
    )
    client = models.ForeignKey(
        Client,
        on_delete=models.CASCADE,
        related_name="defense_driving_enrollments",
    )
    package = models.ForeignKey(
        DefenseDrivingPackage,
        on_delete=models.PROTECT,
        related_name="enrollments",
    )
    channel = models.CharField(
        max_length=20,
        choices=ChannelChoices.choices,
        default=ChannelChoices.DIRECT,
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.ACTIVE,
    )
    enrollment_number = models.CharField(max_length=40, blank=True, default="")
    certificate_number = models.CharField(max_length=80, blank=True, default="")
    start_date = models.DateField(blank=True, null=True)
    completion_date = models.DateField(blank=True, null=True)
    provider_profit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    psb_profit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    notes = models.TextField(blank=True, default="")
    added_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="added_defense_driving_enrollments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        label = self.enrollment_number or f"DDC-{self.id}"
        return f"{label} — {self.client.name}"

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        if is_new and not self.enrollment_number:
            number = f"DDC-{self.organization_id}-{self.id:05d}"
            DefenseDrivingEnrollment.objects.filter(pk=self.pk).update(
                enrollment_number=number
            )
            self.enrollment_number = number


def staff_photo_upload_path(instance, filename):
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m")
    return f"staff_photos/{instance.organization_id}/{stamp}/{filename}"


def staff_document_upload_path(instance, filename):
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m")
    return (
        f"staff_documents/{instance.organization_id}/"
        f"{instance.employee_id}/{stamp}/{filename}"
    )


class StaffEmployee(models.Model):
    """Employee profile stored in the Staff space (HR folder)."""

    class StatusChoices(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_LEAVE = "on_leave", "On Leave"
        TERMINATED = "terminated", "Terminated"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="staff_employees",
    )
    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="staff_employees",
    )
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    email = models.EmailField(blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    job_title = models.CharField(max_length=120, blank=True, default="")
    department = models.CharField(max_length=120, blank=True, default="")
    employment_status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.ACTIVE,
    )
    hire_date = models.DateField(blank=True, null=True)
    date_of_birth = models.DateField(blank=True, null=True)
    address = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=80, blank=True, default="")
    state = models.CharField(max_length=40, blank=True, default="")
    zip_code = models.CharField(max_length=20, blank=True, default="")
    emergency_contact_name = models.CharField(max_length=120, blank=True, default="")
    emergency_contact_phone = models.CharField(max_length=40, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    photo = models.ImageField(upload_to=staff_photo_upload_path, blank=True, null=True)
    linked_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="staff_employee_profiles",
        help_text="Optional link to a login user / agent account.",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_staff_employees",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["last_name", "first_name"]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def initials(self):
        parts = [self.first_name[:1], self.last_name[:1]]
        return "".join(p.upper() for p in parts if p)


class StaffDocument(models.Model):
    """Attachment on a staff employee profile (CV, ID, contract, etc.)."""

    class Category(models.TextChoices):
        CV = "cv", "CV / Resume"
        ID = "id", "ID / License"
        CONTRACT = "contract", "Contract"
        CERTIFICATE = "certificate", "Certificate"
        PAYROLL = "payroll", "Payroll"
        OTHER = "other", "Other"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="staff_documents",
    )
    employee = models.ForeignKey(
        StaffEmployee,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    title = models.CharField(max_length=200)
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.OTHER,
    )
    file = models.FileField(upload_to=staff_document_upload_path)
    notes = models.TextField(blank=True, default="")
    expires_at = models.DateField(
        blank=True,
        null=True,
        help_text="Optional expiry for IDs, certificates, or work authorization.",
    )
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_staff_documents",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def file_extension(self):
        name = (self.file.name or "").rsplit(".", 1)
        return name[-1].lower() if len(name) > 1 else ""


class EmailMarketingList(models.Model):
    """Named marketing workspace card (list + campaigns)."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="email_marketing_lists",
    )
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    accent_color = models.CharField(max_length=7, default="#2563eb")
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_marketing_lists_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return f"{self.name} ({self.organization.name})"

    @property
    def contact_count(self):
        return self.contacts.count()


class EmailMarketingContact(models.Model):
    marketing_list = models.ForeignKey(
        EmailMarketingList,
        on_delete=models.CASCADE,
        related_name="contacts",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="email_marketing_contacts",
    )
    name = models.CharField(max_length=200)
    address_line1 = models.CharField(max_length=200, blank=True, default="")
    address_line2 = models.CharField(max_length=200, blank=True, default="")
    address_line3 = models.CharField(max_length=200, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    state = models.CharField(max_length=50, blank=True, default="")
    zip_code = models.CharField(max_length=10, blank=True, default="")
    phone = models.CharField(max_length=50, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    website = models.URLField(max_length=500, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    notes_updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_marketing_notes_edited",
    )
    notes_updated_at = models.DateTimeField(null=True, blank=True)
    assigned_agent = models.ForeignKey(
        "OrganizationMembership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_email_leads",
        help_text="Insurance agent this CRM lead was assigned to.",
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    assigned_task = models.ForeignKey(
        "AgentTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_marketing_contacts",
        help_text="Latest portal task created from this CRM lead.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name

    @property
    def is_assigned(self):
        return self.assigned_agent_id is not None

    @property
    def assigned_agent_name(self):
        if not self.assigned_agent_id or not self.assigned_agent:
            return ""
        user = self.assigned_agent.user
        return user.get_full_name().strip() or user.username

    @property
    def notes_editor_name(self):
        user = self.notes_updated_by
        if not user:
            return ""
        return user.get_full_name().strip() or user.username

    @property
    def full_address(self):
        parts = [
            self.address_line1,
            self.address_line2,
            self.address_line3,
            self.city,
            self.state,
            self.zip_code,
        ]
        return ", ".join(part for part in parts if part)

    @property
    def record_fields(self):
        """Labeled CRM fields for agent task breakdowns."""
        pairs = [
            ("Name", self.name),
            ("Phone", self.phone),
            ("Email", self.email),
            ("Address", self.full_address),
            ("Website", self.website),
            ("Notes", self.notes),
        ]
        return [(label, value.strip()) for label, value in pairs if (value or "").strip()]


class EmailMarketingAsset(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="email_marketing_assets",
    )
    marketing_list = models.ForeignKey(
        EmailMarketingList,
        on_delete=models.CASCADE,
        related_name="assets",
        null=True,
        blank=True,
    )
    image = models.ImageField(upload_to="email_marketing/%Y/%m/")
    label = models.CharField(max_length=120, blank=True, default="")
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class EmailCampaign(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"

    marketing_list = models.ForeignKey(
        EmailMarketingList,
        on_delete=models.CASCADE,
        related_name="campaigns",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="email_campaigns",
    )
    name = models.CharField(max_length=160)
    subject = models.CharField(max_length=255, blank=True, default="")
    html_content = models.TextField(blank=True, default="")
    css_content = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_campaigns_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return self.name


class EmailCampaignBatch(models.Model):
    campaign = models.ForeignKey(
        EmailCampaign,
        on_delete=models.CASCADE,
        related_name="batches",
    )
    sent_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    filter_snapshot = models.JSONField(default=dict, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)
    sent_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def pending_count(self) -> int:
        return max(0, self.recipient_count - self.sent_count - self.failed_count)

    @property
    def delivery_status(self) -> str:
        if self.pending_count > 0 and self.sent_count == 0 and self.failed_count == 0:
            return "pending"
        if self.pending_count > 0:
            return "partial"
        if self.failed_count and not self.sent_count:
            return "failed"
        if self.failed_count:
            return "completed_with_errors"
        return "completed"


class EmailCampaignRecipient(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    batch = models.ForeignKey(
        EmailCampaignBatch,
        on_delete=models.CASCADE,
        related_name="recipient_logs",
    )
    campaign = models.ForeignKey(
        EmailCampaign,
        on_delete=models.CASCADE,
        related_name="recipient_logs",
    )
    contact = models.ForeignKey(
        EmailMarketingContact,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    email = models.EmailField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    error_message = models.TextField(blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-sent_at", "-id"]


class MobilePushDevice(models.Model):
    """FCM/APNs device token for Pulse background work alerts."""

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="mobile_push_devices",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="mobile_push_devices",
    )
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(
        max_length=16,
        choices=Platform.choices,
        default=Platform.ANDROID,
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.platform}:{self.user_id}"


# TLC Policy Profitability Engine (imported so migrations discover models)
from .tlc_models import (  # noqa: E402,F401
    TLCPolicyCancellation,
    TLCCarrierRemittance,
    TLCDMVService,
    TLCEndorsement,
    TLCInstallment,
    TLCPolicy,
    TLCPolicyDocument,
    TLCPolicyTimelineEvent,
    TLCPremiumBreakdown,
    TLCReinstatement,
    TLCCarrierCommissionRule,
    TLCCarrier,
    TLCFinanceCompany,
    TLCPolicyFinance,
    TLCInstallmentReminder,
    TLCCarrierStatement,
    TLCCarrierStatementLine,
)

# Agent portal (attendance, tasks, activity timeline)
from .agent_portal_models import (  # noqa: E402,F401
    AgentActivityEvent,
    AgentAttendanceSession,
    AgentTask,
)
from .voice_models import PhoneCall  # noqa: E402,F401

def agency_license_upload_path(instance, filename):
    from django.utils import timezone

    stamp = timezone.now().strftime("%Y/%m")
    return (
        f"agency_licenses/{instance.organization_id}/"
        f"{instance.license_id}/{stamp}/{filename}"
    )


class AgencyLicenseFolder(models.Model):
    """US-state bucket inside the Licenses space."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="agency_license_folders",
    )
    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="agency_license_folders",
    )
    state_code = models.CharField(max_length=2)
    state_name = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["state_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "state_code"],
                name="uniq_agency_license_folder_state",
            )
        ]

    def __str__(self):
        return f"{self.state_name} ({self.state_code})"


class AgencyLicense(models.Model):
    """A bureau / agency license with custom renewal reminder offsets."""

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="agency_licenses",
    )
    space = models.ForeignKey(
        Space,
        on_delete=models.CASCADE,
        related_name="agency_licenses",
    )
    folder = models.ForeignKey(
        AgencyLicenseFolder,
        on_delete=models.CASCADE,
        related_name="licenses",
    )
    title = models.CharField(max_length=180)
    license_number = models.CharField(max_length=80, blank=True, default="")
    holder_name = models.CharField(max_length=180, blank=True, default="")
    expiration_date = models.DateField(blank=True, null=True)
    reminder_days = models.CharField(
        max_length=80,
        default="45,30,5",
        help_text="Comma-separated days before expiration, e.g. 45,30,5",
    )
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_agency_licenses",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["expiration_date", "title"]

    def __str__(self):
        return self.title


class AgencyLicenseDocument(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="agency_license_documents",
    )
    license = models.ForeignKey(
        AgencyLicense,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    title = models.CharField(max_length=180, blank=True, default="")
    file = models.FileField(upload_to=agency_license_upload_path)
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_agency_license_documents",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.title or self.file.name


# Insurance Targets & Forecast planner
from .insurance_targets_models import (  # noqa: E402,F401
    InsuranceLineTarget,
    InsuranceMarketPremiumAssumption,
    InsuranceMonthlyTarget,
)

# Fundamental Quote Pipeline + smart distribution
from .insurance_quote_pipeline_models import (  # noqa: E402,F401
    InsuranceAgentOffDay,
    InsuranceQuoteDistributionConfig,
    InsuranceQuoteLead,
)

# Quote follow-up steps
from .quote_followup_models import QuoteFollowUpStep  # noqa: E402,F401

# Quote engine run history
from .quote_engine_models import QuoteEngineJob, QuoteEngineRun, QuoteRunNote, RunnerDevice  # noqa: E402,F401
from .quote_automation_models import (  # noqa: E402,F401
    AutomationIdempotencyKey,
    AutomationService,
    QuoteAutomationAudit,
    QuoteAutomationCarrier,
    QuoteAutomationOutbox,
    QuoteAutomationPolicy,
)

# Quote engine carrier logins (encrypted)
from .carrier_credentials_models import (  # noqa: E402,F401
    CarrierCredential,
    CarrierCredentialLog,
)

# Insurance Space e-signature
from .insurance_esign_models import (  # noqa: E402,F401
    InsuranceESignEnvelope,
    InsuranceSavedSignature,
)

from .directory_models import (  # noqa: E402,F401
    DirectoryCredential,
    DirectoryEntry,
    DirectoryNote,
    DirectoryPhone,
)

from .insurance_producer_models import (  # noqa: E402,F401
    InsurancePolicyPremiumChange,
    InsuranceProducer,
    InsuranceProducerPayout,
)

from .insurance_renewal_models import (  # noqa: E402,F401
    InsuranceRenewal,
    InsuranceRenewalEvent,
    InsuranceRenewalSettings,
)

from .insurance_household_models import (  # noqa: E402,F401
    InsuranceCoverageGapStatus,
    InsuranceHousehold,
    InsuranceHouseholdDismissal,
    InsuranceHouseholdMember,
)

from .insurance_radar_models import InsuranceRadarItem  # noqa: E402,F401

from .insurance_desk_models import (  # noqa: E402,F401
    InsuranceCertificate,
    InsuranceCertificateHolder,
    InsuranceClaim,
    InsuranceClaimPhoto,
    InsuranceCommissionStatement,
    InsuranceCommissionStatementLine,
    InsuranceCoverage,
    InsuranceDriverIncident,
    InsuranceIssuedForm,
    InsurancePolicyTransaction,
    InsuranceQuoteOption,
)


class ContactMessage(models.Model):
    """Message from the public Contact page; saved before any email is attempted."""

    name = models.CharField(max_length=120)
    email = models.EmailField(max_length=254)
    subject = models.CharField(max_length=80)
    message = models.TextField(max_length=5000)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    email_sent = models.BooleanField(default=False)
    email_error = models.CharField(max_length=255, blank=True, default="")
    is_handled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} <{self.email}> · {self.subject}"



from .expense_models import Expense, ExpenseLabel, ExpenseWatchSettings  # noqa: E402,F401
from .organization_backup_models import OrganizationBackupSettings  # noqa: E402,F401

from .hq_models import (  # noqa: E402,F401
    HqAgentTurn,
    HqDepartment,
    HqDepartmentMembership,
    HqFoundationEvent,
    HqOfficeSettings,
    HqWorkforceMember,
    HqWorkforceRole,
)
