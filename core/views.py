from decimal import Decimal, InvalidOperation
import csv
import io
import json
import logging
import os
import re
import requests
from io import BytesIO

from django.core.cache import cache
from django.db.models import Count, Sum, Q
from django.db.models.functions import TruncMonth, TruncDate, ExtractHour
import calendar
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_protect
from django.utils.crypto import get_random_string
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from .access import (
    has_active_org_access as _has_active_org_access,
    has_active_owner_access as _has_active_owner_access,
    organizations_for_user as _get_user_organizations,
    user_can_delete_receipt,
    user_can_delete_vehicle,
    user_can_issue_refund,
)
from .constants import (
    ALL_REFERRALS_PAGE_SIZE,
    MAX_SERVICE_EXPORT_ROWS,
    REFERRAL_PROFILE_PAGE_SIZE,
)
from .ocr_service import check_ocr_auth as _check_ocr_auth, perform_ocr as _perform_ocr
from .policies import safe_redirect_target, redirect_back
from .ratelimit import rate_limit
from .referral_metrics import attach_referral_list_metrics
from .upload_validation import validate_ocr_upload
from django.core.exceptions import ValidationError
from .forms import (
    DMVAuthenticationForm,
    AgentSignupForm,
    ServiceRecordForm,
    ClientForm,
    VehicleForm,
    VehicleServiceForm,
    ClientIntakeForm,
)
from .models import (
    Organization, OrganizationMembership, ServiceAuditLog, ServiceRecord, 
    ServiceDocument, CustomServiceType, Referral, ReferralPayment, Client, Vehicle, ClientIntake
)
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.db.utils import OperationalError, ProgrammingError
from datetime import timedelta
from .client_search import build_full_client_search_q
from .text_search import apply_text_search
from .tasks import send_automation_email
from .models import AutomationLog, FinanceStrategyNote, ClientNote, Notification, Expense, ExpenseLabel
from .expense_models import ensure_default_expense_labels
from .source_choices import (
    INSURANCE_SOURCE_CHOICES,
    build_source_choices,
    source_filter_q,
)
from .insurance_commissions import (
    build_adjusted_unearned_map,
    company_commission_summary,
    policy_commission_split,
    refund_total,
)
from .finance_hub_metrics import build_daily_payment_cards, build_month_goal_forecast
from .dashboard_metrics import build_service_cards, daily_record_q, monthly_record_q, yearly_record_q
from .insurance_space_metrics import (
    bank_cashflow_metrics,
    build_adjusted_unearned_for_org,
    build_agent_stats,
    build_company_summaries,
    filter_policies_by_search,
    decorate_policies,
    filter_policies_by_quote_dates,
    filter_policies_by_quote_period,
    filter_policies_by_stage,
    period_stats,
    prefetch_insurance_companies,
    previous_insurance_period_bounds,
    quote_period_ordering,
    resolve_bank_period_bounds,
    resolve_insurance_period_bounds,
)
from .dmv_documents import (
    build_vehicle_document_hub,
    get_document_by_slug,
    get_prefill_slugs_for_state,
    get_prefill_template_path,
    get_state_label,
    normalize_state_code,
)
from .http import deny_access
from .insurance_permissions import (
    can_edit_insurance_policy,
    can_manage_insurance_finance,
    is_org_owner,
    membership_for_org,
)
from .role_permissions import is_owner_or_manager_role
import io
from django.utils.text import slugify

logger = logging.getLogger(__name__)


def _require_insurance_finance(request, organization, *, membership=None, is_owner=None):
    if not can_manage_insurance_finance(
        request.user, organization, membership=membership, is_owner=is_owner
    ):
        deny_access("You do not have permission to manage insurance finance data.")


def _query_string_without_page(request, extra=None):
    query = request.GET.copy()
    query.pop("page", None)
    if extra:
        for key, value in extra.items():
            if value not in (None, "") and key not in query:
                query[key] = value
    return query.urlencode()


def _referral_category_options_for_org(org):
    from .models import ReferralCategoryOption

    built_in = [
        {"key": key, "label": label}
        for key, label in Referral.CATEGORY_CHOICES
        if key != "custom"
    ]
    extra = list(
        ReferralCategoryOption.objects.filter(organization=org)
        .order_by("label")
        .values("key", "label")
    )
    seen = {item["key"] for item in built_in}
    for item in extra:
        if item["key"] not in seen:
            built_in.append(item)
            seen.add(item["key"])
    return built_in


def _referral_category_label(org, key):
    for item in _referral_category_options_for_org(org):
        if item["key"] == key:
            return item["label"]
    return dict(Referral.CATEGORY_CHOICES).get(key, key.replace("_", " ").title())


def _insurance_type_options_for_org(org):
    from .models import InsurancePolicy, InsuranceTypeOption

    built_in = [
        {"key": key, "label": label}
        for key, label in InsurancePolicy.INSURANCE_TYPE_CHOICES
    ]
    extra = list(
        InsuranceTypeOption.objects.filter(organization=org)
        .order_by("label")
        .values("key", "label")
    )
    seen = {item["key"] for item in built_in}
    for item in extra:
        if item["key"] not in seen:
            built_in.append(item)
            seen.add(item["key"])
    return built_in


def _insurance_type_label(org, key):
    if not key:
        return "—"
    for item in _insurance_type_options_for_org(org):
        if item["key"] == key:
            return item["label"]
    from .models import InsurancePolicy

    return dict(InsurancePolicy.INSURANCE_TYPE_CHOICES).get(
        key, key.replace("_", " ").upper()
    )


def _build_source_choices_for_service_records(organizations):
    db_sources = (
        ServiceRecord.objects.filter(organization__in=organizations)
        .exclude(source__isnull=True)
        .exclude(source__exact="")
        .values_list("source", flat=True)
        .distinct()
    )
    return build_source_choices(db_sources, organizations=organizations)


def send_email_robustly(task_func, *args, **kwargs):
    """
    Dispatches an email task. Tries Celery first if a worker is active,
    otherwise falls back to running synchronously in a background thread
    to guarantee delivery.
    """
    from django.conf import settings
    import threading
    
    # 1. If Celery is eager, just call it synchronously
    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        try:
            task_func(*args, **kwargs)
            return "sent"
        except Exception as e:
            print(f"Eager send failed: {e}")
            return "failed"
            
    # 2. Check if Celery worker is active
    celery_running = False
    try:
        from celery import current_app
        # Short timeout to prevent blocking HTTP request
        inspect = current_app.control.inspect(timeout=0.3)
        stats = inspect.stats()
        if stats:
            celery_running = True
    except Exception:
        pass
        
    if celery_running:
        try:
            task_func.delay(*args, **kwargs)
            return "queued"
        except Exception as e:
            print(f"Celery queueing failed: {e}. Falling back to background thread.")
            
    # 3. Fallback to background thread
    def run_in_thread():
        try:
            task_func(*args, **kwargs)
        except Exception as err:
            print(f"Background thread email send failed: {err}")
            
    thread = threading.Thread(target=run_in_thread)
    thread.daemon = True
    thread.start()
    return "sent_background"


def _currency(value):
    amount = value or Decimal("0")
    return f"${amount:.2f}"


def _draw_org_logo(pdf, organization, x, y, size=24):
    logo_path = None
    if organization and getattr(organization, "logo", None):
        try:
            logo_path = organization.logo.path
        except Exception:
            logo_path = None
    if logo_path:
        try:
            pdf.drawImage(ImageReader(logo_path), x, y - size, width=size, height=size, mask="auto")
            return
        except Exception:
            pass
    pdf.setFillColorRGB(0.09, 0.38, 0.78)
    pdf.roundRect(x, y - size, size, size, 3, fill=1, stroke=0)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawString(x + 4, y - (size / 2), "DMV")
    pdf.setFillColorRGB(0, 0, 0)


def _fit_text(text, max_width, font_name="Helvetica", font_size=7):
    value = str(text or "")
    if stringWidth(value, font_name, font_size) <= max_width:
        return value
    suffix = "..."
    allowed = value
    while allowed and stringWidth(allowed + suffix, font_name, font_size) > max_width:
        allowed = allowed[:-1]
    return (allowed + suffix) if allowed else suffix


def _map_nhtsa_body_class(raw_value):
    """Map NHTSA BodyClass text to internal body_type keys when possible."""
    if not raw_value:
        return ""
    val = str(raw_value).lower()
    if "suburban" in val:
        return "suburban"
    if "pickup" in val or "pick-up" in val or "pick up" in val:
        return "pickup_truck"
    return str(raw_value).strip()


def _normalize_weight_from_gvwr(raw_value):
    """
    Normalize noisy decoder GVWR strings into a clean numeric weight hint.
    Returns empty string when uncertain to avoid writing incorrect defaults.
    """
    if not raw_value:
        return ""
    raw = str(raw_value).upper()
    import re

    # Prefer explicit numeric ranges like 0-6000, 6001 TO 10000, etc.
    range_match = re.search(r"(\d{3,6})\s*(?:-|TO)\s*(\d{3,6})", raw)
    if range_match:
        low = int(range_match.group(1))
        high = int(range_match.group(2))
        # Use midpoint as practical hint for paperwork fields.
        return str((low + high) // 2)

    # Fallback: take the largest standalone number, but ignore tiny values.
    nums = [int(x) for x in re.findall(r"\d{3,6}", raw)]
    if nums:
        return str(max(nums))
    return ""


def _draw_cell_text(can, value, start_x, y, step_x, max_len):
    text = (value or "").strip().upper()
    for i, ch in enumerate(text[:max_len]):
        can.drawString(start_x + (i * step_x), y, ch)


def _build_form_prefill_payload(service, client, vehicle):
    dob_m, dob_d, dob_y = ("", "", "")
    if client and client.dob:
        dob_m, dob_d, dob_y = client.dob.strftime("%m"), client.dob.strftime("%d"), client.dob.strftime("%Y")
    return {
        "dob_m": dob_m,
        "dob_d": dob_d,
        "dob_y": dob_y,
        "driver_license": (client.driver_license if client else "") or "",
        "street_address": (f"{client.building_no} {client.street_address}".strip().upper() if client else "") or "",
        "city": ((client.city or "").upper() if client else "") or "",
        "state": (client.state.upper() if client else "NY") or "NY",
        "zip_code": (client.zip_code if client else "") or "",
        "name_full": (client.business_name or client.last_name).upper() if client and client.is_commercial else f"{client.last_name}, {client.first_name} {client.middle_name or ''}".upper() if client else "",
        "year": str(vehicle.year) if vehicle and vehicle.year else "",
        "make": (vehicle.make or "").upper() if vehicle else "",
        "model": (vehicle.model or "").upper() if vehicle else "",
        "color": (vehicle.color or "").upper() if vehicle else "",
        "vin": (vehicle.vin if vehicle else "").upper(),
        "plate_number": (vehicle.plate_number if vehicle else "") or "",
        "county": (client.county.upper() if client and client.county else "") or "",
        "phone_digits": "".join(ch for ch in ((client.phone_number if client else "") or "") if ch.isdigit()),
        "email": (client.email if client and client.email else "") or "",
        "service_type": (service.service_type_label if service else "") or "",
        # New MV-82 fields
        "odometer": vehicle.odometer_reading if vehicle else "",
        "odometer_status": vehicle.odometer_status if vehicle else "",
        "mgw": vehicle.max_gross_weight if vehicle else "",
        "axles": vehicle.num_axles if vehicle else "",
        "owner_name": vehicle.owner_name if vehicle else "",
        "owner_nys_id": vehicle.owner_nys_id if vehicle else "",
        "co_registrant_name": vehicle.co_registrant_name if vehicle else "",
        "co_registrant_nys_id": vehicle.co_registrant_nys_id if vehicle else "",
        "lienholder_name": vehicle.lienholder_name if vehicle else "",
        "lienholder_address": vehicle.lienholder_address if vehicle else "",
        "lien_filing_code": vehicle.lien_filing_code if vehicle else "",
        "lessor_name": vehicle.lessor_name if vehicle else "",
        "lessor_address": vehicle.lessor_address if vehicle else "",
    }


def _build_acroform_prefill_fields(form_type, prefill):
    """
    Strict per-form mapping only.
    Avoid broad aliases that can write into unrelated fields.
    """
    if form_type == "mv82":
        phone_digits = prefill.get("phone_digits", "")
        return {
            "NYS driver license ID number of PRIMARY REGISTRANT": prefill["driver_license"],
            "PRIMARY REGISTRANT Date of Birth Month": prefill["dob_m"],
            "PRIMARY REGISTRANT Date of Birth Day": prefill["dob_d"],
            "PRIMARY REGISTRANT DATE OF BIRTH Year": prefill["dob_y"],
            "THE ADDRESS WHERE PRIMARY REGISTRANT GETS MAIL": prefill["street_address"],
            "THE ADDRESS WHERE PRIMARY REGISTRANT GETS MAIL City or Town": prefill["city"],
            "THE ADDRESS WHERE PRIMARY REGISTRANT GETS MAIL State": prefill["state"],
            "THE ADDRESS WHERE PRIMARY REGISTRANT GETS MAIL Zip Code": prefill["zip_code"],
            "PRIMARY REGISTRANT Area Code": phone_digits[:3],
            "PRIMARY REGISTRANT TELEPHONE or MOBILE PHONE NUMBER": phone_digits[3:10],
            "COREGISTRANT EMAIL": prefill.get("email", ""),

            "NAME OF PRIMARY REGISTRANT Last First Middle or Business Name": prefill["name_full"],
            "VEHICLE IDENTIFICATION NUMBER": prefill["vin"],
            "VEHICLE DESCRIPTION Year": prefill["year"],
            "VEHICLE DESCRIPTION Make": prefill["make"],
            "Color": prefill.get("color", ""),
            "Current Plate Number": prefill["plate_number"],
            "County of Residence": prefill.get("county", ""),
            # Technical fields added/renamed in MV-82 (2/26).
            "Odometer Reading in Miles": prefill["odometer"],
            "Maximum Gross Weight": prefill["mgw"],
            "Axles": prefill["axles"],

            "NAME OF COREGISTRANT Last First Middle": prefill["co_registrant_name"],
            "NYS driver license ID number of COREGISTRANT": prefill["co_registrant_nys_id"],
        }

    if form_type == "mv82b":
        return {
            "NAME OF PRIMARY REGISTRANT Last First Middle": prefill["name_full"],
            "NYS driver license number of PRIMARY": prefill["driver_license"],
            "STREET ADDRESS": prefill["street_address"],
            "CITY OR TOWN": prefill["city"],
            "STATE": prefill["state"],
            "ZIP CODE": prefill["zip_code"],
            "YEAR": prefill["year"],
            "MAKE": prefill["make"],
            "MODEL": prefill["model"],
            "HIN": prefill["vin"],
        }

    # DTF forms currently use overlay/manual paths only.
    return {}


def _extract_pdf_field_names(pdf_reader):
    names = []
    for page in pdf_reader.pages:
        annots = page.get("/Annots") or []
        for annot in annots:
            obj = annot.get_object()
            field_name = obj.get("/T")
            if field_name:
                names.append(str(field_name))
    # Preserve order, drop duplicates
    seen = set()
    out = []
    for n in names:
        if n not in seen:
            out.append(n)
            seen.add(n)
    return out


def _token_match_score(field_name, required_tokens):
    text = (field_name or "").lower().replace("_", " ")
    score = 0
    for t in required_tokens:
        if t in text:
            score += 1
        else:
            return 0
    return score


def _build_dtf_token_prefill_fields(pdf_reader, prefill):
    """
    Conservative token-based matching for DTF templates:
    - only map when all required tokens are present
    - avoids broad aliases that caused overlap/misplacement
    """
    field_names = _extract_pdf_field_names(pdf_reader)
    if not field_names:
        return {}

    candidates = [
        (["name", "purchaser"], prefill["name_full"]),
        (["name", "buyer"], prefill["name_full"]),
        (["address"], prefill["street_address"]),
        (["city"], prefill["city"]),
        (["state"], prefill["state"]),
        (["zip"], prefill["zip_code"]),
        (["vin"], prefill["vin"]),
        (["vehicle", "identification"], prefill["vin"]),
        (["year"], prefill["year"]),
        (["make"], prefill["make"]),
        (["model"], prefill["model"]),
        (["driver", "license"], prefill["driver_license"]),
        (["dl"], prefill["driver_license"]),
        (["plate"], prefill["plate_number"]),
    ]

    mapped = {}
    used_fields = set()
    for tokens, value in candidates:
        if not value:
            continue
        best = None
        best_score = 0
        for fname in field_names:
            if fname in used_fields:
                continue
            score = _token_match_score(fname, tokens)
            if score > best_score:
                best_score = score
                best = fname
        if best and best_score > 0:
            mapped[best] = value
            used_fields.add(best)
    return mapped


def _render_prefilled_dmv_pdf(form_type, org_state, *, service=None, vehicle=None):
    """Build a prefilled DMV PDF for the requested form slug (never falls back to another form)."""
    from pypdf import PdfReader, PdfWriter

    template_path = get_prefill_template_path(form_type, org_state)
    if not template_path:
        doc = get_document_by_slug(org_state, form_type)
        if doc and doc.dmv_url:
            return redirect(doc.dmv_url)
        from django.http import Http404
        raise Http404("Prefill template not available for this form.")

    if service:
        vehicle = vehicle or service.vehicle
        if not vehicle and service.vin:
            vehicle = Vehicle.objects.filter(
                vin=service.vin, client__organization_id=service.organization_id
            ).first()
        client = vehicle.client if vehicle else None
        prefill = _build_form_prefill_payload(service, client, vehicle)
        vin_or_id = service.vin or service.id
    else:
        client = vehicle.client
        prefill = _build_form_prefill_payload(None, client, vehicle)
        vin_or_id = vehicle.vin or vehicle.id

    template_pdf = PdfReader(template_path)
    output = PdfWriter()
    # append() preserves the parent/child hierarchy used by MV-82's name and
    # year fields; add_page() detaches those widgets from their form fields.
    output.append(template_pdf)

    # MV-82's official 2/26 PDF has AcroForm fields. Use those fields once;
    # drawing a second ReportLab overlay duplicates values and can fill Section 3.
    if form_type != "mv82":
        packet = io.BytesIO()
        can = canvas.Canvas(packet, pagesize=letter)
        can.setFont("Helvetica-Bold", 10)
        if form_type == "dtf802":
            _fill_dtf802_overlay(can, service, client, vehicle)
        elif form_type == "dtf803":
            _fill_dtf803_overlay(can, service, client, vehicle)
        elif form_type == "mv82b":
            _fill_mv82b_overlay(can, service, client, vehicle)
        can.save()
        packet.seek(0)
        output.pages[0].merge_page(PdfReader(packet).pages[0])

    fields = _build_acroform_prefill_fields(form_type, prefill)
    if not fields and form_type in ("dtf802", "dtf803"):
        fields = _build_dtf_token_prefill_fields(template_pdf, prefill)
    if fields:
        for page in output.pages:
            output.update_page_form_field_values(page, fields, auto_regenerate=True)

    final_output = io.BytesIO()
    output.write(final_output)
    final_output.seek(0)

    doc = get_document_by_slug(org_state, form_type)
    form_label = (doc.code if doc else form_type).upper().replace(" ", "")
    response = HttpResponse(final_output.read(), content_type="application/pdf")
    filename = f"PREFILLED-{form_label}-{vin_or_id}.pdf"
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    return response


@login_required
def switch_organization(request, org_id):
    """
    Switch the active organization for the current session.
    If org_id is 0, it clears the filter (shows all accessible orgs).
    """
    if org_id == 0:
        if 'active_org_id' in request.session:
            del request.session['active_org_id']
        messages.success(request, "Switched to 'All Locations' view.")
    else:
        # Security check: does user belong to this org?
        exists = OrganizationMembership.objects.filter(
            user=request.user,
            organization_id=org_id,
            is_active=True
        ).exists()

        if exists:
            org = Organization.objects.get(id=org_id)
            request.session['active_org_id'] = org_id
            messages.success(request, f"Switched to {org.name}")
        else:
            messages.error(request, "You do not have access to that location.")

    return redirect(safe_redirect_target(request, fallback="dashboard"))


def _can_access_finance_hub(user):
    if not getattr(user, "is_authenticated", False):
        return False
    return OrganizationMembership.objects.filter(
        user=user,
        is_active=True,
        organization__is_active=True,
    ).filter(
        Q(role=OrganizationMembership.Role.OWNER) | Q(can_view_reports=True)
    ).exists()


def home(request):
    from .seo import SOLUTION_PAGES

    return render(
        request,
        "core/home.html",
        {
            "seo_title": "RegiManager | DMV Registration Software, Insurance CRM & ERP",
            "seo_description": (
                "DMV registration software for PSBs and tag offices, plus insurance agency management, "
                "policy CRM and ERP in one platform. VIN decoding, MV-82 forms, policies and commissions."
            ),
            "solution_pages": SOLUTION_PAGES,
        },
    )


@rate_limit(key_prefix="contact", limit=5, window_seconds=600, methods={"POST"})
def contact(request):
    if request.method == "POST":
        from django.core.exceptions import ValidationError
        from django.core.validators import validate_email

        from .contact_inbox import CONTACT_SUBJECTS, queue_contact_email
        from .models import ContactMessage
        from .ratelimit import client_ip

        if (request.POST.get("company_website") or "").strip():
            return redirect("contact")
        name = " ".join((request.POST.get("name") or "").split())[:120]
        email = (request.POST.get("email") or "").strip()[:254]
        subject = (request.POST.get("subject") or "").strip()
        if subject not in CONTACT_SUBJECTS:
            subject = CONTACT_SUBJECTS[0]
        message = (request.POST.get("message") or "").strip()[:5000]
        form_state = {"contact_name": name, "contact_email": email, "contact_subject": subject, "contact_message": message}
        try:
            validate_email(email)
            email_ok = True
        except ValidationError:
            email_ok = False
        if not name or not message or not email_ok:
            messages.error(request, "Add your name, a real email, and a message.")
            return render(request, "core/contact.html", form_state)
        ip = client_ip(request)
        try:
            import ipaddress

            ipaddress.ip_address(ip)
        except ValueError:
            ip = None
        with transaction.atomic():
            record = ContactMessage.objects.create(
                name=name, email=email, subject=subject, message=message, ip_address=ip
            )
            queue_contact_email(record.id)
        messages.success(request, "Message received. We will reply within one business day.")
        return redirect("contact")
    return render(request, "core/contact.html")


@login_required
def contact_messages_inbox(request):
    """Superuser-only list of Contact page messages, including ones email could not deliver."""
    from .contact_inbox import contact_recipients
    from .models import ContactMessage

    if not request.user.is_superuser:
        raise Http404
    if request.method == "POST":
        from .contact_inbox import deliver_contact_message

        action = request.POST.get("action")
        if action == "retry_all":
            pending = list(ContactMessage.objects.filter(email_sent=False).values_list("id", flat=True)[:50])
            sent = sum(1 for message_id in pending if deliver_contact_message(message_id))
            if sent == len(pending):
                messages.success(request, f"Emailed {sent} message{'s' if sent != 1 else ''} to {', '.join(contact_recipients())}.")
            else:
                messages.error(request, f"Emailed {sent} of {len(pending)}. The rest show the email error below.")
            return redirect(safe_redirect_target(request, fallback="contact-messages"))
        raw_id = (request.POST.get("message_id") or "").strip()
        record = get_object_or_404(ContactMessage, id=int(raw_id) if raw_id.isdigit() else 0)
        if action == "retry":
            if deliver_contact_message(record.id):
                messages.success(request, f"Emailed to {', '.join(contact_recipients())}.")
            else:
                messages.error(request, "Still could not email it. See the error on the message.")
        else:
            record.is_handled = action != "reopen"
            record.save(update_fields=["is_handled"])
        return redirect(safe_redirect_target(request, fallback="contact-messages"))
    show = request.GET.get("show") or "open"
    records = ContactMessage.objects.all()
    if show == "open":
        records = records.filter(is_handled=False)
    page_obj = Paginator(records, 20).get_page(request.GET.get("page"))
    return render(
        request,
        "core/contact_messages.html",
        {
            "page_obj": page_obj,
            "show": show,
            "open_count": ContactMessage.objects.filter(is_handled=False).count(),
            "undelivered_count": ContactMessage.objects.filter(email_sent=False).count(),
            "contact_recipients": ", ".join(contact_recipients()),
        },
    )


def privacy(request):
    return render(request, "core/privacy.html")



from django.views.decorators.csrf import ensure_csrf_cookie

@ensure_csrf_cookie
def member_signup(request):
    if request.method == "POST":
        form = AgentSignupForm(request.POST)
        if form.is_valid():
            organization = form.cleaned_data["invite_code"]
            
            current_agents = OrganizationMembership.objects.filter(
                organization=organization
            ).exclude(role=OrganizationMembership.Role.OWNER).count()
            
            if current_agents >= organization.max_agents:
                messages.error(request, f"Cannot register: PSB '{organization.name}' has reached its maximum limit of {organization.max_agents} agents.")
                return render(
                    request,
                    "core/auth_form.html",
                    {
                        "title": "Create Agent Account",
                        "subtitle": "Create a separate agent account inside an existing PSB.",
                        "form": form,
                        "submit_text": "Create Agent Account",
                        "loading_text": "Creating account…",
                        "switch_label": "Already have an account?",
                        "switch_url": "login",
                        "switch_text": "Sign in",
                    },
                )
                
            user = form.save()
            OrganizationMembership.objects.create(
                organization=organization,
                user=user,
                role=OrganizationMembership.Role.AGENT,
            )
            login(request, user)
            from .agent_portal_services import start_attendance_on_login

            start_attendance_on_login(user)
            messages.success(request, "Your agent account was created successfully.")
            return redirect("dashboard")
    else:
        form = AgentSignupForm()
    filtered_query = request.GET.copy()
    filtered_query.pop("page", None)
    filtered_query.pop("export", None)

    return render(
        request,
        "core/auth_form.html",
        {
            "title": "Create Agent Account",
            "subtitle": "Create a separate agent account inside an existing PSB.",
            "form": form,
            "submit_text": "Create Agent Account",
            "loading_text": "Creating account…",
            "switch_label": "Already have an account?",
            "switch_url": "login",
            "switch_text": "Sign in",
        },
    )


def login_view(request):
    if request.user.is_authenticated:
        if request.user.is_superuser:
            return redirect("/admin/")
        from .agent_portal_views import agent_portal_login_redirect

        return redirect(agent_portal_login_redirect(request))

    if request.method == "POST":
        from .ratelimit import (
            LOCKOUT_MESSAGE,
            clear_login_failures,
            login_locked,
            record_login_failure,
        )

        attempted = (request.POST.get("username") or "").strip()
        form = DMVAuthenticationForm(request, data=request.POST)
        if login_locked("web", attempted, request):
            form = DMVAuthenticationForm(request, initial={"username": attempted})
            messages.error(request, LOCKOUT_MESSAGE)
        elif form.is_valid():
            clear_login_failures("web", attempted, request)
            user = form.get_user()
            login(request, user)
            from .agent_portal_services import start_attendance_on_login

            start_attendance_on_login(user)
            if user.is_superuser:
                return redirect("/admin/")
            from .agent_portal_views import agent_portal_login_redirect

            return redirect(agent_portal_login_redirect(request))
        else:
            record_login_failure("web", attempted, request)
    else:
        form = DMVAuthenticationForm(request)

    return render(
        request,
        "core/auth_form.html",
        {
            "title": "Sign In to PSB Portal",
            "subtitle": "Access vehicle registrations, renewals, plate transfers, and insurance lapse payments.",
            "form": form,
            "submit_text": "Sign In",
            "loading_text": "Signing in…",
            "forgot_link": True,
            "switch_label": "Need an agent account?",
            "switch_url": "member-signup",
            "switch_text": "Create agent account",
        },
    )

from django.db import transaction

@login_required
def add_client(request):
    organizations = _get_user_organizations(request)
    if request.method == "POST":
        form = ClientForm(request.POST, request.FILES, organizations=organizations)
        if form.is_valid():
            try:
                with transaction.atomic():
                    client = form.save(commit=False)
                    
                    # If organization field was disabled, it might not be in cleaned_data
                    if not client.organization_id and organizations.count() == 1:
                        client.organization = organizations.first()
                    
                    from .client_referral import apply_client_referral_from_form
                    apply_client_referral_from_form(client, form, is_edit=False)
                    client.save()
                messages.success(request, f"Client {client.name} profile created.")
                return redirect("add-vehicle", client_id=client.id)
            except Exception as e:
                messages.error(request, f"An error occurred: {e}")
    else:
        form = ClientForm(organizations=organizations)

    # Global Recognition: Search across all owner-managed branches
    is_owner = OrganizationMembership.objects.filter(
        user=request.user, role=OrganizationMembership.Role.OWNER, is_active=True
    ).exists()
    
    existing_global_clients = []
    search_q = request.GET.get('q_global', '').strip()
    if is_owner and search_q:
        all_owner_orgs = Organization.objects.filter(
            memberships__user=request.user, 
            memberships__role=OrganizationMembership.Role.OWNER,
            is_active=True
        )
        clients_qs = apply_text_search(
            Client.objects.filter(organization__in=all_owner_orgs),
            search_q,
            ["first_name", "last_name", "business_name", "driver_license", "ssn"],
        )
        
        # If a specific active org is selected, we exclude it to find matches in OTHER branches.
        # If 'All Locations' is selected (active_org_id is None), we show all matching clients system-wide.
        if request.session.get('active_org_id'):
            clients_qs = clients_qs.exclude(organization__in=organizations)
            
        existing_global_clients = clients_qs.select_related('organization').distinct()

    return render(request, "core/add_client.html", {
        "form": form, 
        "organizations": organizations,
        "existing_global_clients": existing_global_clients,
        "is_owner": is_owner,
        "search_q": search_q
    })


@login_required
def client_detail(request, client_id):
    client = get_object_or_404(
        Client.objects.select_related("referral", "organization"),
        id=client_id,
    )
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")
    
    vehicles = client.vehicles.all()
    records_qs = (
        ServiceRecord.objects.filter(vehicle__client=client)
        .select_related("handled_by", "vehicle", "vehicle__client", "organization", "referral")
        .order_by("-transaction_date", "-created_at")
    )
    try:
        notes_qs = client.notes.select_related(
            "created_by", "assigned_to", "updated_by", "completed_by"
        ).prefetch_related("history__actor")
    except (OperationalError, ProgrammingError):
        notes_qs = ClientNote.objects.none()

    assignable_agents = User.objects.filter(
        organization_memberships__organization=client.organization,
        organization_memberships__is_active=True,
    ).exclude(
        organization_memberships__role=OrganizationMembership.Role.OWNER,
    ).distinct().order_by("first_name", "last_name", "username")
    
    record_totals = records_qs.aggregate(total_spend=Sum("service_fee"), total_services=Count("id"))
    total_spend = record_totals["total_spend"] or Decimal("0")
    total_services = record_totals["total_services"] or 0
    last_service_date = records_qs.values_list("transaction_date", flat=True).first()

    notes_paginator = Paginator(notes_qs, 5)
    notes_page = request.GET.get("notes_page")
    notes = notes_paginator.get_page(notes_page)

    records_paginator = Paginator(records_qs, 6)
    tx_page = request.GET.get("tx_page")
    records = records_paginator.get_page(tx_page)
    
    from django.db.models import Q
    all_docs = ServiceDocument.objects.filter(
        Q(vehicle__client=client) | Q(service_record__vehicle__client=client)
    ).select_related("vehicle", "service_record").distinct().order_by("-uploaded_at")

    from .insurance_policy_display import enrich_policies_for_display

    insurance_policies = list(
        client.insurance_policies.select_related("insurance_company", "added_by", "producer")
        .prefetch_related("producer_payouts")
        .order_by("-created_at")
    )
    enrich_policies_for_display(insurance_policies)
    client_can_view_commission = can_manage_insurance_finance(request.user, client.organization)
    if client_can_view_commission:
        from .insurance_producers import build_policy_ledger

        for policy in insurance_policies:
            policy.producer_ledger = (
                build_policy_ledger(
                    policy,
                    [p for p in policy.producer_payouts.all() if p.producer_id == policy.producer_id],
                )
                if policy.producer_id
                else None
            )

    from .daily_payments import enrich_daily_transactions, sum_payment_grand_totals
    from .models import DailyPaymentTransaction

    insurance_payments_qs = (
        DailyPaymentTransaction.objects.filter(client=client)
        .select_related("insurance_company", "recorded_by", "insurance_policy")
        .order_by("-transaction_date", "-created_at")
    )
    insurance_payments_total = sum_payment_grand_totals(insurance_payments_qs)
    insurance_payments_paginator = Paginator(insurance_payments_qs, 8)
    insurance_payments = insurance_payments_paginator.get_page(request.GET.get("ins_pay_page"))
    enrich_daily_transactions(list(insurance_payments.object_list))

    client_has_psb = client.organization.has_psb_portal
    show_insurance_section = (
        not client_has_psb
        or bool(insurance_policies)
        or insurance_payments_paginator.count > 0
        or (client.source or "").lower() == "insurance"
    )
    show_insurance_payments = show_insurance_section

    from .motorclub_crm import (
        enrich_membership,
        get_client_motorclub_memberships,
        pick_active_motorclub,
    )

    motorclub_memberships = get_client_motorclub_memberships(client)
    for mc in motorclub_memberships:
        enrich_membership(mc)
    active_motorclub = pick_active_motorclub(motorclub_memberships)
    show_motorclub_card = bool(motorclub_memberships)

    from .defense_driving_crm import (
        enrich_enrollment,
        get_client_defense_driving_enrollments,
        pick_active_enrollment,
    )

    defense_driving_enrollments = get_client_defense_driving_enrollments(client)
    for ddc in defense_driving_enrollments:
        enrich_enrollment(ddc)
    active_defense_driving = pick_active_enrollment(defense_driving_enrollments)
    show_defense_driving_card = bool(defense_driving_enrollments)

    can_delete_receipt = user_can_delete_receipt(request.user, client.organization_id)
    can_delete_vehicle = user_can_delete_vehicle(request.user, client.organization_id)

    from .client_chat import unread_for_staff

    chat_unread = unread_for_staff(client)

    from .products import can_use_insurance

    insights = {}
    if can_use_insurance(request.user, client.organization):
        from .insurance_client_insights import (
            client_timeline,
            coverage_gaps,
            household_suggestions,
            household_summary,
            timeline_kinds,
        )
        from .insurance_household_models import InsuranceHouseholdMember
        from .insurance_radar import client_radar_items

        timeline = client_timeline(client, include_dmv=client_has_psb)
        insights = {
            "show_client_insights": True,
            "radar_items": client_radar_items(client),
            "household": household_summary(client),
            "household_suggestions": household_suggestions(client),
            "household_relationships": InsuranceHouseholdMember.Relationship.choices,
            "coverage_gaps": coverage_gaps(client),
            "timeline": timeline,
            "timeline_kinds": timeline_kinds(timeline),
        }

    return render(request, "core/client_profile.html", {
        **insights,
        "client": client,
        "client_has_psb": client_has_psb,
        "vehicles": vehicles,
        "records": records,
        "documents": all_docs,
        "insurance_policies": insurance_policies,
        "client_can_view_commission": client_can_view_commission,
        "insurance_payments": insurance_payments,
        "insurance_payments_total": insurance_payments_total,
        "show_insurance_section": show_insurance_section,
        "show_insurance_payments": show_insurance_payments,
        "motorclub_memberships": motorclub_memberships,
        "active_motorclub": active_motorclub,
        "show_motorclub_card": show_motorclub_card,
        "defense_driving_enrollments": defense_driving_enrollments,
        "active_defense_driving": active_defense_driving,
        "show_defense_driving_card": show_defense_driving_card,
        "notes": notes,
        "notes_today": timezone.localdate(),
        "assignable_agents": assignable_agents,
        "total_spend": total_spend,
        "total_services": total_services,
        "last_service_date": last_service_date,
        "can_delete_receipt": can_delete_receipt,
        "can_delete_vehicle": can_delete_vehicle,
        "chat_unread": chat_unread,
        "chat_messages_url": reverse("client-chat-messages", args=[client.id]),
        "chat_send_url": reverse("client-chat-send", args=[client.id]),
        "chat_wait_url": reverse("client-chat-wait", args=[client.id]),
        "chat_clear_url": reverse("client-chat-clear", args=[client.id]),
        "chat_delete_url_template": reverse(
            "client-chat-delete-message", args=[client.id, 0]
        ).replace("/0/delete/", "/__ID__/delete/"),
    })


@login_required
@require_POST
def update_client_app_access(request, client_id):
    """Staff: enable/disable client wallet app access and set/reset PIN."""
    client = get_object_or_404(Client, id=client_id)
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")

    enabled = (request.POST.get("app_access_enabled") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    pin = (request.POST.get("app_pin") or "").strip()
    pin_confirm = (request.POST.get("app_pin_confirm") or "").strip()
    clear_pin = (request.POST.get("clear_pin") or "").strip().lower() in ("1", "true", "on", "yes")
    revoke_sessions = (request.POST.get("revoke_sessions") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )

    pin_digits = "".join(ch for ch in pin if ch.isdigit())
    if pin and pin != pin_digits:
        messages.error(request, "PIN must contain digits only.")
        return redirect("client-detail", client_id=client.id)
    if pin_digits and (not (4 <= len(pin_digits) <= 8)):
        messages.error(request, "PIN must be 4–8 digits.")
        return redirect("client-detail", client_id=client.id)
    if pin_digits and pin_digits != "".join(ch for ch in pin_confirm if ch.isdigit()):
        messages.error(request, "PIN confirmation does not match.")
        return redirect("client-detail", client_id=client.id)

    client.app_access_enabled = enabled
    update_fields = ["app_access_enabled"]

    if clear_pin:
        client.app_pin_hash = ""
        client.app_access_enabled = False
        update_fields = ["app_access_enabled", "app_pin_hash"]
    elif pin_digits:
        client.set_app_pin(pin_digits)
        # Setting a PIN implies the client should be able to sign in.
        client.app_access_enabled = True
        update_fields = ["app_access_enabled", "app_pin_hash"]

    if client.app_access_enabled and not client.app_pin_hash and not clear_pin:
        messages.error(request, "Set a PIN before enabling app access.")
        return redirect("client-detail", client_id=client.id)

    client.save(update_fields=update_fields)
    client.refresh_from_db(fields=["app_pin_hash", "app_access_enabled"])

    if pin_digits and not client.check_app_pin(pin_digits):
        messages.error(
            request,
            "PIN did not save correctly. Try again, or contact support if this keeps happening.",
        )
        return redirect("client-detail", client_id=client.id)

    if revoke_sessions or clear_pin or not client.app_access_enabled:
        from django.utils import timezone
        from .models import ClientAppSession

        ClientAppSession.objects.filter(client=client, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )

    if clear_pin:
        messages.success(request, "Client app PIN cleared and access disabled.")
    elif pin_digits and client.app_access_enabled:
        messages.success(
            request,
            f"Client app access enabled. Sign in with this profile’s phone/email and PIN ({len(pin_digits)} digits).",
        )
    elif pin_digits:
        messages.success(request, "Client app PIN updated.")
    elif client.app_access_enabled:
        messages.success(request, "Client app access enabled.")
    else:
        messages.success(request, "Client app access disabled. Active sessions revoked.")

    return redirect("client-detail", client_id=client.id)


@login_required
@require_POST
def test_client_app_login(request, client_id):
    """Staff: verify PIN against this client using the same logic as the mobile API."""
    client = get_object_or_404(Client.objects.select_related("organization"), id=client_id)
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")

    from .client_app_auth import find_client_for_login, normalize_email, normalize_phone

    pin = "".join(ch for ch in (request.POST.get("test_pin") or "") if ch.isdigit())
    use_email = (request.POST.get("use_email") or "").strip().lower() in ("1", "true", "on", "yes")

    if not pin:
        messages.error(request, "Enter a test PIN to verify.")
        return redirect("client-detail", client_id=client.id)

    org = client.organization
    if use_email:
        if not client.email:
            messages.error(request, "This client has no email on file to test with.")
            return redirect("client-detail", client_id=client.id)
        matched = find_client_for_login(org, email=client.email, require_enabled=False)
        identifier = f"email {normalize_email(client.email)}"
    else:
        if not client.phone_number:
            messages.error(request, "This client has no phone on file to test with.")
            return redirect("client-detail", client_id=client.id)
        matched = find_client_for_login(org, phone=client.phone_number, require_enabled=False)
        identifier = f"phone {normalize_phone(client.phone_number)}"

    if not matched:
        messages.error(
            request,
            f"Lookup failed for {identifier}. The app will not find this client.",
        )
        return redirect("client-detail", client_id=client.id)

    if matched.id != client.id:
        messages.error(
            request,
            f"Lookup for {identifier} matched a DIFFERENT client "
            f"(#{matched.id} {matched.full_display_name}), not this profile (#{client.id}). "
            f"Fix duplicate phone/email, or sign in with a unique value for this client.",
        )
        return redirect("client-detail", client_id=client.id)

    if not client.app_access_enabled:
        messages.error(request, "App access is disabled on this client.")
        return redirect("client-detail", client_id=client.id)

    if not client.app_pin_hash:
        messages.error(request, "No PIN is stored on this client. Save a new PIN first.")
        return redirect("client-detail", client_id=client.id)

    if client.check_app_pin(pin):
        messages.success(
            request,
            f"PIN OK for this client via {identifier}. "
            f"Use Client App Portal No. + that phone/email + this PIN in the app.",
        )
    else:
        messages.error(
            request,
            "PIN does NOT match the hash stored for this client. "
            "Enter a new PIN + confirm below and Save again, then re-test here.",
        )

    return redirect("client-detail", client_id=client.id)


def _note_assignee(client, raw):
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    return User.objects.filter(
        id=int(raw),
        organization_memberships__organization=client.organization,
        organization_memberships__is_active=True,
    ).exclude(
        organization_memberships__role=OrganizationMembership.Role.OWNER,
    ).first()


def _note_follow_up(raw):
    """(date or None, ok)."""
    from django.utils.dateparse import parse_date

    raw = (raw or "").strip()
    if not raw:
        return None, True
    try:
        parsed = parse_date(raw)
    except ValueError:
        parsed = None
    return parsed, parsed is not None


def _filter_date(raw):
    """A YYYY-MM-DD filter value, or None when blank or invalid."""
    parsed, _ok = _note_follow_up(raw)
    return parsed


def _person_label(user):
    if not user:
        return "Unassigned"
    return user.get_full_name() or user.username


def _note_date_label(value):
    return value.strftime("%b %d, %Y").replace(" 0", " ") if value else "No date"


def _note_redirect(request, note):
    from .policies import is_safe_internal_url

    next_url = (request.POST.get("next") or "").strip()
    if next_url.startswith("/") and is_safe_internal_url(request, next_url):
        return redirect(f"{next_url.split('#')[0]}#note-{note.id}")
    return redirect(f"{reverse('client-detail', args=[note.client_id])}#note-{note.id}")


@login_required
@require_POST
def add_client_note(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")

    content = (request.POST.get("content") or "").strip()
    follow_up_date, date_ok = _note_follow_up(request.POST.get("follow_up_date"))

    if not content:
        messages.error(request, "Please enter a note.")
        return redirect("client-detail", client_id=client.id)
    if not date_ok:
        messages.error(request, "Please pick a valid follow-up date.")
        return redirect("client-detail", client_id=client.id)

    try:
        assigned_to = _note_assignee(client, request.POST.get("assigned_to"))

        note = ClientNote.objects.create(
            client=client,
            created_by=request.user,
            assigned_to=assigned_to,
            content=content,
            follow_up_date=follow_up_date,
        )

        if assigned_to:
            Notification.objects.create(
                user=assigned_to,
                client=client,
                note=note,
                level=Notification.Level.WARNING,
                title="New client note assigned",
                message=f"{request.user.get_full_name() or request.user.username} assigned you a note for {client.name}.",
            )

        if note.follow_up_date:
            Notification.objects.create(
                user=request.user,
                client=client,
                note=note,
                level=Notification.Level.WARNING,
                title="Client follow-up reminder",
                message=f"Follow up on {client.name} on {_note_date_label(note.follow_up_date)}.",
            )
    except (OperationalError, ProgrammingError):
        messages.error(request, "Notes table is not available yet. Please run migrations.")
        return redirect("client-detail", client_id=client.id)

    messages.success(request, "Note saved.")
    return redirect("client-detail", client_id=client.id)


@login_required
@require_POST
def edit_client_note(request, note_id):
    from .models import ClientNoteHistory

    note = get_object_or_404(ClientNote.objects.select_related("client", "created_by", "assigned_to"), id=note_id)
    client = note.client
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")

    content = (request.POST.get("content") or "").strip()
    follow_up_date, date_ok = _note_follow_up(request.POST.get("follow_up_date"))
    if not content:
        messages.error(request, "A note can't be empty.")
        return _note_redirect(request, note)
    if not date_ok:
        messages.error(request, "Please pick a valid follow-up date.")
        return _note_redirect(request, note)
    assigned_to = _note_assignee(client, request.POST.get("assigned_to"))

    changes = []
    if content != note.content:
        changes.append({"field": "Note", "old": note.content, "new": content})
    if follow_up_date != note.follow_up_date:
        changes.append(
            {
                "field": "Follow-up date",
                "old": _note_date_label(note.follow_up_date),
                "new": _note_date_label(follow_up_date),
            }
        )
    if assigned_to != note.assigned_to:
        changes.append(
            {"field": "Assigned to", "old": _person_label(note.assigned_to), "new": _person_label(assigned_to)}
        )
    if not changes:
        messages.info(request, "Nothing changed.")
        return _note_redirect(request, note)

    previous_assignee = note.assigned_to
    date_changed = follow_up_date != note.follow_up_date
    with transaction.atomic():
        note.content = content
        note.follow_up_date = follow_up_date
        note.assigned_to = assigned_to
        note.updated_at = timezone.now()
        note.updated_by = request.user
        note.save(update_fields=["content", "follow_up_date", "assigned_to", "updated_at", "updated_by"])
        ClientNoteHistory.objects.create(
            note=note, actor=request.user, action=ClientNoteHistory.Action.EDITED, changes=changes
        )

        editor = _person_label(request.user)
        if assigned_to and assigned_to != previous_assignee and assigned_to != request.user:
            Notification.objects.create(
                user=assigned_to,
                client=client,
                note=note,
                level=Notification.Level.WARNING,
                title="Client note assigned to you",
                message=f"{editor} assigned you a note for {client.name}.",
            )
        if date_changed and follow_up_date and not note.is_done:
            for person in {note.assigned_to, note.created_by} - {None, request.user}:
                Notification.objects.create(
                    user=person,
                    client=client,
                    note=note,
                    level=Notification.Level.WARNING,
                    title="Follow-up date changed",
                    message=f"{editor} moved the follow-up for {client.name} to {_note_date_label(follow_up_date)}.",
                )

    messages.success(request, "Note updated. The change is saved in its history.")
    return _note_redirect(request, note)


@login_required
@require_POST
def reopen_client_note(request, note_id):
    from .models import ClientNoteHistory

    note = get_object_or_404(ClientNote.objects.select_related("client"), id=note_id)
    if not _has_active_org_access(request.user, note.client.organization_id):
        deny_access("Access denied.")
    if note.is_done:
        with transaction.atomic():
            note.is_done = False
            note.completed_at = None
            note.completed_by = None
            note.save(update_fields=["is_done", "completed_at", "completed_by"])
            ClientNoteHistory.objects.create(
                note=note, actor=request.user, action=ClientNoteHistory.Action.REOPENED
            )
        messages.success(request, "Note reopened.")
    return _note_redirect(request, note)


@login_required
@require_POST
def mark_client_note_done(request, note_id):
    from .models import ClientNoteHistory

    note = get_object_or_404(ClientNote.objects.select_related("client", "created_by", "assigned_to"), id=note_id)
    if not _has_active_org_access(request.user, note.client.organization_id):
        deny_access("Access denied.")

    if not note.is_done:
        note.is_done = True
        note.completed_at = timezone.now()
        note.completed_by = request.user
        note.save(update_fields=["is_done", "completed_at", "completed_by"])
        ClientNoteHistory.objects.create(note=note, actor=request.user, action=ClientNoteHistory.Action.COMPLETED)
        Notification.objects.filter(note=note).update(is_read=True)
        
        if note.created_by and note.created_by != request.user:
            Notification.objects.create(
                user=note.created_by,
                client=note.client,
                level=Notification.Level.INFO,
                title="Client Note Completed",
                message=f"{request.user.get_full_name() or request.user.username} marked your note for {note.client.name} as done.",
            )
            
        if note.assigned_to and note.assigned_to != request.user and note.assigned_to != note.created_by:
            Notification.objects.create(
                user=note.assigned_to,
                client=note.client,
                level=Notification.Level.INFO,
                title="Client Note Completed",
                message=f"{request.user.get_full_name() or request.user.username} marked the note assigned to you for {note.client.name} as done.",
            )

        messages.success(request, "Note marked as done.")

    return _note_redirect(request, note)


@login_required
def open_notification(request, notification_id):
    try:
        notif = get_object_or_404(
            Notification.objects.select_related("client", "note", "insurance_company", "policy"),
            id=notification_id,
            user=request.user,
        )
    except (OperationalError, ProgrammingError):
        messages.error(request, "Notifications are temporarily unavailable. Please run migrations.")
        return redirect("dashboard")

    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])

    from .notification_actions import is_safe_action_url, task_board_action_url

    if is_safe_action_url(getattr(notif, "action_url", "") or ""):
        return redirect(notif.action_url)

    if notif.insurance_company_id:
        return redirect("insurance-company-detail", company_id=notif.insurance_company_id)

    if notif.policy_id and not notif.client_id:
        return redirect("insurance-policy-detail", policy_id=notif.policy_id)

    if notif.client_id:
        anchor = f"#note-{notif.note_id}" if notif.note_id else ""
        return redirect(f"{redirect('client-detail', client_id=notif.client_id).url}{anchor}")

    if notif.event_type in {"agent_task_assigned", "quote_lead_assigned"}:
        return redirect(task_board_action_url())

    messages.info(request, notif.title or "Notification opened.")
    return redirect("dashboard")


@login_required
@require_POST
def mark_notification_read(request, notification_id):
    """Mark a single notification as read (AJAX or form POST)."""
    try:
        notif = Notification.objects.filter(user=request.user, id=notification_id).first()
    except (OperationalError, ProgrammingError):
        return JsonResponse({"success": False, "error": "unavailable"}, status=503)
    if not notif:
        return JsonResponse({"success": False, "error": "not_found"}, status=404)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])
    unread = Notification.objects.filter(user=request.user, is_read=False).count()
    return JsonResponse({"success": True, "unread_count": unread})


@login_required
@require_POST
def mark_all_notifications_read(request):
    """Mark all of the current user's unread notifications as read."""
    try:
        updated = Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    except (OperationalError, ProgrammingError):
        return JsonResponse({"success": False, "error": "unavailable"}, status=503)
    return JsonResponse({"success": True, "updated": updated, "unread_count": 0})


@login_required
def get_client_details(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    # Security: Only owner can fetch across branches if they own BOTH
    if not _has_active_owner_access(request.user, client.organization_id):
        return JsonResponse({"status": "error", "message": "Access denied"}, status=403)
        
    data = {
        "first_name": client.first_name,
        "last_name": client.last_name,
        "middle_name": client.middle_name,
        "ssn": client.ssn,
        "driver_license": client.driver_license,
        "dob": client.dob.isoformat() if client.dob else "",
        "phone_number": client.phone_number,
        "building_no": client.building_no,
        "street_address": client.street_address,
        "apartment": client.apartment,
        "city": client.city,
        "state": client.state,
        "zip_code": client.zip_code,
        "county": client.county,
        "email": client.email,
        "gender": client.gender,
    }
    return JsonResponse({"status": "success", "data": data})


@login_required
def all_clients(request):
    organizations = _get_user_organizations(request)
    clients = (
        Client.objects.filter(organization__in=organizations)
        .select_related("referral")
        .order_by("-created_at")
    )
    
    # Advanced filter params
    query = request.GET.get('q', '').strip()
    selected_source = request.GET.get('source', '').strip()
    selected_client_type = request.GET.get('client_type', '').strip()
    selected_referral = request.GET.get('referral', '').strip()

    if query:
        from django.db.models import Case, IntegerField, When

        from .client_search import build_full_client_search_q, search_clients_ranked

        ranked = search_clients_ranked(organizations, query, limit=500)
        ranked_ids = [client.id for client in ranked]
        if ranked_ids:
            preserved = Case(
                *[When(pk=pk, then=pos) for pos, pk in enumerate(ranked_ids)],
                default=len(ranked_ids),
                output_field=IntegerField(),
            )
            clients = (
                Client.objects.filter(organization__in=organizations, id__in=ranked_ids)
                .select_related("referral")
                .order_by(preserved)
            )
        else:
            clients = clients.filter(build_full_client_search_q(query)).distinct()
    else:
        clients = clients.distinct()
    
    if selected_source:
        clients = clients.filter(source_filter_q(selected_source))
        
    if selected_client_type == 'commercial':
        clients = clients.filter(is_commercial=True)
    elif selected_client_type == 'individual':
        clients = clients.filter(is_commercial=False)
        
    if selected_referral:
        clients = clients.filter(referral_id=selected_referral)

    db_sources = Client.objects.filter(organization__in=organizations).values_list('source', flat=True).distinct()
    source_choices = build_source_choices(db_sources, organizations=organizations)

    referrals = Referral.objects.filter(organization__in=organizations).order_by('name')

    paginator = Paginator(clients, 12)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
        
    return render(request, "core/all_clients.html", {
        "page_obj": page_obj,
        "search_query": query,
        "selected_source": selected_source,
        "selected_client_type": selected_client_type,
        "selected_referral": selected_referral,
        "source_choices": source_choices,
        "referrals": referrals,
    })


@login_required
def add_vehicle(request, client_id):
    from django.db import IntegrityError

    client = get_object_or_404(Client, id=client_id)
    if not _has_active_org_access(request.user, client.organization_id):
        deny_access("Access denied.")

    if request.method == "POST":
        from .vin_validation import normalize_vin

        vin = normalize_vin(request.POST.get("vin", ""))
        if vin:
            # Block only if the same client already has this VIN (active vehicle)
            existing_same_client = Vehicle.objects.filter(vin=vin, client=client).first()
            if existing_same_client:
                messages.info(request, f"This vehicle (VIN: {vin}) is already in {client}'s profile.")
                return redirect("client-detail", client_id=client.id)

        form = VehicleForm(request.POST, client=client)
        if form.is_valid():
            try:
                vehicle = form.save(commit=False)
                vehicle.client = client
                vehicle.save()
                messages.success(request, f"Vehicle {vehicle} added for {client}.")
                return redirect("client-detail", client_id=client.id)
            except IntegrityError:
                messages.error(
                    request,
                    "This client already has an active vehicle with that VIN.",
                )
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, error)
    else:
        # Generate a unique auto-generic vehicle number
        auto_vnum = f"VEH-{get_random_string(6, allowed_chars='0123456789')}"
        form = VehicleForm(initial={'vehicle_number': auto_vnum}, client=client)
    
    from .vin_validation import VIN_DECODE_VEHICLE_TYPES
    import json

    return render(
        request,
        "core/add_vehicle.html",
        {
            "client": client,
            "form": form,
            "vin_decode_vehicle_types_json": json.dumps(sorted(VIN_DECODE_VEHICLE_TYPES)),
        },
    )


@login_required
def check_vin_ajax(request):
    from .vin_validation import normalize_vin, validate_vin, vehicle_type_skips_vin_decode

    vin = normalize_vin(request.GET.get("vin", ""))
    org_id = request.GET.get("org_id", "").strip()
    client_id = request.GET.get("client_id", "").strip()
    vehicle_id = request.GET.get("vehicle_id", "").strip()
    legacy_mode = request.GET.get("legacy", "").strip().lower() in {"1", "true", "yes"}
    vehicle_type = request.GET.get("vehicle_type", "passenger").strip()
    manual_mode = vehicle_type_skips_vin_decode(vehicle_type) and not legacy_mode

    if not vin:
        return JsonResponse({"exists": False, "is_valid": False})

    if not org_id.isdigit() or not _has_active_org_access(request.user, int(org_id)):
        return JsonResponse({"exists": False, "is_valid": False})

    is_valid_format, validation_message = validate_vin(
        vin, legacy=legacy_mode, manual_type=manual_mode
    )
    
    # Base filter for active vehicles with this VIN in the organization
    org_vehicles = Vehicle.objects.filter(vin=vin, client__organization_id=int(org_id))
    if vehicle_id.isdigit():
        org_vehicles = org_vehicles.exclude(id=int(vehicle_id))
    
    exists_this_client = False
    if client_id.isdigit():
        exists_this_client = org_vehicles.filter(client_id=int(client_id)).exists()
    
    # Other owners (excluding the current client if client_id is passed)
    other_vehicles = org_vehicles
    if client_id.isdigit():
        other_vehicles = other_vehicles.exclude(client_id=int(client_id))
        
    other_owners = []
    for v in other_vehicles.select_related("client"):
        c = v.client
        name_val = c.business_name if c.is_commercial and c.business_name else f"{c.first_name} {c.last_name}".strip()
        other_owners.append({
            "name": name_val,
            "vehicle": f"{v.year} {v.make} {v.model}",
            "plate": v.plate_number or "N/A"
        })
        
    primary_vehicle = org_vehicles.first()
    
    decoded_fallback = {}
    if primary_vehicle:
        decoded_fallback = {
            "year": primary_vehicle.year,
            "make": primary_vehicle.make,
            "model": primary_vehicle.model,
            "body_type": primary_vehicle.body_type,
            "fuel_type": primary_vehicle.fuel_type,
            "cylinders": primary_vehicle.cylinders,
            "seats": primary_vehicle.seats,
            "weight": primary_vehicle.weight,
            "color": primary_vehicle.color
        }

    response_data = {
        "exists": exists_this_client,  # keep 'exists' mapped to same-client for backward compatibility
        "exists_this_client": exists_this_client,
        "exists_other_client": len(other_owners) > 0,
        "is_valid": is_valid_format,
        "is_legacy": legacy_mode and is_valid_format,
        "is_manual_type": manual_mode and is_valid_format,
        "validation_message": validation_message,
        "other_owners": other_owners,
    }
    
    if decoded_fallback:
        response_data["decoded"] = decoded_fallback
        
    if exists_this_client or len(other_owners) > 0:
        return JsonResponse(response_data)
        
    # 2. If it's a new VIN and valid, try to decode it via NHTSA API (standard types only)
    decoded_data = {}
    if is_valid_format and not legacy_mode and not manual_mode:
        try:
            import requests
            url = f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"
            response = requests.get(url, timeout=5)
            if response.status_code == 200:
                data = response.json().get("Results", [{}])[0]
                # Map NHTSA fields to our model fields
                decoded_data = {
                    "year": data.get("ModelYear"),
                    "make": data.get("Make"),
                    "model": data.get("Model"),
                    "body_type": _map_nhtsa_body_class(data.get("BodyClass")),
                    "fuel_type": data.get("FuelTypePrimary"),
                    "cylinders": data.get("EngineCylinders"),
                    "seats": data.get("Seats"),
                    "color": data.get("ExteriorColor"),
                }
        except Exception:
            pass
            
    if decoded_data:
        response_data["decoded"] = decoded_data
        
    return JsonResponse(response_data)


@login_required
def check_client_name_ajax(request):
    from .client_duplicates import find_duplicate_commercial_client, find_duplicate_client

    first_name = request.GET.get("first_name", "").strip()
    middle_name = request.GET.get("middle_name", "").strip()
    last_name = request.GET.get("last_name", "").strip()
    driver_license = request.GET.get("driver_license", "").strip()
    business_name = request.GET.get("business_name", "").strip()
    business_ein = request.GET.get("business_ein", "").strip()
    is_commercial = request.GET.get("is_commercial", "").strip().lower() in {"1", "true", "yes", "on"}
    org_id = request.GET.get("org_id", "").strip()
    exclude_client_id = request.GET.get("exclude_client_id", "").strip()
    
    if not org_id.isdigit() or not _has_active_org_access(request.user, int(org_id)):
        return JsonResponse({"exists": False})

    from .models import Organization

    organization = Organization.objects.filter(id=int(org_id)).first()
    if not organization:
        return JsonResponse({"exists": False})
    
    exclude_id = int(exclude_client_id) if exclude_client_id.isdigit() else None

    if is_commercial:
        if not business_name and not business_ein:
            return JsonResponse({"exists": False})
        duplicate = find_duplicate_commercial_client(
            organization,
            business_name=business_name or last_name,
            business_ein=business_ein,
            exclude_client_id=exclude_id,
        )
    else:
        if not first_name or not last_name:
            return JsonResponse({"exists": False})
        duplicate = find_duplicate_client(
            organization,
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            driver_license=driver_license,
            exclude_client_id=exclude_id,
            is_commercial=False,
        )

    if not duplicate:
        return JsonResponse({"exists": False})

    from .client_duplicates import duplicate_client_message

    return JsonResponse({"exists": True, "message": duplicate_client_message(duplicate)})


@login_required
def vehicle_detail(request, vehicle_id):
    vehicle = get_object_or_404(Vehicle.all_objects, id=vehicle_id)
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        deny_access("Access denied.")
    
    from django.db.models import Q
    # Show all docs for this client's fleet
    documents = ServiceDocument.objects.filter(
        Q(vehicle__client=vehicle.client) | 
        Q(service_record__vehicle__client=vehicle.client)
    ).distinct().order_by("-uploaded_at")
    service_records = vehicle.service_records.order_by("-transaction_date", "created_at")
    latest_service = service_records.first()
    
    # Paginate documents (docs tab)
    doc_paginator = Paginator(documents, 12)
    doc_page_number = request.GET.get('doc_page')
    page_obj = doc_paginator.get_page(doc_page_number)
    
    # Paginate service records (transactions tab)
    svc_paginator = Paginator(service_records, 12)
    svc_page_number = request.GET.get('svc_page')
    services_page_obj = svc_paginator.get_page(svc_page_number)
    # Keep latest_service from full queryset (not paginated)
    latest_service = service_records.first()

    can_delete_receipt = user_can_delete_receipt(request.user, vehicle.client.organization_id)
    can_issue_refund = user_can_issue_refund(request.user, vehicle.client.organization_id)

    organization = Organization.objects.only("state", "name").get(pk=vehicle.client.organization_id)
    dmv_state = normalize_state_code(organization.state)
    dmv_doc_categories = build_vehicle_document_hub(documents=documents, state_code=dmv_state)
    dmv_hub_total = sum(cat["count"] for cat in dmv_doc_categories)
    dmv_hub_attached = sum(cat["attached_count"] for cat in dmv_doc_categories)

    return render(request, "core/vehicle_detail.html", {
        "vehicle": vehicle,
        "page_obj": page_obj,
        "services_page_obj": services_page_obj,
        "latest_service": latest_service,
        "can_delete_receipt": can_delete_receipt,
        "can_issue_refund": can_issue_refund,
        "dmv_doc_categories": dmv_doc_categories,
        "dmv_hub_total": dmv_hub_total,
        "dmv_hub_attached": dmv_hub_attached,
        "dmv_state_code": dmv_state,
        "dmv_state_label": get_state_label(dmv_state),
    })


@login_required
def start_process(request, vehicle_id):
    vehicle = get_object_or_404(Vehicle.all_objects, id=vehicle_id)
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        deny_access("Access denied.")
    
    if request.method == "POST":
        form = VehicleServiceForm(request.POST, organization=vehicle.client.organization)
        if form.is_valid():
            record = form.save(commit=False)
            record.vehicle = vehicle
            record.organization = vehicle.client.organization
            record.handled_by = request.user
            
            # Snapshots of vehicle info for the receipt
            record.vehicle_number = vehicle.vehicle_number
            record.vin = vehicle.vin
            record.plate_number = vehicle.plate_number
            
            # Snapshots of client info
            record.client_name = vehicle.client.name
            record.client_address = vehicle.client.full_address
            client_source = (vehicle.client.source or "").strip()
            if client_source:
                record.source = client_source
            
            # Logic for payment and balance
            total_paid = form.cleaned_data.get('paid_amount')
            if total_paid is None:
                total_paid = Decimal("0")
            record.paid_amount = total_paid
            total_fees = (
                (record.processing_fee or Decimal("0"))
                + (record.dmv_fee or Decimal("0"))
                + (record.sales_tax or Decimal("0"))
                + (record.dmv_sales_tax or Decimal("0"))
                + (record.other_fees or Decimal("0"))
                + (record.other_dmv_fee or Decimal("0"))
                + (record.credit_card_fee or Decimal("0"))
            )

            # Auto-link to referral if this client came from a referralship
            if vehicle.client.referral:
                record.referral = vehicle.client.referral
                record.referral_balance = total_fees - total_paid
            
            record.save()

            # Payment ledger is created only when balance payments are logged from the hub.
            
            # If referral and there is a balance, create a ReferralPayment ledger record
            if record.referral and record.referral_balance > 0:
                from .models import ReferralPayment
                ReferralPayment.objects.create(
                    referral=record.referral,
                    service_record=record,
                    amount=record.referral_balance,
                    payment_type="debt",
                    notes=f"Initial debt from {record.service_type_label}"
                )

            ServiceAuditLog.objects.create(
                organization=record.organization,
                service_record=record,
                actor=request.user,
                action="created",
                details=f"Service {record.service_type} started for vehicle {vehicle}. Paid: {record.paid_amount}, Balance: {record.referral_balance}"
            )
            
            messages.success(request, f"Service {record.service_type} created successfully.")
            
            # Send Confirmation Email and Log
            if vehicle.client.email:
                subject = f"Case Confirmation: {record.case_id} - {record.service_type_label}"
                context = {
                    "client_name": vehicle.client.name,
                    "service_type": record.service_type_label,
                    "case_id": record.case_id,
                    "psb_name": record.organization.name,
                }
                mail_dispatch_status = send_email_robustly(
                    send_automation_email,
                    vehicle.client.email,
                    subject,
                    "core/emails/confirmation.html",
                    context,
                )
                
                AutomationLog.objects.create(
                    organization=record.organization,
                    service_record=record,
                    vehicle=vehicle,
                    client=vehicle.client,
                    log_type="confirmation",
                    sent_to=vehicle.client.email,
                    details=f"Initial case confirmation {mail_dispatch_status} for {record.case_id}.",
                )
            return redirect("client-detail", client_id=vehicle.client.id)
    else:
        form = VehicleServiceForm(organization=vehicle.client.organization)
    
    return render(request, "core/start_process.html", {"vehicle": vehicle, "form": form})


@login_required
def get_latest_news(request):
    from .site_news import unread_news_for_user

    organizations = _get_user_organizations(request)
    news = unread_news_for_user(request.user, organizations).first()
    if news:
        return JsonResponse({
            "id": news.id,
            "title": news.title,
            "content": news.content,
        })
    return JsonResponse({"id": None})


@login_required
def dashboard(request):
    if request.user.is_superuser:
        return redirect("/admin/")
        
    organizations = _get_user_organizations(request)
    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True,
        organization__is_active=True,
        organization__in=organizations
    ).select_related("organization")

    if not memberships.exists():
        messages.error(request, "Your account is currently disabled for all psbs. Contact an owner.")
        logout(request)
        return redirect("login")
    
    # Client/Vehicle flow is now handled by separate views.
    # Dashboard just shows overview statistics and quick links.

    owner_org_ids = list(
        memberships.filter(role=OrganizationMembership.Role.OWNER).values_list(
            "organization_id", flat=True
        )
    )
    is_owner = bool(owner_org_ids)
    owner_orgs = Organization.objects.filter(id__in=owner_org_ids) if is_owner else Organization.objects.none()
    
    scope_qs = ServiceRecord.objects.filter(organization__in=organizations)
    # Visibility unlocked: Agents can see all records in their PSB
    # if not is_owner:
    #     scope_qs = scope_qs.filter(handled_by=request.user)

    today = timezone.localdate()
    month_start = today.replace(day=1)
    year_start = today.replace(month=1, day=1)

    service_records = (
        scope_qs.select_related("organization", "handled_by")
        .order_by("-created_at")[:3]
    )

    audit_scope = ServiceAuditLog.objects.filter(service_record__organization__in=organizations)
    # Visibility unlocked: Agents can see all audit logs in their PSB
    # if not is_owner:
    #     audit_scope = audit_scope.filter(service_record__handled_by=request.user)

    audit_logs = (
        audit_scope.select_related("actor", "organization", "service_record")
        .order_by("-created_at")[:5]
    )

    service_totals_qs = (
        scope_qs.values("service_type")
        .annotate(total=Count("id"), amount=Sum("service_fee"))
        .order_by("-total")
    )
    status_totals_qs = (
        scope_qs.values("status")
        .annotate(total=Count("id"))
        .order_by("-total")
    )
    service_type_map = dict(ServiceRecord.SERVICE_TYPES)
    status_map = dict(ServiceRecord.STATUS_CHOICES)
    service_totals = [
        {
            **row,
            "service_label": service_type_map.get(row["service_type"], row["service_type"]),
        }
        for row in service_totals_qs
    ]
    status_totals = [
        {
            **row,
            "status_label": status_map.get(row["status"], row["status"]),
        }
        for row in status_totals_qs
    ]

    overall_totals = scope_qs.aggregate(
        total_amount=Sum("service_fee"),
        total_processing=Sum("processing_fee"),
        total_dmv=Sum("dmv_fee"),
        total_tax=Sum("sales_tax"),
        total_card=Sum("credit_card_fee"),
    )
    overall_amount = overall_totals["total_amount"] or Decimal("0")
    overall_net_profit = overall_totals["total_processing"] or Decimal("0")

    yearly_qs = scope_qs.filter(yearly_record_q(year_start, today))
    monthly_qs = scope_qs.filter(monthly_record_q(month_start, today))
    daily_qs = scope_qs.filter(daily_record_q(today))
    
    yearly_report = yearly_qs.aggregate(
        total_records=Count("id"),
        processing_fee=Sum("processing_fee")
    )
    yearly_report["net_profit"] = yearly_report["processing_fee"] or Decimal("0")
    monthly_report = monthly_qs.aggregate(
        total_records=Count("id"),
        total_amount=Sum("service_fee"),
        processing_fee=Sum("processing_fee"),
        dmv_fee=Sum("dmv_fee"),
        sales_tax=Sum("sales_tax"),
        credit_card_fee=Sum("credit_card_fee"),
    )
    monthly_report["completed"] = monthly_qs.filter(status="completed").count()
    monthly_report["pending"] = monthly_qs.filter(status="pending").count()
    monthly_report["failed"] = monthly_qs.filter(status="failed").count()
    monthly_report["net_profit"] = monthly_report["processing_fee"] or Decimal("0")
    monthly_report["total_amount"] = monthly_report["total_amount"] or Decimal("0")
    monthly_report["processing_fee"] = monthly_report["processing_fee"] or Decimal("0")
    monthly_report["dmv_fee"] = monthly_report["dmv_fee"] or Decimal("0")
    monthly_report["sales_tax"] = monthly_report["sales_tax"] or Decimal("0")
    monthly_report["credit_card_fee"] = monthly_report["credit_card_fee"] or Decimal("0")

    daily_report = daily_qs.aggregate(
        total_records=Count("id"),
        total_amount=Sum("service_fee"),
        processing_fee=Sum("processing_fee"),
        dmv_fee=Sum("dmv_fee"),
        sales_tax=Sum("sales_tax"),
        credit_card_fee=Sum("credit_card_fee"),
    )
    daily_report["completed"] = daily_qs.filter(status="completed").count()
    daily_report["pending"] = daily_qs.filter(status="pending").count()
    daily_report["failed"] = daily_qs.filter(status="failed").count()
    daily_report["net_profit"] = daily_report["processing_fee"] or Decimal("0")
    daily_report["total_amount"] = daily_report["total_amount"] or Decimal("0")
    daily_report["processing_fee"] = daily_report["processing_fee"] or Decimal("0")
    daily_report["dmv_fee"] = daily_report["dmv_fee"] or Decimal("0")
    daily_report["sales_tax"] = daily_report["sales_tax"] or Decimal("0")
    daily_report["credit_card_fee"] = daily_report["credit_card_fee"] or Decimal("0")

    service_cards = build_service_cards(scope_qs, organizations, today, month_start, year_start)

    show_all_services_card = False
    if len(service_cards) >= 8:
        service_cards = service_cards[:7]
        show_all_services_card = True

    owner_agents = []
    if is_owner:
        owner_agents = OrganizationMembership.objects.filter(
            organization_id__in=owner_org_ids
        ).exclude(user=request.user).select_related("user", "organization")
        
    user_can_view_reports = any(m.can_view_reports for m in memberships)
    user_can_view_net_profit = any(m.can_view_net_profit for m in memberships)
    user_can_manage_referrals = any(m.can_manage_referrals for m in memberships)
    user_can_trigger_automation = any(m.can_trigger_automation for m in memberships)
    user_can_view_banking = any(m.can_view_banking for m in memberships)
    
    # Also check if automation is enabled for any of the user's organizations
    automation_enabled = organizations.filter(is_automation_enabled=True).exists()
    intake_orgs = organizations.filter(is_public_intake_enabled=True)
    public_intake_enabled = intake_orgs.exists()

    total_outstanding_referral_balance = Decimal("0")
    if is_owner or user_can_manage_referrals:
        # Sum from all service records in accessible organizations (ignoring handled_by)
        service_outstanding = ServiceRecord.objects.filter(
            organization__in=organizations,
            is_referral_paid=False
        ).aggregate(
            total=Sum('referral_balance')
        )['total'] or Decimal("0")
        
        # Sum from initial balances of referrals in accessible orgs
        initial_outstanding = Referral.objects.filter(
            organization__in=organizations
        ).aggregate(
            total=Sum('initial_balance')
        )['total'] or Decimal("0")
        
        total_outstanding_referral_balance = service_outstanding + initial_outstanding

    # Automation data
    # Only show logs from psbs that have automation enabled
    automation_logs = AutomationLog.objects.filter(
        organization__in=organizations,
        organization__is_automation_enabled=True
    ).select_related("vehicle", "client").order_by("-timestamp")[:5]
    
    # Upcoming expirations (next 45 days)
    # Only show vehicles from psbs that have automation enabled
    upcoming_expirations = Vehicle.objects.filter(
        client__organization__in=organizations,
        client__organization__is_automation_enabled=True,
        registration_expiration_date__gte=today,
        registration_expiration_date__lte=today + timedelta(days=45)
    ).select_related("client").order_by("registration_expiration_date")[:5]

    # Location Comparison (Owner Only)
    location_stats = []
    location_head_to_head = None
    if is_owner and not request.session.get('active_org_id') and organizations.count() > 1:
        org_stats_map = {
            row["organization_id"]: row
            for row in ServiceRecord.objects.filter(organization__in=organizations)
            .values("organization_id")
            .annotate(
                daily_profit=Sum("processing_fee", filter=daily_record_q(today)),
                monthly_profit=Sum("processing_fee", filter=monthly_record_q(month_start)),
                total_records=Count("id"),
            )
        }
        for org in organizations:
            stats = org_stats_map.get(org.id, {})
            location_stats.append({
                'id': org.id,
                'name': org.name,
                'city': org.city,
                'daily_profit': stats.get('daily_profit') or 0,
                'monthly_profit': stats.get('monthly_profit') or 0,
                'total_records': stats.get('total_records') or 0,
            })
        location_stats = sorted(location_stats, key=lambda x: x['monthly_profit'], reverse=True)
        max_records = max((s['total_records'] for s in location_stats), default=0)
        for rank, stat in enumerate(location_stats, start=1):
            stat['rank'] = rank
            stat['volume_pct'] = round(100 * stat['total_records'] / max_records) if max_records else 0

        if len(location_stats) >= 2:
            leader, runner_up = location_stats[0], location_stats[1]
            location_head_to_head = {
                'a': leader,
                'b': runner_up,
                'profit_delta': leader['monthly_profit'] - runner_up['monthly_profit'],
                'records_delta': leader['total_records'] - runner_up['total_records'],
            }

    pending_intakes = []
    if public_intake_enabled:
        pending_intakes = list(
            ClientIntake.objects.filter(
                organization__in=intake_orgs,
                status=ClientIntake.Status.PENDING,
            ).order_by("-created_at")
        )
        intake_vins = [intake.vin for intake in pending_intakes if intake.vin]
        existing_intake_vins = set(
            Vehicle.objects.filter(vin__in=intake_vins).values_list("vin", flat=True)
        ) if intake_vins else set()
        for intake in pending_intakes:
            intake.vin_exists = intake.vin in existing_intake_vins

    from .intake_fee_estimates import (
        NY_DMV_FEE_CALCULATOR_URL,
        NY_SALES_TAX_CALCULATOR_URL,
        show_ny_fee_estimate_section,
    )

    show_ny_fee_tools = any(
        show_ny_fee_estimate_section(org)
        for org in organizations.only("state")
    )

    from .psb_license import (
        organizations_needing_license_attention,
        psb_license_status,
        sync_organizations_license_alerts,
    )

    # License alerts + editor are owner-only (never shown to agents).
    psb_license_orgs = list(owner_orgs) if is_owner else []
    try:
        if psb_license_orgs:
            sync_organizations_license_alerts(psb_license_orgs)
    except Exception:
        pass
    psb_license_attention = (
        organizations_needing_license_attention(psb_license_orgs) if is_owner else []
    )
    psb_license_attention_has_expired = any(
        row["status"]["state"] == "expired" for row in psb_license_attention
    )
    psb_license_manage_orgs = [
        {"organization": org, "status": psb_license_status(org)}
        for org in psb_license_orgs
    ]
    psb_backup_orgs = []
    if is_owner and psb_license_orgs:
        from .psb_folder_backup import backup_settings_for

        for org in psb_license_orgs:
            row = backup_settings_for(org)
            psb_backup_orgs.append({"organization": org, "settings": row})

    return render(
        request,
        "core/dashboard.html",
        {
            "location_stats": location_stats,
            "location_head_to_head": location_head_to_head,
            "memberships": memberships,
            "owner_agents": owner_agents,
            "user_can_view_reports": user_can_view_reports,
            "user_can_view_net_profit": user_can_view_net_profit,
            "is_owner": is_owner,
            "owner_orgs": owner_orgs,
            "service_records": service_records,
            "audit_logs": audit_logs,
            "service_totals": service_totals,
            "status_totals": status_totals,
            "overall_amount": overall_amount,
            "overall_net_profit": overall_net_profit,
            "pending_intakes": pending_intakes,
            "yearly_report": yearly_report,
            "monthly_report": monthly_report,
            "daily_report": daily_report,
            "service_cards": service_cards,
            "show_all_services_card": show_all_services_card,
            "today": today,
            "overall_card_fees": overall_totals["total_card"] or Decimal("0"),
            "total_outstanding_referral_balance": total_outstanding_referral_balance,
            "automation_logs": automation_logs,
            "upcoming_expirations": upcoming_expirations,
            "user_can_manage_referrals": user_can_manage_referrals,
            "automation_enabled": automation_enabled,
            "public_intake_enabled": public_intake_enabled,
            "user_can_trigger_automation": user_can_trigger_automation,
            "user_can_view_banking": user_can_view_banking,
            "show_ny_fee_tools": show_ny_fee_tools,
            "ny_sales_tax_calculator_url": NY_SALES_TAX_CALCULATOR_URL,
            "ny_dmv_fee_calculator_url": NY_DMV_FEE_CALCULATOR_URL,
            "psb_license_attention": psb_license_attention,
            "psb_license_attention_has_expired": psb_license_attention_has_expired,
            "psb_license_manage_orgs": psb_license_manage_orgs,
            "psb_backup_orgs": psb_backup_orgs,
        },
    )


@login_required
def monthly_report_pdf(request):
    owner_org_ids = set(
        OrganizationMembership.objects.filter(
            user=request.user, role=OrganizationMembership.Role.OWNER
        ).values_list("organization_id", flat=True)
    )
    if not owner_org_ids:
        deny_access("Owner access required.")

    today = timezone.localdate()
    month_start = today.replace(day=1)
    monthly_qs = ServiceRecord.objects.filter(
        organization_id__in=owner_org_ids,
    ).filter(monthly_record_q(month_start, today))
    totals = monthly_qs.aggregate(
        total_amount=Sum("service_fee"),
        total_processing=Sum("processing_fee"),
        total_dmv=Sum("dmv_fee"),
        total_tax=Sum("sales_tax"),
        total_card=Sum("credit_card_fee"),
    )
    status = {
        "completed": monthly_qs.filter(status="completed").count(),
        "pending": monthly_qs.filter(status="pending").count(),
        "failed": monthly_qs.filter(status="failed").count(),
        "total_records": monthly_qs.count(),
    }

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="monthly-insights-dashboard.pdf"'
    pdf = canvas.Canvas(response, pagesize=A4)
    width, height = A4
    margin_x = 40
    content_width = width - (margin_x * 2)
    
    # Premium Color Palette
    electric_blue = colors.Color(0.0, 0.45, 0.95)
    emerald = colors.Color(0.06, 0.63, 0.45)
    amethyst = colors.Color(0.6, 0.2, 0.8)
    dark_slate = colors.Color(0.07, 0.1, 0.15)
    soft_gray = colors.Color(0.97, 0.98, 1.0)
    border_color = colors.Color(0.9, 0.92, 0.95)

    def draw_dashboard_frame():
        # Vibrant Left Sidebar Accent
        pdf.setFillColor(electric_blue)
        pdf.rect(0, 0, 8, height, fill=1, stroke=0)
        
        # Soft background for the main area
        pdf.setFillColor(colors.white)
        pdf.rect(8, 0, width-8, height, fill=1, stroke=0)
        
        # Header area
        pdf.setFillColor(dark_slate)
        pdf.rect(8, height - 120, width-8, 120, fill=1, stroke=0)
        
        org_for_logo = Organization.objects.filter(id__in=owner_org_ids).order_by("id").first()
        
        # Logo Frame (White rounded box)
        pdf.setFillColor(colors.white)
        pdf.roundRect(margin_x, height - 90, 60, 60, 10, fill=1, stroke=0)
        # Center logo in frame
        _draw_org_logo(pdf, org_for_logo, margin_x + 5, height - 35, size=50)
        
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 26)
        pdf.drawString(margin_x + 80, height - 60, "Monthly Insights")
        
        pdf.setFont("Helvetica", 11)
        pdf.setFillColor(colors.Color(0.7, 0.75, 0.8))
        pdf.drawString(margin_x + 80, height - 80, f"PSB Performance Dashboard | {month_start.strftime('%B %Y')}")
        
        # Date Pill
        pdf.setFillColor(electric_blue)
        pdf.roundRect(width - 160, height - 75, 120, 24, 12, fill=1, stroke=0)
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(width - 100, height - 68, today.strftime('%d %b, %Y'))

    draw_dashboard_frame()
    y = height - 160

    # High-Impact Summary Cards
    stats = [
        ("Net Profit", _currency(totals['total_processing'] or 0), emerald, "Total PSB Income"),
        ("Gross Sales", _currency(totals['total_amount'] or 0), electric_blue, "Total amount collected"),
        ("Active Cases", str(status['total_records']), amethyst, "Monthly volume"),
        ("Efficiency", f"{(status['completed']/status['total_records']*100 if status['total_records'] > 0 else 0):.1f}%", colors.black, "Success rate"),
    ]

    card_w = (content_width - 30) / 4
    curr_x = margin_x
    for label, val, color, desc in stats:
        # Card Shadow/Border
        pdf.setFillColor(soft_gray)
        pdf.roundRect(curr_x, y - 70, card_w, 80, 10, fill=1, stroke=0)
        pdf.setStrokeColor(border_color)
        pdf.roundRect(curr_x, y - 70, card_w, 80, 10, fill=0, stroke=1)
        
        # Label
        pdf.setFillColor(colors.Color(0.4, 0.45, 0.5))
        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(curr_x + 12, y - 15, label.upper())
        
        # Value
        pdf.setFillColor(color)
        pdf.setFont("Helvetica-Bold", 18)
        pdf.drawString(curr_x + 12, y - 42, val)
        
        # Description
        pdf.setFillColor(colors.Color(0.6, 0.6, 0.6))
        pdf.setFont("Helvetica-Oblique", 7)
        pdf.drawString(curr_x + 12, y - 60, desc)
        
        curr_x += card_w + 10

    y -= 120
    
    # Leaderboard Section
    pdf.setFillColor(dark_slate)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(margin_x, y, "Service Performance Leaderboard")
    
    # Vibrant Section Underline
    pdf.setFillColor(electric_blue)
    pdf.rect(margin_x, y - 6, 40, 3, fill=1, stroke=0)
    y -= 35

    # Modern Header
    pdf.setFillColor(soft_gray)
    pdf.roundRect(margin_x, y - 5, content_width, 28, 6, fill=1, stroke=0)
    pdf.setFillColor(dark_slate)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin_x + 15, y + 2, "RANK / SERVICE DESCRIPTION")
    pdf.drawCentredString(width/2 + 50, y + 2, "VOLUME")
    pdf.drawRightString(width - margin_x - 15, y + 2, "TOTAL REVENUE")
    y -= 32

    rows = (
        monthly_qs.values("service_type")
        .annotate(total=Count("id"), amount=Sum("service_fee"))
        .order_by("-total")
    )
    service_map = dict(ServiceRecord.SERVICE_TYPES)
    for ct in CustomServiceType.objects.filter(organization_id__in=owner_org_ids):
        service_map[ct.key] = ct.label
    
    rank = 1
    for row in rows:
        # Row Divider
        pdf.setStrokeColor(border_color)
        pdf.setLineWidth(0.5)
        pdf.line(margin_x, y - 8, width - margin_x, y - 8)
        
        # Rank Pill
        pdf.setFillColor(colors.Color(0.9, 0.94, 1))
        pdf.roundRect(margin_x + 10, y - 4, 20, 16, 8, fill=1, stroke=0)
        pdf.setFillColor(electric_blue)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(margin_x + 20, y + 1, str(rank))
        
        # Data
        pdf.setFillColor(dark_slate)
        pdf.setFont("Helvetica-Bold", 10)
        name = service_map.get(row["service_type"], row["service_type"])
        pdf.drawString(margin_x + 40, y + 1, name[:45].upper())
        
        pdf.setFont("Helvetica", 10)
        pdf.drawCentredString(width/2 + 50, y + 1, f"{row['total']} records")
        
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawRightString(width - margin_x - 15, y + 1, _currency(row["amount"]))
        
        y -= 28
        rank += 1
        if y < 80:
            pdf.showPage()
            draw_dashboard_frame()
            y = height - 160

    # Final Footer
    pdf.setFillColor(dark_slate)
    pdf.rect(0, 0, width, 25, fill=1, stroke=0)
    pdf.setFont("Helvetica", 8)
    pdf.setFillColor(colors.white)
    pdf.drawCentredString(width/2, 8, "© 2024 RegiManager Intelligence Platform | Secure Transaction Report")

    pdf.save()
    return response
@login_required
def daily_report_pdf(request):
    owner_org_ids = set(
        OrganizationMembership.objects.filter(
            user=request.user, role=OrganizationMembership.Role.OWNER
        ).values_list("organization_id", flat=True)
    )
    if not owner_org_ids:
        deny_access("Owner access required.")

    today = timezone.localdate()
    daily_qs = ServiceRecord.objects.filter(
        organization_id__in=owner_org_ids,
    ).filter(daily_record_q(today))
    totals = daily_qs.aggregate(
        total_amount=Sum("service_fee"),
        total_processing=Sum("processing_fee"),
        total_dmv=Sum("dmv_fee"),
        total_tax=Sum("sales_tax"),
        total_card=Sum("credit_card_fee"),
    )
    status = {
        "completed": daily_qs.filter(status="completed").count(),
        "pending": daily_qs.filter(status="pending").count(),
        "failed": daily_qs.filter(status="failed").count(),
        "total_records": daily_qs.count(),
    }

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="daily-report-{today}.pdf"'
    pdf = canvas.Canvas(response, pagesize=A4)
    width, height = A4
    margin_x = 40
    content_width = width - (margin_x * 2)
    
    # Premium Color Palette (Daily Edition)
    vibrant_amber = colors.Color(1.0, 0.6, 0.0)
    charcoal = colors.Color(0.12, 0.15, 0.18)
    soft_slate = colors.Color(0.96, 0.97, 0.98)
    border_color = colors.Color(0.9, 0.92, 0.94)

    def draw_daily_frame():
        # Vibrant Left Sidebar Accent (Amber for Daily)
        pdf.setFillColor(vibrant_amber)
        pdf.rect(0, 0, 8, height, fill=1, stroke=0)
        
        pdf.setFillColor(colors.white)
        pdf.rect(8, 0, width-8, height, fill=1, stroke=0)
        
        # Header area
        pdf.setFillColor(charcoal)
        pdf.rect(8, height - 120, width-8, 120, fill=1, stroke=0)
        
        org_for_logo = Organization.objects.filter(id__in=owner_org_ids).order_by("id").first()
        
        # Logo Frame (White rounded box)
        pdf.setFillColor(colors.white)
        pdf.roundRect(margin_x, height - 90, 60, 60, 10, fill=1, stroke=0)
        # Center logo in frame
        _draw_org_logo(pdf, org_for_logo, margin_x + 5, height - 35, size=50)
        
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 26)
        pdf.drawString(margin_x + 80, height - 60, "Daily Insights")
        
        pdf.setFont("Helvetica", 11)
        pdf.setFillColor(colors.Color(0.7, 0.7, 0.7))
        pdf.drawString(margin_x + 80, height - 80, f"PSB Activity Audit | {today.strftime('%A, %B %d, %Y')}")
        
        # Status Pill
        pdf.setFillColor(vibrant_amber)
        pdf.roundRect(width - 160, height - 75, 120, 24, 12, fill=1, stroke=0)
        pdf.setFillColor(charcoal)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(width - 100, height - 68, "LIVE LOG")

    draw_daily_frame()
    y = height - 160

    # Summary Statistics Grid
    stats = [
        ("Daily Profit", _currency(totals['total_processing'] or 0), vibrant_amber, "Total PSB Income"),
        ("Gross Collections", _currency(totals['total_amount'] or 0), charcoal, "Total amount collected"),
        ("Transactions", str(status['total_records']), colors.Color(0.3, 0.3, 0.3), "Files processed"),
        ("Pending", str(status['pending']), colors.red, "Needs attention"),
    ]

    card_w = (content_width - 30) / 4
    curr_x = margin_x
    for label, val, color, desc in stats:
        pdf.setFillColor(soft_slate)
        pdf.roundRect(curr_x, y - 70, card_w, 80, 10, fill=1, stroke=0)
        pdf.setStrokeColor(border_color)
        pdf.roundRect(curr_x, y - 70, card_w, 80, 10, fill=0, stroke=1)
        
        pdf.setFillColor(colors.Color(0.4, 0.45, 0.5))
        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(curr_x + 12, y - 15, label.upper())
        
        pdf.setFillColor(color)
        pdf.setFont("Helvetica-Bold", 18)
        pdf.drawString(curr_x + 12, y - 42, val)
        
        pdf.setFillColor(colors.Color(0.6, 0.6, 0.6))
        pdf.setFont("Helvetica-Oblique", 7)
        pdf.drawString(curr_x + 12, y - 60, desc)
        
        curr_x += card_w + 10

    y -= 120
    
    # Daily Volume List
    pdf.setFillColor(charcoal)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(margin_x, y, "Daily Transaction Breakdown")
    pdf.setFillColor(vibrant_amber)
    pdf.rect(margin_x, y - 6, 40, 3, fill=1, stroke=0)
    y -= 35

    # Modern Header
    pdf.setFillColor(soft_slate)
    pdf.roundRect(margin_x, y - 5, content_width, 28, 6, fill=1, stroke=0)
    pdf.setFillColor(charcoal)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin_x + 15, y + 2, "SERVICE TYPE / DESCRIPTION")
    pdf.drawCentredString(width/2 + 50, y + 2, "VOLUME")
    pdf.drawRightString(width - margin_x - 15, y + 2, "COLLECTIONS")
    y -= 32

    rows = (
        daily_qs.values("service_type")
        .annotate(total=Count("id"), amount=Sum("service_fee"))
        .order_by("-total")
    )
    service_map = dict(ServiceRecord.SERVICE_TYPES)
    for ct in CustomServiceType.objects.filter(organization_id__in=owner_org_ids):
        service_map[ct.key] = ct.label
    
    for row in rows:
        pdf.setStrokeColor(border_color)
        pdf.setLineWidth(0.5)
        pdf.line(margin_x, y - 8, width - margin_x, y - 8)
        
        pdf.setFillColor(charcoal)
        pdf.setFont("Helvetica-Bold", 10)
        name = service_map.get(row["service_type"], row["service_type"])
        pdf.drawString(margin_x + 15, y + 1, name.upper())
        
        pdf.setFont("Helvetica", 10)
        pdf.drawCentredString(width/2 + 50, y + 1, str(row['total']))
        
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawRightString(width - margin_x - 15, y + 1, _currency(row["amount"]))
        
        y -= 28
        if y < 80:
            pdf.showPage()
            draw_daily_frame()
            y = height - 160

    # Daily Footer
    pdf.setFillColor(charcoal)
    pdf.rect(0, 0, width, 25, fill=1, stroke=0)
    pdf.setFont("Helvetica", 8)
    pdf.setFillColor(colors.white)
    pdf.drawCentredString(width/2, 8, "Generated by RegiManager Financial System | Daily Audit Summary")

    pdf.save()
    return response


def _draw_receipt_payment_history(pdf, service_record, margin_x):
    """Draw sequential payment rows on the receipt (opening + follow-up payments)."""
    from .service_payments import (
        compute_ledger_rows,
        receipt_outstanding_balance,
        receipt_summary_description,
        total_paid_for_receipt,
    )

    rows = compute_ledger_rows(service_record)
    row_h = 16 if len(rows) > 1 else 14
    header_h = 28
    table_w = 530
    n_rows = max(len(rows), 1)
    table_h = header_h + (n_rows * row_h)

    totals_h = 20
    py = 52 + totals_h + table_h

    pdf.setLineWidth(0.5)
    pdf.setStrokeColorRGB(0.7, 0.7, 0.7)
    pdf.line(margin_x, py + 4, margin_x + table_w, py + 4)
    pdf.setLineWidth(1)
    pdf.setStrokeColorRGB(0, 0, 0)

    pdf.rect(margin_x, py - table_h, table_w, table_h)
    col1 = margin_x + 78
    col2 = margin_x + 228
    col3 = margin_x + 308
    col4 = margin_x + 378
    header_y = py - header_h
    for x in (col1, col2, col3, col4):
        pdf.line(x, py - table_h, x, py)
    pdf.line(margin_x, header_y, margin_x + table_w, header_y)

    pdf.setFont("Helvetica-Bold", 6)
    pdf.drawString(margin_x + 4, py - 12, "PAYMENT HISTORY")
    pdf.setFont("Helvetica", 6)
    pdf.drawString(margin_x + 4, header_y + 6, "Date")
    pdf.drawString(col1 + 4, header_y + 6, "Description")
    pdf.drawString(col2 + 4, header_y + 6, "Total")
    pdf.drawString(col3 + 4, header_y + 6, "Paid")
    pdf.drawString(col4 + 4, header_y + 6, "Outstanding Balance")

    pdf.setFont("Helvetica", 7)
    if rows:
        for idx, row in enumerate(rows):
            row_y = header_y - (idx + 1) * row_h
            pdf.line(margin_x, row_y, margin_x + table_w, row_y)
            when_label = row.payment_date.strftime("%b %d, %Y")
            pdf.drawString(margin_x + 4, row_y + 5, when_label[:14])
            pdf.drawString(col1 + 4, row_y + 5, row.description[:30])
            if row.line_total is not None:
                pdf.drawRightString(col2 + 76, row_y + 5, _currency(row.line_total or Decimal("0")))
            else:
                pdf.drawRightString(col2 + 76, row_y + 5, "—")
            pdf.drawRightString(col3 + 66, row_y + 5, _currency(row.line_paid))
            pdf.drawRightString(margin_x + table_w - 4, row_y + 5, _currency(row.balance_after))
    else:
        row_y = header_y - row_h
        pdf.line(margin_x, row_y, margin_x + table_w, row_y)
        from .psb_receipt_pdf import receipt_local_date

        summary_date = receipt_local_date(service_record)
        summary_total = service_record.service_fee or Decimal("0")
        summary_paid = total_paid_for_receipt(service_record)
        summary_outstanding = receipt_outstanding_balance(service_record)
        pdf.drawString(margin_x + 4, row_y + 5, summary_date.strftime("%b %d, %Y")[:14])
        pdf.drawString(
            col1 + 4,
            row_y + 5,
            receipt_summary_description(service_record)[:30],
        )
        pdf.drawRightString(col2 + 76, row_y + 5, _currency(summary_total))
        pdf.drawRightString(col3 + 66, row_y + 5, _currency(summary_paid))
        pdf.drawRightString(margin_x + table_w - 4, row_y + 5, _currency(summary_outstanding))

    entries = list(service_record.payment_entries.all())
    from .models import ServiceRecordPayment
    total_cc = Decimal("0")
    for e in entries:
        if e.entry_type != ServiceRecordPayment.ENTRY_OPENING:
            total_cc += e.cc_fee or Decimal("0")
    if not entries:
        total_cc = service_record.credit_card_fee or Decimal("0")

    ledger_paid = total_paid_for_receipt(service_record)
    final_outstanding = rows[-1].balance_after if rows else receipt_outstanding_balance(service_record)

    py_totals = 48
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margin_x, py_totals + 4, "Total CC Fees")
    pdf.rect(margin_x + 60, py_totals, 60, 16)
    pdf.drawRightString(margin_x + 116, py_totals + 4, _currency(total_cc))

    pdf.drawString(margin_x + 130, py_totals + 4, "Total Paid")
    pdf.rect(margin_x + 180, py_totals, 70, 16)
    pdf.drawRightString(margin_x + 246, py_totals + 4, _currency(ledger_paid))

    pdf.drawString(margin_x + 260, py_totals + 4, "Outstanding Balance")
    pdf.rect(margin_x + 355, py_totals, 60, 16)
    pdf.drawRightString(margin_x + 411, py_totals + 4, _currency(final_outstanding))


@login_required
def service_receipt_pdf(request, service_id):
    from .psb_receipt_pdf import (
        OFFICIAL_FOOTER_LINES,
        dollars_to_words,
        format_receipt_number_display,
        receipt_date_time_labels,
    )

    service_record = get_object_or_404(
        ServiceRecord.objects.prefetch_related("payment_entries"),
        pk=service_id,
    )
    if not _has_active_org_access(request.user, service_record.organization_id):
        deny_access("You do not have access to this receipt.")

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = (
        f'inline; filename="receipt-{service_record.receipt_number}.pdf"'
    )

    pdf = canvas.Canvas(response, pagesize=letter)
    width, height = letter
    margin_x = 40
    y = height - 50

    receipt_display = format_receipt_number_display(service_record)
    org = service_record.organization

    pdf.setFont("Helvetica-Bold", 16)
    org_name = org.name.upper()
    pdf.drawString(margin_x, y, org_name)
    
    y -= 25
    pdf.setFont("Helvetica-Bold", 10)
    address_parts = [
        (org.address_line or "").strip(),
        ", ".join(p for p in [(org.city or "").strip(), (org.state or "").strip()] if p),
    ]
    address = " ".join(p for p in address_parts if p).strip()
    psbc_license = (org.psbc_license or "").strip()
    psb_email = (org.email or "").strip()
    psb_phone = (org.phone_number or "").strip()

    pdf.drawString(margin_x, y, "PSBC")
    if address:
        pdf.drawString(margin_x + 50, y, address.upper()[:50])
    y -= 12
    pdf.drawString(margin_x, y, f"No. {psbc_license}")
    if len(address.upper()) > 50:
        pdf.drawString(margin_x + 50, y, address.upper()[50:])
    y -= 12
    pdf.setFont("Helvetica", 9)
    if psb_email:
        pdf.drawString(margin_x, y, f"Email: {psb_email}")
        y -= 12
    if psb_phone:
        pdf.drawString(margin_x, y, f"Phone: {psb_phone}")
        y -= 12
    elif not psb_email:
        y -= 6

    y -= 12
    
    def draw_box(x, y_pos, w, h, label, val):
        pdf.setFont("Helvetica", 8)
        pdf.drawString(x, y_pos + 3, label)
        pdf.rect(x, y_pos - h, w, h)
        pdf.setFont("Helvetica", 9)
        pdf.drawString(x + 4, y_pos - h + 5, str(val))
        return x + w

    date_str, time_str = receipt_date_time_labels(service_record)

    x = margin_x
    draw_box(x, y, 80, 16, "Transaction Date", date_str)
    x += 85
    draw_box(x, y, 80, 16, "Time", time_str)
    x += 85
    draw_box(x, y, 80, 16, "Terminal Number", service_record.terminal_number)
    x += 85
    draw_box(x, y, 80, 16, "Receipt number", receipt_display)
    x += 85
    vehicle_number = service_record.vehicle_number
    if not vehicle_number and service_record.vehicle:
        vehicle_number = service_record.vehicle.vehicle_number
    vehicle_number = vehicle_number or ""

    draw_box(x, y, 80, 16, "Vehicle number", vehicle_number)
    x += 85
    draw_box(x, y, 70, 16, "Transaction type", service_record.transaction_type)

    y -= 45
    client_name = service_record.client_name
    if not client_name and service_record.vehicle and service_record.vehicle.client:
        client_name = service_record.vehicle.client.name
    client_name = (client_name or "").upper()
    draw_box(margin_x, y, 380, 16, "Client", client_name)

    y -= 45
    client_address = service_record.client_address
    if not client_address and service_record.vehicle and service_record.vehicle.client:
        client_address = service_record.vehicle.client.full_address
    client_address = (client_address or "").upper()
    draw_box(margin_x, y, 380, 16, "Client Address", client_address)

    y -= 30
    grand_total = service_record.service_fee or Decimal("0")
    sum_words = dollars_to_words(grand_total)
    pdf.setFont("Helvetica", 8.5)
    pdf.drawString(margin_x, y, "The sum of")
    sum_x = margin_x + 62
    sum_w = 300
    pdf.line(sum_x, y - 2, sum_x + sum_w, y - 2)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(sum_x + 4, y, sum_words[:52])
    pdf.setFont("Helvetica-Bold", 8.5)
    pdf.drawRightString(margin_x + 380, y, "Dollars")
    y -= 25
    
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(margin_x, y, "SERVICES PROVIDED")
    pdf.drawString(margin_x + 220, y, "DMV FEE")
    org_first_word = org_name.split()[0][:10] if org_name else "XPRESS"
    pdf.drawString(margin_x + 340, y, f"{org_first_word} FEE")

    y -= 15

    fixed_rows = [
        ("PLATE SURRENDER", "surrender_plates"),
        ("VEHICLE REGISTRATION", "vehicle_registration"),
        ("MOTORCYCLE REGISTRATION", "motorcycle_registration"),
        ("REGISTRATION RENEWAL", "registration_renewal"),
        ("DUPLICATE REGISTRATION", "duplicate_registration"),
        ("DUPLICATE TITLE", "duplicate_title"),
        ("TITLE ONLY", "title_only"),
        ("NEW PLATES", "new_plates"),
        ("PLATE TRANSFER", "transfer_plate"),
    ]

    for label, type_key in fixed_rows:
        pdf.setFont("Helvetica", 9)
        pdf.drawString(margin_x, y - 8, label)
        
        dmv_val = "$ 0.00"
        org_val = "$ 0.00"
        
        if service_record.service_type == type_key:
            dmv_val = _currency(service_record.dmv_fee)
            org_val = _currency(service_record.processing_fee)

        pdf.rect(margin_x + 220, y - 16, 80, 16)
        pdf.drawRightString(margin_x + 296, y - 11, dmv_val)

        pdf.rect(margin_x + 340, y - 16, 80, 16)
        pdf.drawRightString(margin_x + 416, y - 11, org_val)
        
        y -= 25

    pdf.setFont("Helvetica", 9)
    pdf.drawString(margin_x, y - 8, "OTHER")
    pdf.rect(margin_x + 220, y - 16, 80, 16)
    pdf.drawRightString(margin_x + 296, y - 11, _currency(service_record.other_dmv_fee))
    pdf.rect(margin_x + 340, y - 16, 80, 16)
    pdf.drawRightString(margin_x + 416, y - 11, _currency(service_record.other_fees))

    y -= 25

    pdf.setFont("Helvetica", 9)
    pdf.drawString(margin_x, y - 8, "SALES TAX")
    pdf.rect(margin_x + 220, y - 16, 80, 16)
    pdf.drawRightString(margin_x + 296, y - 11, _currency(service_record.dmv_sales_tax))
    pdf.rect(margin_x + 340, y - 16, 80, 16)
    pdf.drawRightString(margin_x + 416, y - 11, _currency(service_record.sales_tax))

    y -= 30

    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(margin_x, y - 8, "SUB TOTAL")
    pdf.rect(margin_x + 220, y - 16, 80, 16)
    pdf.setFont("Helvetica-Bold", 9)
    total_dmv = service_record.dmv_fee + service_record.dmv_sales_tax + service_record.other_dmv_fee
    pdf.drawRightString(margin_x + 296, y - 11, _currency(total_dmv))
    
    pdf.rect(margin_x + 340, y - 16, 80, 16)
    total_psb = service_record.processing_fee + service_record.sales_tax + service_record.other_fees
    pdf.drawRightString(margin_x + 416, y - 11, _currency(total_psb))

    y -= 40
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(margin_x, y - 6, "GRAND TOTAL")
    
    pdf.setLineWidth(1.5)
    pdf.setFillColorRGB(0.92, 0.92, 0.92)
    pdf.rect(margin_x + 220, y - 18, 200, 24, fill=1)
    
    pdf.setFillColorRGB(0, 0, 0)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawCentredString(margin_x + 320, y - 12, _currency(service_record.service_fee))
    
    pdf.setLineWidth(1)

    sig_y = height - 510
    pdf.setStrokeColorRGB(0, 0, 0)
    pdf.line(margin_x + 440, sig_y, margin_x + 550, sig_y)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawCentredString(margin_x + 495, sig_y - 12, "CLIENT SIGNATURE")

    sig_y -= 40
    pdf.setFont("Helvetica", 9)
    agent_name = service_record.handled_by.get_full_name() or service_record.handled_by.username
    pdf.drawString(margin_x + 440, sig_y, f"Agent Name: {agent_name}")

    sig_y -= 40
    try:
        membership = OrganizationMembership.objects.filter(
            organization=service_record.organization, user=service_record.handled_by
        ).first()
        if membership and membership.signature and os.path.exists(membership.signature.path):
            pdf.drawImage(
                membership.signature.path,
                margin_x + 455,
                sig_y + 2,
                width=80,
                height=30,
                mask="auto",
            )
    except Exception:
        pass

    pdf.line(margin_x + 440, sig_y, margin_x + 550, sig_y)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawCentredString(margin_x + 495, sig_y - 12, "AGENT SIGNATURE")

    _draw_receipt_payment_history(pdf, service_record, margin_x)

    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawCentredString(width / 2, 20, OFFICIAL_FOOTER_LINES[0])
    pdf.drawCentredString(width / 2, 10, OFFICIAL_FOOTER_LINES[1])

    pdf.save()
    return response


def logout_view(request):
    logout(request)
    return redirect("login")


from django.views.decorators.clickjacking import xframe_options_exempt

@login_required
@xframe_options_exempt
def generate_dmv_form(request, form_type, service_id):
    """Generate a prefilled official DMV form for a service transaction."""
    service = get_object_or_404(ServiceRecord, id=service_id)
    if not _has_active_org_access(request.user, service.organization_id):
        deny_access("Access denied.")

    org_state = normalize_state_code(service.organization.state)
    if form_type not in get_prefill_slugs_for_state(org_state):
        deny_access("Unsupported DMV form for this PSB state.")

    vehicle = service.vehicle
    if not vehicle and service.vin:
        vehicle = Vehicle.objects.filter(
            vin=service.vin, client__organization_id=service.organization_id
        ).first()
    return _render_prefilled_dmv_pdf(form_type, org_state, service=service, vehicle=vehicle)


@xframe_options_exempt
@login_required
def generate_dmv_form_vehicle(request, form_type, vehicle_id):
    """Generate a prefilled official DMV form directly from a vehicle record."""
    vehicle = get_object_or_404(Vehicle, id=vehicle_id)
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        deny_access("Access denied.")

    org_state = normalize_state_code(vehicle.client.organization.state)
    if form_type not in get_prefill_slugs_for_state(org_state):
        deny_access("Unsupported DMV form for this PSB state.")

    return _render_prefilled_dmv_pdf(form_type, org_state, vehicle=vehicle)


def _fill_dtf802_overlay(can, service, client, vehicle):
    """
    DTF-802 Overlay cleared per user request.
    """
    pass

def _fill_dtf803_overlay(can, service, client, vehicle):
    """
    DTF-803 Overlay cleared per user request.
    """
    pass

def _fill_mv82b_overlay(can, service, client, vehicle):
    """
    Overlay for MV-82B (Boat Registration)
    Note: Most fields are handled via AcroForm for this document.
    """
    pass

def regenerate_mv82_document(service_document):
    from django.core.files.base import ContentFile
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import letter
    from pypdf import PdfReader, PdfWriter
    import io
    import os
    from django.utils import timezone

    service = service_document.service_record
    vehicle = service_document.vehicle or (service.vehicle if service else None)
    client = vehicle.client if vehicle else None
    
    if not vehicle or not client:
        return
        
    prefill = _build_form_prefill_payload(service, client, vehicle)
    current_dir = os.path.dirname(os.path.abspath(__file__))
    template_path = os.path.join(current_dir, "static/core/pdf/mv82_template.pdf")
    if not os.path.exists(template_path):
        return
    
    template_pdf = PdfReader(template_path)
    output = PdfWriter()
    # Keep the official MV-82 fields as the single source of prefilled data.
    output.append(template_pdf)
    fields = _build_acroform_prefill_fields("mv82", prefill)
    if fields:
        for page in output.pages:
            output.update_page_form_field_values(page, fields, auto_regenerate=True)

    final_output = io.BytesIO()
    output.write(final_output)
    final_output.seek(0)
    
    if service_document.file:
        try:
            service_document.file.delete(save=False)
        except Exception:
            pass
        
    doc_name = f"MV82-{vehicle.vin}-{timezone.now().strftime('%Y%m%d')}.pdf"
    service_document.file.save(doc_name, ContentFile(final_output.read()), save=True)

@login_required
@xframe_options_exempt
def intake_mv82_pdf(request, intake_id):
    """
    Allows agents to preview the MV-82 generated from an intake submission
    before it's approved.
    """
    from pypdf import PdfReader, PdfWriter

    intake = get_object_or_404(ClientIntake, id=intake_id)
    if not _has_active_org_access(request.user, intake.organization_id):
        deny_access("Access denied.")

    # Mock objects for prefill
    prefill = {
        "driver_license": intake.driver_license,
        "dob_m": intake.dob.strftime("%m") if intake.dob else "",
        "dob_d": intake.dob.strftime("%d") if intake.dob else "",
        "dob_y": intake.dob.strftime("%Y") if intake.dob else "",
        "street_address": f"{intake.building_no} {intake.street_address}".strip(),
        "city": intake.city,
        "state": intake.state,
        "zip_code": intake.zip_code,
        "name_full": f"{intake.last_name}, {intake.first_name} {intake.middle_name or ''}",
        "year": str(intake.year),
        "make": intake.make,
        "model": intake.model,
        "vin": intake.vin,
        "odometer": intake.odometer_reading,
        "mgw": intake.max_gross_weight,
        "axles": intake.num_axles,
        "owner_name": intake.owner_name,
        "owner_nys_id": intake.owner_nys_id,
        "co_registrant_name": intake.co_registrant_name,
        "co_registrant_nys_id": intake.co_registrant_nys_id,
        "lienholder_name": intake.lienholder_name,
        "lienholder_address": intake.lienholder_address,
        "lien_filing_code": intake.lien_filing_code,
    }

    current_dir = os.path.dirname(os.path.abspath(__file__))
    template_path = os.path.join(current_dir, "static/core/pdf/mv82_template.pdf")
    template_pdf = PdfReader(template_path)
    output = PdfWriter()
    # Use the official form fields once; do not overlay the same values.
    output.append(template_pdf)
    fields = _build_acroform_prefill_fields("mv82", prefill)
    if fields:
        for page in output.pages:
            output.update_page_form_field_values(page, fields, auto_regenerate=True)

    final_output = io.BytesIO()
    output.write(final_output)
    final_output.seek(0)
    response = HttpResponse(final_output.read(), content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="PREVIEW-MV82-{intake.vin}.pdf"'
    return response

@login_required
@xframe_options_exempt
def mv82_form_pdf(request, service_id):
    return generate_dmv_form(request, "mv82", service_id)


@login_required
def mv82_interactive(request, service_id):
    """
    Renders an interactive, editable MV-82 form pre-filled with data.
    Allows agents to check marks and type before final printing.
    """
    service = get_object_or_404(ServiceRecord, pk=service_id)
    if not _has_active_org_access(request.user, service.organization_id):
        deny_access("Access Denied.")
    vehicle = service.vehicle
    if not vehicle and service.vin:
        vehicle = Vehicle.objects.filter(
            vin=service.vin, client__organization_id=service.organization_id
        ).first()
    client = vehicle.client if vehicle else None

    context = {
        "service": service,
        "vehicle": vehicle,
        "client": client,
        "today": timezone.now().date(),
    }
    return render(request, "core/mv82_interactive.html", context)


@login_required
def service_list(request, service_type):
    organizations = _get_user_organizations(request)
    scope_qs = ServiceRecord.objects.filter(organization__in=organizations)

    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True,
        organization__is_active=True,
    )
    owner_org_ids = list(
        memberships.filter(role=OrganizationMembership.Role.OWNER).values_list(
            "organization_id", flat=True
        )
    )
    is_owner = bool(owner_org_ids)

    # Visibility unlocked: Agents can search all records in their PSB
    # if not is_owner:
    #     scope_qs = scope_qs.filter(handled_by=request.user)

    if service_type != "all":
        if service_type == "vehicle_registration":
            scope_qs = scope_qs.filter(service_type__in=["vehicle_registration", "duplicate_registration"])
        elif service_type == "title_only":
            scope_qs = scope_qs.filter(service_type__in=["title_only", "get_title"])
        elif service_type == "transfer_plate":
            scope_qs = scope_qs.filter(service_type__in=["transfer_plate", "new_plates"])
        else:
            scope_qs = scope_qs.filter(service_type=service_type)

    search_query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()
    org_filter = request.GET.get('organization', '').strip()
    agent_filter = request.GET.get('agent', '').strip()
    payment_filter = request.GET.get('payment_method', '').strip()
    source_filter = request.GET.get('source', '').strip()
    referral_filter = request.GET.get('referral', '').strip()
    plate_type_filter = request.GET.get('plate_type', '').strip()
    min_amount = request.GET.get('min_amount', '').strip()
    max_amount = request.GET.get('max_amount', '').strip()
    sort_by = request.GET.get('sort_by', '-created_at').strip() or '-created_at'
    export_type = request.GET.get('export', '').strip().lower()

    if search_query:
        from .client_search import build_client_name_search_q

        scope_qs = apply_text_search(
            scope_qs,
            search_query,
            [
                "client_name",
                "client_identifier",
                "receipt_number",
                "vehicle__client__first_name",
                "vehicle__client__last_name",
                "vehicle__client__business_name",
            ],
            extra_q=build_client_name_search_q(search_query, prefix="vehicle__client__"),
        )

    if status_filter in dict(ServiceRecord.STATUS_CHOICES):
        scope_qs = scope_qs.filter(status=status_filter)

    org_ids = set(organizations.values_list("id", flat=True))
    if org_filter and org_filter.isdigit() and int(org_filter) in org_ids:
        scope_qs = scope_qs.filter(organization_id=int(org_filter))

    accessible_agents = User.objects.filter(
        organization_memberships__organization__in=organizations,
        organization_memberships__is_active=True,
    ).distinct()
    agent_ids = set(accessible_agents.values_list("id", flat=True))
    if agent_filter and agent_filter.isdigit() and int(agent_filter) in agent_ids:
        scope_qs = scope_qs.filter(handled_by_id=int(agent_filter))

    payment_choices = {key for key, _ in ServiceRecord.PAYMENT_METHODS}
    if payment_filter in payment_choices:
        scope_qs = scope_qs.filter(payment_method=payment_filter)

    if source_filter:
        scope_qs = scope_qs.filter(source_filter_q(source_filter))

    accessible_referrals = Referral.objects.filter(
        organization__in=organizations,
        deleted_at__isnull=True,
    ).order_by("name")
    referral_ids = set(accessible_referrals.values_list("id", flat=True))
    if referral_filter and referral_filter.isdigit() and int(referral_filter) in referral_ids:
        scope_qs = scope_qs.filter(referral_id=int(referral_filter))

    plate_type_choices = dict(Vehicle.PLATE_TYPES)
    if plate_type_filter in plate_type_choices:
        scope_qs = scope_qs.filter(vehicle__plate_type=plate_type_filter)
        
    if date_from:
        scope_qs = scope_qs.filter(transaction_date__gte=date_from)
    if date_to:
        scope_qs = scope_qs.filter(transaction_date__lte=date_to)

    try:
        if min_amount:
            scope_qs = scope_qs.filter(service_fee__gte=Decimal(min_amount))
        if max_amount:
            scope_qs = scope_qs.filter(service_fee__lte=Decimal(max_amount))
    except Exception:
        pass

    sort_map = {
        "-created_at": "-transaction_date",
        "created_at": "transaction_date",
        "-service_fee": "-service_fee",
        "service_fee": "service_fee",
        "client_name": "client_name",
        "-status": "-status",
    }
    sort_by = sort_map.get(sort_by, "-created_at")

    records = scope_qs.select_related("organization", "handled_by", "vehicle__client", "referral").order_by(sort_by)

    service_type_map = dict(ServiceRecord.SERVICE_TYPES)
    
    if service_type == "all":
        service_label = "All Services"
    else:
        service_label = service_type_map.get(service_type)
        if not service_label:
            from .models import CustomServiceType
            custom = CustomServiceType.objects.filter(
                organization__in=organizations, key=service_type
            ).first()
            if custom:
                service_label = custom.label
            else:
                service_label = service_type.replace('_', ' ').title()

    if export_type in {"csv", "xlsx"}:
        export_rows = list(records[:MAX_SERVICE_EXPORT_ROWS])
        if export_type == "csv":
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="{service_type}_records.csv"'
            writer = csv.writer(response)
            writer.writerow([
                "Date",
                "Receipt No",
                "PSB",
                "Service Type",
                "Status",
                "Client Name",
                "Phone",
                "Email",
                "Agent",
                "Payment Method",
                "Source",
                "Referral",
                "Amount",
            ])
            for record in export_rows:
                client = record.vehicle.client if record.vehicle and record.vehicle.client else None
                writer.writerow([
                    timezone.localtime(record.created_at).strftime("%Y-%m-%d %H:%M"),
                    record.receipt_number,
                    record.organization.name if record.organization else "",
                    record.service_type_label,
                    record.get_status_display(),
                    client.name if client else (record.client_name or ""),
                    client.phone_number if client else (record.phone_no or ""),
                    client.email if client else (record.email or ""),
                    record.handled_by.get_full_name() or record.handled_by.username,
                    record.get_payment_method_display(),
                    record.source or "",
                    record.referral.name if record.referral else "",
                    f"{record.service_fee or Decimal('0'):.2f}",
                ])
            return response

        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Service Records"
        headers = [
            "Date",
            "Receipt No",
            "PSB",
            "Service Type",
            "Status",
            "Client Name",
            "Phone",
            "Email",
            "Agent",
            "Payment Method",
            "Source",
            "Referral",
            "Amount",
        ]
        sheet.append(headers)
        for record in export_rows:
            client = record.vehicle.client if record.vehicle and record.vehicle.client else None
            sheet.append([
                timezone.localtime(record.created_at).strftime("%Y-%m-%d %H:%M"),
                record.receipt_number,
                record.organization.name if record.organization else "",
                record.service_type_label,
                record.get_status_display(),
                client.name if client else (record.client_name or ""),
                client.phone_number if client else (record.phone_no or ""),
                client.email if client else (record.email or ""),
                record.handled_by.get_full_name() or record.handled_by.username,
                record.get_payment_method_display(),
                record.source or "",
                record.referral.name if record.referral else "",
                float(record.service_fee or Decimal("0")),
            ])

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{service_type}_records.xlsx"'
        return response

    paginator = Paginator(records, 12)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    filtered_query = request.GET.copy()
    filtered_query.pop("page", None)
    filtered_query.pop("export", None)

    # Determine delete-receipt permission for the current user
    can_delete_receipt = is_owner or memberships.filter(
        can_delete_receipt=True
    ).exists()

    from .psb_license import (
        organizations_needing_license_attention,
        psb_license_status,
        sync_organizations_license_alerts,
    )

    # Owner-only on service list as well.
    psb_license_orgs = list(
        organizations.filter(
            id__in=OrganizationMembership.objects.filter(
                user=request.user,
                role=OrganizationMembership.Role.OWNER,
                is_active=True,
            ).values_list("organization_id", flat=True)
        )
    ) if is_owner else []
    try:
        if psb_license_orgs:
            sync_organizations_license_alerts(psb_license_orgs)
    except Exception:
        pass
    psb_license_attention = (
        organizations_needing_license_attention(psb_license_orgs) if is_owner else []
    )
    psb_license_attention_has_expired = any(
        row["status"]["state"] == "expired" for row in psb_license_attention
    )
    psb_license_manage_orgs = [
        {"organization": org, "status": psb_license_status(org)}
        for org in psb_license_orgs
    ]

    return render(
        request,
        "core/service_list.html",
        {
            "page_obj": page_obj,
            "service_label": service_label,
            "service_type": service_type,
            "search_query": search_query,
            "status_filter": status_filter,
            "date_from": date_from,
            "date_to": date_to,
            "org_filter": org_filter,
            "agent_filter": agent_filter,
            "payment_filter": payment_filter,
            "source_filter": source_filter,
            "referral_filter": referral_filter,
            "plate_type_filter": plate_type_filter,
            "min_amount": min_amount,
            "max_amount": max_amount,
            "sort_by": sort_by,
            "status_choices": ServiceRecord.STATUS_CHOICES,
            "payment_choices": ServiceRecord.PAYMENT_METHODS,
            "plate_type_choices": Vehicle.PLATE_TYPES,
            "organizations_for_filter": organizations.order_by("name"),
            "agents_for_filter": accessible_agents.order_by("first_name", "last_name", "username"),
            "referrals_for_filter": accessible_referrals,
            "sources_for_filter": _build_source_choices_for_service_records(organizations),
            "query_string_no_page": filtered_query.urlencode(),
            "is_owner": is_owner,
            "can_delete_receipt": can_delete_receipt,
            "psb_license_attention": psb_license_attention,
            "psb_license_attention_has_expired": psb_license_attention_has_expired,
            "psb_license_manage_orgs": psb_license_manage_orgs,
        }
    )

@login_required
def service_search_ajax(request):
    service_type = request.GET.get('service_type', 'all')
    search_query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    organizations = _get_user_organizations(request)
    scope_qs = ServiceRecord.objects.filter(organization__in=organizations)

    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True,
        organization__is_active=True,
    )
    is_owner = memberships.filter(role=OrganizationMembership.Role.OWNER).exists()

    # Visibility unlocked: Agents can see all records on the transactions page
    # if not is_owner:
    #     scope_qs = scope_qs.filter(handled_by=request.user)

    if service_type != "all":
        scope_qs = scope_qs.filter(service_type=service_type)

    if search_query:
        from .client_search import build_client_name_search_q

        scope_qs = apply_text_search(
            scope_qs,
            search_query,
            [
                "client_name",
                "receipt_number",
                "vehicle__client__first_name",
                "vehicle__client__last_name",
                "vehicle__client__business_name",
            ],
            extra_q=build_client_name_search_q(search_query, prefix="vehicle__client__"),
        )

    if status_filter:
        scope_qs = scope_qs.filter(status=status_filter)
        
    if date_from:
        scope_qs = scope_qs.filter(transaction_date__gte=date_from)
    if date_to:
        scope_qs = scope_qs.filter(transaction_date__lte=date_to)

    records = scope_qs.select_related("handled_by", "vehicle__client").order_by("-transaction_date", "-created_at")[:50]

    from django.template.loader import render_to_string
    html = render_to_string("core/partials/service_table_rows.html", {
        "records": records,
        "service_type": service_type,
        "user": request.user
    })
    
    return JsonResponse({"html": html, "count": records.count()})


@login_required
@require_POST
def upload_document_ajax(request, service_id):
    service_record = get_object_or_404(ServiceRecord, pk=service_id)
    # Verify access
    organizations = _get_user_organizations(request)
    if not organizations.filter(id=service_record.organization_id).exists():
        return JsonResponse({"status": "error", "message": "Access denied"}, status=403)

    if 'file' not in request.FILES or 'document_type' not in request.POST:
        return JsonResponse({"status": "error", "message": "Missing file or document_type"}, status=400)

    file_obj = request.FILES['file']
    doc_type = request.POST['document_type']

    # --- Server-side validation ---
    ALLOWED_MIME_PREFIXES = ('image/',)
    ALLOWED_MIME_EXACT = ('application/pdf',)
    ALLOWED_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tiff', '.pdf')
    MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB

    file_mime = file_obj.content_type or ''
    file_ext = os.path.splitext(file_obj.name)[1].lower()
    is_allowed_mime = any(file_mime.startswith(p) for p in ALLOWED_MIME_PREFIXES) or file_mime in ALLOWED_MIME_EXACT
    is_allowed_ext = file_ext in ALLOWED_EXTENSIONS
    if not (is_allowed_mime or is_allowed_ext):
        return JsonResponse({"status": "error", "message": "Only images (JPG, PNG, etc.) and PDF files are accepted."}, status=400)

    if file_obj.size > MAX_UPLOAD_BYTES:
        size_mb = round(file_obj.size / (1024 * 1024), 1)
        return JsonResponse({"status": "error", "message": f"File too large ({size_mb} MB). Maximum allowed size is 50 MB."}, status=400)

    valid_types = [t[0] for t in ServiceDocument.DOCUMENT_TYPES]
    if doc_type not in valid_types:
        return JsonResponse({"status": "error", "message": "Invalid document type"}, status=400)

    custom_name = request.POST.get('custom_name', '').strip()

    try:
        doc = ServiceDocument.objects.create(
            service_record=service_record,
            vehicle=service_record.vehicle, # Automatically link to vehicle too
            document_type=doc_type,
            custom_name=custom_name,
            file=file_obj
        )
        return JsonResponse({
            "status": "success", 
            "message": "File uploaded successfully",
            "document_id": doc.id,
            "document_type": doc.document_type
        })
    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


@login_required
@require_POST
def upload_document_ajax_vehicle(request, vehicle_id):
    vehicle = get_object_or_404(Vehicle.all_objects, pk=vehicle_id)
    # Verify access
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        return JsonResponse({"status": "error", "message": "Access denied"}, status=403)

    if 'file' not in request.FILES or 'document_type' not in request.POST:
        return JsonResponse({"status": "error", "message": "Missing file or document_type"}, status=400)

    file_obj = request.FILES['file']
    doc_type = request.POST['document_type']

    # --- Server-side validation ---
    ALLOWED_MIME_PREFIXES = ('image/',)
    ALLOWED_MIME_EXACT = ('application/pdf',)
    ALLOWED_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tiff', '.pdf')
    MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB

    file_mime = file_obj.content_type or ''
    file_ext = os.path.splitext(file_obj.name)[1].lower()
    is_allowed_mime = any(file_mime.startswith(p) for p in ALLOWED_MIME_PREFIXES) or file_mime in ALLOWED_MIME_EXACT
    is_allowed_ext = file_ext in ALLOWED_EXTENSIONS
    if not (is_allowed_mime or is_allowed_ext):
        return JsonResponse({"status": "error", "message": "Only images (JPG, PNG, etc.) and PDF files are accepted."}, status=400)

    if file_obj.size > MAX_UPLOAD_BYTES:
        size_mb = round(file_obj.size / (1024 * 1024), 1)
        return JsonResponse({"status": "error", "message": f"File too large ({size_mb} MB). Maximum allowed size is 50 MB."}, status=400)

    valid_types = [t[0] for t in ServiceDocument.DOCUMENT_TYPES]
    if doc_type not in valid_types:
        return JsonResponse({"status": "error", "message": "Invalid document type"}, status=400)

    custom_name = request.POST.get('custom_name', '').strip()

    try:
        doc = ServiceDocument.objects.create(
            vehicle=vehicle,
            document_type=doc_type,
            custom_name=custom_name,
            file=file_obj
        )
        return JsonResponse({
            "status": "success", 
            "message": "File uploaded successfully",
            "document_id": doc.id,
            "document_type": doc.document_type
        })
    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=500)



@login_required
@require_POST
def update_agent_role(request):
    membership_id = request.POST.get("membership_id")
    new_role = request.POST.get("role")
    from .role_permissions import ASSIGNABLE_ROLES, apply_role_permission_pack, normalize_role
    
    new_role = normalize_role(new_role)
    if new_role not in ASSIGNABLE_ROLES:
        return JsonResponse({"status": "error", "message": "Invalid role"})

    try:
        membership = OrganizationMembership.objects.get(id=membership_id)
        # Verify request.user is owner of this org
        is_owner = _has_active_owner_access(request.user, membership.organization_id)
        
        if not is_owner:
            return JsonResponse({"status": "error", "message": "Unauthorized"})
            
        # Prevent demoting the last owner
        if new_role != OrganizationMembership.Role.OWNER and membership.role == OrganizationMembership.Role.OWNER:
            owner_count = OrganizationMembership.objects.filter(
                organization=membership.organization,
                role=OrganizationMembership.Role.OWNER
            ).count()
            if owner_count <= 1:
                return JsonResponse({"status": "error", "message": "Cannot demote the last owner of the PSB."})

        membership.role = new_role
        apply_role_permission_pack(membership, save=True)
        return JsonResponse({"status": "success", "role": membership.role})
    except OrganizationMembership.DoesNotExist:
        return JsonResponse({"status": "error", "message": "Membership not found"})

@login_required
def update_agent_permissions(request):
    if request.method == "POST":
        membership_id = request.POST.get("membership_id")
        
        membership = get_object_or_404(OrganizationMembership, id=membership_id)
        
        is_owner = _has_active_owner_access(request.user, membership.organization_id)
        
        if not is_owner:
            return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)
            
        if membership.role == OrganizationMembership.Role.OWNER:
            return JsonResponse({"status": "error", "message": "Cannot modify owner permissions."}, status=400)
            
        field = request.POST.get("field")
        value = request.POST.get("value") == "true"
        
        if field == "can_view_reports":
            membership.can_view_reports = value
        elif field == "can_view_net_profit":
            membership.can_view_net_profit = value
        elif field == "can_manage_referrals":
            membership.can_manage_referrals = value
        elif field == "can_trigger_automation":
            membership.can_trigger_automation = value
        elif field == "can_view_banking":
            membership.can_view_banking = value
        elif field == "can_manage_news":
            membership.can_manage_news = value
        elif field == "can_manage_knowledge_hub":
            membership.can_manage_knowledge_hub = value
        elif field == "can_deal_with_motorclub":
            membership.can_deal_with_motorclub = value
        elif field == "can_deal_with_defense_driving":
            membership.can_deal_with_defense_driving = value
        elif field == "can_manage_staff":
            membership.can_manage_staff = value
        elif field == "can_manage_documents":
            membership.can_manage_documents = value
        elif field == "can_manage_email_marketing":
            membership.can_manage_email_marketing = value
        elif field == "can_issue_refund":
            membership.can_issue_refund = value
        elif field == "can_delete_receipt":
            membership.can_delete_receipt = value
        elif field == "can_delete_vehicle":
            membership.can_delete_vehicle = value
        membership.save()
        
        return JsonResponse({"status": "success"})
    return JsonResponse({"status": "error"}, status=400)


@login_required
def get_documents(request, service_id):
    service_record = get_object_or_404(ServiceRecord, id=service_id)

    if not _has_active_org_access(request.user, service_record.organization_id):
        return JsonResponse({"status": "error", "message": "Permission denied"}, status=403)
    is_owner = _has_active_owner_access(request.user, service_record.organization_id)
    if not is_owner and service_record.handled_by != request.user:
        return JsonResponse({"status": "error", "message": "Permission denied"}, status=403)

    from django.db.models import Q
    # Show docs for this specific service, OR any doc linked to this client's vehicles
    doc_filter = Q(service_record=service_record)
    if service_record.vehicle_id:
        doc_filter |= Q(vehicle__client=service_record.vehicle.client) | Q(
            service_record__vehicle__client=service_record.vehicle.client
        )
    documents = ServiceDocument.objects.filter(doc_filter).distinct()
    doc_map = dict(ServiceDocument.DOCUMENT_TYPES)
    
    docs_data = [
        {
            "id": doc.id,
            "type": doc.document_type,
            "type_label": doc.display_name,
            "url": request.build_absolute_uri(doc.file.url) if doc.file else ""
        }
        for doc in documents
    ]
    
    return JsonResponse({
        "status": "success",
        "documents": docs_data
    })


@login_required
def get_documents_vehicle(request, vehicle_id):
    vehicle = get_object_or_404(Vehicle.all_objects, id=vehicle_id)
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        return JsonResponse({"status": "error", "message": "Permission denied"}, status=403)
        
    from django.db.models import Q
    # Get all docs belonging to the owner of this vehicle
    documents = ServiceDocument.objects.filter(
        Q(vehicle__client=vehicle.client) | 
        Q(service_record__vehicle__client=vehicle.client)
    ).distinct()
    
    docs_data = [
        {
            "id": doc.id,
            "type": doc.document_type,
            "type_label": doc.display_name,
            "url": request.build_absolute_uri(doc.file.url) if doc.file else "",
            "uploaded_at": doc.uploaded_at.strftime("%b %d, %Y %H:%M") if doc.uploaded_at else ""
        }
        for doc in documents
    ]
    
    return JsonResponse({
        "status": "success",
        "documents": docs_data
    })



@login_required
@require_POST
def add_custom_service(request):
    organization_id = request.POST.get("organization_id")
    label = request.POST.get("label", "").strip()
    
    if not label or not organization_id:
        return JsonResponse({"status": "error", "message": "Missing fields"}, status=400)
        
    organization = get_object_or_404(Organization, id=organization_id)
    
    is_owner = _has_active_owner_access(request.user, organization.id)
    
    if not is_owner:
        return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)
        
    import re
    key = re.sub(r'[^a-zA-Z0-9]', '_', label.lower())
    
    try:
        CustomServiceType.objects.create(
            organization=organization,
            key=key,
            label=label
        )
        return JsonResponse({"status": "success"})
    except Exception as e:
        return JsonResponse({"status": "error", "message": "Service type already exists or error occurred."}, status=400)


@login_required
def all_service_types(request):
    organizations = _get_user_organizations(request)
    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        organization__in=organizations
    ).select_related("organization")
    
    scope_qs = ServiceRecord.objects.filter(organization__in=organizations)
    
    owner_org_ids = list(
        memberships.filter(role=OrganizationMembership.Role.OWNER).values_list("organization_id", flat=True)
    )
    is_owner = bool(owner_org_ids)
    
    # Visibility unlocked: Agents can see org-wide reports
    # if not is_owner:
    #     scope_qs = scope_qs.filter(handled_by=request.user)

    today = timezone.localdate()
    month_start = today.replace(day=1)
    year_start = today.replace(month=1, day=1)

    service_cards = build_service_cards(scope_qs, organizations, today, month_start, year_start)

    return render(
        request,
        "core/all_service_types.html",
        {
            "service_cards": service_cards,
            "is_owner": is_owner,
            "organizations": organizations,
        }
    )

@login_required
def all_agents_directory(request):
    from .agent_audit import (
        AUDIT_PERIODS,
        audit_query,
        audit_totals,
        filter_agent_services,
        filter_and_sort_team,
        resolve_audit_window,
    )
    from .role_permissions import is_insurance_agent_role, role_label, normalize_role

    organizations = _get_user_organizations(request).filter(memberships__role=OrganizationMembership.Role.OWNER)
    owner_org_ids = list(organizations.values_list("id", flat=True))
    if not owner_org_ids:
        deny_access("Owner access required.")

    window = resolve_audit_window(request.GET)
    agents = (
        OrganizationMembership.objects.filter(organization_id__in=owner_org_ids, is_active=True)
        .exclude(user=request.user)
        .select_related("user", "organization")
        .order_by("user__first_name", "user__last_name", "user__username")
    )
    query = (request.GET.get("q") or "").strip()
    if query:
        agents = apply_text_search(
            agents,
            query,
            ["user__username", "user__first_name", "user__last_name", "user__email"],
        )

    role_filter = (request.GET.get("role") or "").strip().lower()
    activity_filter = (request.GET.get("activity") or "").strip().lower()
    sort_filter = (request.GET.get("sort") or "-revenue").strip()

    agent_data = []
    for agent in agents:
        user = agent.user
        name = user.get_full_name() or user.username
        parts = [part[:1] for part in name.split() if part][:2]

        if is_insurance_agent_role(agent):
            from .models import InsurancePolicy
            from .agent_audit import (
                filter_insurance_policies_audit,
                insurance_audit_totals,
                insurance_audit_query,
                resolve_insurance_audit_window,
            )
            ins_window = resolve_insurance_audit_window(request.GET)
            ins_policies = InsurancePolicy.objects.filter(
                organization=agent.organization,
                added_by=agent.user,
            )
            ins_totals = insurance_audit_totals(filter_insurance_policies_audit(ins_policies, ins_window))
            agent_data.append({
                "membership": agent,
                "is_insurance": True,
                "name": name,
                "initials": "".join(parts).upper() or "?",
                "role_label": role_label(normalize_role(agent.role)),
                "total_records": ins_totals["total"],
                "total_revenue": ins_totals["premium"],
                "failed": ins_totals["inactive"] + ins_totals["pending"],
                "error_rate": ins_totals["conversion_rate"],
                "audit_href": f"{reverse('agent-profile', args=[agent.id])}?tab=insurance&{insurance_audit_query(ins_window)}",
            })
        else:
            records = ServiceRecord.objects.filter(
                organization=agent.organization,
                handled_by=agent.user,
                deleted_at__isnull=True,
            )
            totals = audit_totals(filter_agent_services(records, window))
            agent_data.append({
                "membership": agent,
                "is_insurance": False,
                "name": name,
                "initials": "".join(parts).upper() or "?",
                "role_label": role_label(normalize_role(agent.role)),
                "total_records": totals["total"],
                "total_revenue": totals["fees"],
                "failed": totals["failed"],
                "error_rate": totals["error_rate"],
                "audit_href": f"{reverse('agent-profile', args=[agent.id])}?tab=audit&{audit_query(window)}",
            })

    # Team wide aggregate metrics in this window
    team_total_members = len(agent_data)
    team_total_records = sum(d["total_records"] for d in agent_data)
    team_total_revenue = sum(d["total_revenue"] for d in agent_data)
    team_total_failed = sum(d["failed"] for d in agent_data)
    team_active_count = sum(1 for d in agent_data if d["total_records"] > 0)

    # Filter and sort team
    filtered_agent_data = filter_and_sort_team(
        agent_data,
        role=role_filter,
        activity=activity_filter,
        sort=sort_filter,
    )

    role_choices = [
        ("agent", "Agent"),
        ("insurance_agent", "Insurance Agent"),
        ("manager", "Manager"),
        ("accountant", "Accountant"),
    ]
    activity_choices = [
        ("", "All Activity"),
        ("active", "Active with Services"),
        ("has_errors", "Has Issues / Failed"),
        ("inactive", "Zero Activity"),
    ]
    sort_choices = [
        ("-revenue", "Highest Collected"),
        ("revenue", "Lowest Collected"),
        ("-records", "Most Services"),
        ("records", "Fewest Services"),
        ("-failed", "Most Issues / Failed"),
        ("name", "Name (A–Z)"),
    ]

    # Preserve current filter params for pagination/navigation
    preserved_params = request.GET.copy()
    if "offset" in preserved_params:
        preserved_params.pop("offset")

    prev_params = preserved_params.copy()
    prev_params["offset"] = window["offset"] - 1
    next_params = preserved_params.copy()
    next_params["offset"] = window["offset"] + 1

    return render(
        request,
        "core/all_agents.html",
        {
            "agent_data": filtered_agent_data,
            "raw_agent_count": team_total_members,
            "team_total_records": team_total_records,
            "team_total_revenue": team_total_revenue,
            "team_total_failed": team_total_failed,
            "team_active_count": team_active_count,
            "audit_window": window,
            "audit_periods": AUDIT_PERIODS,
            "directory_query": query,
            "role_filter": role_filter,
            "activity_filter": activity_filter,
            "sort_filter": sort_filter,
            "role_choices": role_choices,
            "activity_choices": activity_choices,
            "sort_choices": sort_choices,
            "prev_href": f"?{prev_params.urlencode()}" if window["can_step"] else "",
            "next_href": f"?{next_params.urlencode()}" if window["can_step"] else "",
        },
    )


@login_required
def agent_profile(request, membership_id):
    """Unified agent/manager/accountant profile: workboard + day audit + service audit."""
    from .agent_portal_forms import AgentTaskAssignForm
    from .agent_portal_services import (
        agent_workboard_payload,
        can_create_personal_tasks,
        current_work_date,
        monthly_attendance_for_membership,
        owner_can_review_agent,
        portal_now,
        save_agent_attendance_session_record,
        staff_day_audit_trail,
    )
    from .role_permissions import is_insurance_agent_role, normalize_role, role_label

    membership = get_object_or_404(
        OrganizationMembership.objects.select_related("organization", "user"),
        id=membership_id,
    )
    viewer = OrganizationMembership.objects.filter(
        user=request.user,
        organization=membership.organization,
        is_active=True,
    ).first()
    is_self = viewer is not None and viewer.id == membership.id
    if (
        not owner_can_review_agent(viewer, membership)
        and not is_self
        and not request.user.is_superuser
    ):
        deny_access("Owner or manager access required.")

    tab = (request.GET.get("tab") or "overview").strip()
    if tab not in {"overview", "workboard", "day", "audit", "insurance", "attendance"}:
        tab = "overview"

    # Monthly attendance calculation
    att_year_raw = (request.GET.get("attendance_year") or request.GET.get("att_year") or "").strip()
    att_month_raw = (request.GET.get("attendance_month") or request.GET.get("att_month") or "").strip()
    att_year = int(att_year_raw) if att_year_raw.isdigit() else None
    att_month = int(att_month_raw) if att_month_raw.isdigit() else None
    monthly_attendance = monthly_attendance_for_membership(
        membership,
        year=att_year,
        month=att_month,
    )

    activity_date_raw = (request.GET.get("activity_date") or "").strip()
    activity_date = current_work_date(portal_now())
    if activity_date_raw:
        try:
            activity_date = timezone.datetime.strptime(activity_date_raw, "%Y-%m-%d").date()
        except ValueError:
            pass
    day_audit = staff_day_audit_trail(
        membership.user,
        membership.organization,
        work_date=activity_date,
    )

    from .agent_audit import (
        AUDIT_PERIODS,
        audit_query,
        audit_totals,
        audit_workbook,
        filter_agent_services,
        resolve_audit_window,
        service_breakdown,
    )

    audit_params = request.GET.copy()
    if audit_params.get("period") == "day" and not audit_params.get("offset"):
        audit_params["period"] = "custom"
        audit_params["start_date"] = activity_date.isoformat()
        audit_params["end_date"] = activity_date.isoformat()
    window = resolve_audit_window(audit_params)
    records_qs = filter_agent_services(
        ServiceRecord.objects.filter(
            organization=membership.organization,
            handled_by=membership.user,
            deleted_at__isnull=True,
        ),
        window,
    )
    if request.GET.get("export") == "xlsx":
        agent_name = membership.user.get_full_name() or membership.user.username
        sort_col = window.get("sort") or "-transaction_date"
        payload = audit_workbook(
            records_qs.order_by(sort_col, "-created_at")[:5000],
            agent_name=agent_name,
            window=window,
        )
        slug = (membership.user.username or "agent").replace(" ", "-")
        response = HttpResponse(
            payload,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = (
            f'attachment; filename="{slug}-service-audit.xlsx"'
        )
        return response

    totals = audit_totals(records_qs)
    total_records = totals["total"]
    error_rate = totals["error_rate"]
    total_profit = totals["profit"]
    start_date = window["start"]
    end_date = window["end"]
    period = window["period"]
    
    badges = []
    if error_rate > 10:
        badges.append({"label": "Needs Improvement", "type": "danger", "icon": "!"})
    elif total_records > 50 and error_rate < 2:
        badges.append({"label": "Top Performer", "type": "success", "icon": "*"})
    if total_profit > 1000:
        badges.append({"label": "High Earner", "type": "warning", "icon": "$"})

    instructions = None
    if error_rate > 10:
        instructions = (
            "High error rate detected. Review recent failed transactions and "
            "verify document checks before submission."
        )
    elif total_records == 0:
        instructions = "No service activity in this period."

    breakdown = service_breakdown(records_qs, membership.organization)

    # Collect available service types for the filter dropdown
    from .models import CustomServiceType
    avail_service_types = list(ServiceRecord.SERVICE_TYPES)
    custom_types = CustomServiceType.objects.filter(organization=membership.organization).values_list("key", "label")
    avail_service_types.extend(custom_types)

    from .agent_audit import build_active_audit_chips
    active_chips = build_active_audit_chips(
        window,
        avail_service_types=avail_service_types,
        payment_methods=ServiceRecord.PAYMENT_METHODS,
        tab=tab,
        activity_date=activity_date.isoformat(),
    )
    active_filters_count = len(active_chips)

    sort_field = window.get("sort") or "-transaction_date"
    page_obj = Paginator(
        records_qs.order_by(sort_field, "-created_at"), 25
    ).get_page(request.GET.get("page"))
    kept = audit_query(window, tab=tab, activity_date=activity_date.isoformat())
    audit_filters = audit_query(window)

    workboard = agent_workboard_payload(membership)
    can_assign = (not is_self and owner_can_review_agent(viewer, membership)) or (
        is_self and can_create_personal_tasks(membership)
    )
    assign_form = None
    if can_assign:
        assign_form = AgentTaskAssignForm(
            organization=membership.organization,
            fixed_assignee=membership,
            allow_staff=True,
        )
    show_insurance = is_insurance_agent_role(membership)
    is_insurance_agent = (normalize_role(membership.role) == OrganizationMembership.Role.INSURANCE_AGENT) or show_insurance

    if is_insurance_agent and tab == "audit":
        tab = "insurance"

    from .models import InsurancePolicy, InsuranceCompany
    from .agent_audit import (
        INSURANCE_AUDIT_PERIODS,
        resolve_insurance_audit_window,
        filter_insurance_policies_audit,
        insurance_audit_totals,
        insurance_audit_query,
        build_active_insurance_audit_chips,
    )

    ins_window = resolve_insurance_audit_window(request.GET)
    all_agent_policies = InsurancePolicy.objects.filter(
        organization=membership.organization,
        added_by=membership.user,
    ).select_related("client", "insurance_company")

    filtered_policies_qs = filter_insurance_policies_audit(all_agent_policies, ins_window)
    ins_totals = insurance_audit_totals(filtered_policies_qs)

    ins_sort_field = ins_window.get("sort") or "-bound_date"
    if ins_sort_field == "-bound_date":
        ins_ordering = ("-bound_date", "-created_at")
    elif ins_sort_field == "bound_date":
        ins_ordering = ("bound_date", "created_at")
    elif ins_sort_field == "-premium":
        ins_ordering = ("-premium", "-bound_date")
    elif ins_sort_field == "premium":
        ins_ordering = ("premium", "-bound_date")
    elif ins_sort_field == "-broker_fee":
        ins_ordering = ("-broker_fee", "-bound_date")
    elif ins_sort_field == "policy_number":
        ins_ordering = ("policy_number", "-bound_date")
    else:
        ins_ordering = ("-bound_date", "-created_at")

    ins_page_obj = Paginator(
        filtered_policies_qs.order_by(*ins_ordering), 20
    ).get_page(request.GET.get("ins_page") or request.GET.get("page"))

    ins_type_options = list(InsurancePolicy.INSURANCE_TYPE_CHOICES)
    ins_company_options = list(
        InsuranceCompany.objects.filter(organization=membership.organization).values_list("id", "name")
    )

    active_ins_chips = build_active_insurance_audit_chips(
        ins_window,
        type_options=ins_type_options,
        company_options=ins_company_options,
        tab="insurance" if tab == "insurance" else tab,
        activity_date=activity_date.isoformat(),
    )
    ins_active_filters_count = len(active_ins_chips)
    ins_kept = insurance_audit_query(ins_window, tab=tab, activity_date=activity_date.isoformat())
    ins_filters = insurance_audit_query(ins_window)
    ins_prev_href = f"?{insurance_audit_query(ins_window, tab=tab, activity_date=activity_date.isoformat(), offset=ins_window['offset'] - 1)}" if ins_window["can_step"] else ""
    ins_next_href = f"?{insurance_audit_query(ins_window, tab=tab, activity_date=activity_date.isoformat(), offset=ins_window['offset'] + 1)}" if ins_window["can_step"] else ""

    if is_insurance_agent:
        total_records = ins_totals["total"]
        total_profit = ins_totals["broker_fees"]
        error_rate = 100 - ins_totals["conversion_rate"] if ins_totals["total"] else 0
        badges = []
        if ins_totals["conversion_rate"] >= 50 and ins_totals["total"] >= 5:
            badges.append({"label": "Top Closer", "type": "success", "icon": "⭐"})
        elif ins_totals["conversion_rate"] < 15 and ins_totals["total"] >= 10:
            badges.append({"label": "Low Conversion", "type": "danger", "icon": "⚠️"})
        if ins_totals["premium"] >= 10000:
            badges.append({"label": "High Producer", "type": "warning", "icon": "💰"})
        elif ins_totals["total"] >= 20:
            badges.append({"label": "High Volume", "type": "info", "icon": "⚡"})

    role_key = normalize_role(membership.role)

    insurance_url = ""
    if show_insurance:
        insurance_url = (
            reverse("insurance-agent-detail", args=[membership.user_id])
            + "?from_profile=1"
        )

    return render(
        request,
        "core/agent_profile.html",
        {
        "agent_membership": membership,
            "viewer": viewer,
            "is_self_profile": is_self,
            "tab": tab,
            "role_label": role_label(role_key),
            "show_insurance": show_insurance,
            "is_insurance_agent": is_insurance_agent,
            "insurance_url": insurance_url,
            "ins_window": ins_window,
            "ins_periods": INSURANCE_AUDIT_PERIODS,
            "ins_totals": ins_totals,
            "ins_page_obj": ins_page_obj,
            "ins_type_options": ins_type_options,
            "ins_company_options": ins_company_options,
            "active_ins_chips": active_ins_chips,
            "ins_active_filters_count": ins_active_filters_count,
            "ins_kept": ins_kept,
            "ins_filters": ins_filters,
            "ins_prev_href": ins_prev_href,
            "ins_next_href": ins_next_href,
            "portal_workboard": workboard,
            "assign_form": assign_form,
            "can_owner_assign_tasks": can_assign,
            "can_manage_attendance": (request.user.is_superuser or (viewer is not None and viewer.role in {OrganizationMembership.Role.OWNER, OrganizationMembership.Role.MANAGER}) or can_assign),
            "activity_date": activity_date,
            "day_audit": day_audit,
            "period": period,
            "start_date": start_date.isoformat() if start_date else "",
            "end_date": end_date.isoformat() if end_date else "",
            "audit_window": window,
            "audit_periods": AUDIT_PERIODS,
            "audit_totals": totals,
            "service_breakdown": breakdown,
            "status_choices": ServiceRecord.STATUS_CHOICES,
            "payment_methods": ServiceRecord.PAYMENT_METHODS,
            "avail_service_types": avail_service_types,
            "active_chips": active_chips,
            "active_filters_count": active_filters_count,
            "audit_kept": kept,
            "audit_filters": audit_filters,
            "prev_href": f"?{audit_query(window, tab=tab, activity_date=activity_date.isoformat(), offset=window['offset'] - 1)}" if window["can_step"] else "",
            "next_href": f"?{audit_query(window, tab=tab, activity_date=activity_date.isoformat(), offset=window['offset'] + 1)}" if window["can_step"] else "",
            "monthly_attendance": monthly_attendance,
            "export_href": f"?{audit_query(window, tab='audit', activity_date=activity_date.isoformat(), export='xlsx')}",
        "total_records": total_records,
        "error_rate": error_rate,
        "total_profit": total_profit,
        "badges": badges,
        "instructions": instructions,
        "page_obj": page_obj,
        },
    )


@login_required
@require_POST
def save_agent_attendance_session(request, membership_id):
    """Owner/manager action to manually record or adjust an agent attendance session."""
    from .agent_portal_services import save_agent_attendance_session_record, owner_can_review_agent
    from .policies import redirect_back

    membership = get_object_or_404(
        OrganizationMembership.objects.select_related("organization", "user"),
        id=membership_id,
    )
    viewer = OrganizationMembership.objects.filter(
        user=request.user,
        organization=membership.organization,
        is_active=True,
    ).first()

    is_authorized = (
        request.user.is_superuser
        or (
            viewer is not None
            and viewer.role in {OrganizationMembership.Role.OWNER, OrganizationMembership.Role.MANAGER}
        )
        or owner_can_review_agent(viewer, membership)
    )
    if not is_authorized:
        deny_access("Owner or manager access required.")

    work_date_str = (request.POST.get("work_date") or "").strip()
    opened_time = (request.POST.get("opened_time") or "").strip()
    closed_time = (request.POST.get("closed_time") or "").strip()

    try:
        w_date = timezone.datetime.strptime(work_date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        messages.error(request, "Invalid work date.")
        return redirect(f"{reverse('agent-profile', args=[membership.id])}?tab=attendance")

    save_agent_attendance_session_record(
        membership,
        work_date=w_date,
        opened_time_str=opened_time or None,
        closed_time_str=closed_time if "closed_time" in request.POST else None,
        actor=request.user,
    )
    messages.success(request, f"Attendance session for {w_date.strftime('%b %d, %Y')} saved.")
    fallback = f"{reverse('agent-profile', args=[membership.id])}?tab=attendance&attendance_year={w_date.year}&attendance_month={w_date.month}"
    return redirect_back(request, fallback)



@login_required
@require_POST
def save_agent_day_off(request, membership_id):
    """Owner/manager action to record or delete a day off for an agent."""
    from .agent_portal_models import AgentDayOff
    from .agent_portal_services import owner_can_review_agent
    from .policies import redirect_back

    membership = get_object_or_404(
        OrganizationMembership.objects.select_related("organization", "user"),
        id=membership_id,
    )
    viewer = OrganizationMembership.objects.filter(
        user=request.user,
        organization=membership.organization,
        is_active=True,
    ).first()

    is_authorized = (
        request.user.is_superuser
        or (
            viewer is not None
            and viewer.role in {OrganizationMembership.Role.OWNER, OrganizationMembership.Role.MANAGER}
        )
        or owner_can_review_agent(viewer, membership)
    )
    if not is_authorized:
        deny_access("Owner or manager access required.")

    action = request.POST.get("action", "save")
    date_str = (request.POST.get("day_off_date") or "").strip()
    try:
        day_off_date = timezone.datetime.strptime(date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        messages.error(request, "Invalid date.")
        return redirect(f"{reverse('agent-profile', args=[membership.id])}?tab=attendance")

    if action == "delete":
        AgentDayOff.objects.filter(membership=membership, day_off_date=day_off_date).delete()
        messages.success(request, f"Day off for {day_off_date.strftime('%b %d, %Y')} removed.")
    else:
        reason = request.POST.get("reason", "weekly_off")
        note = (request.POST.get("note") or "").strip()[:300]
        AgentDayOff.objects.update_or_create(
            membership=membership,
            day_off_date=day_off_date,
            defaults={
                "organization": membership.organization,
                "reason": reason,
                "note": note,
                "created_by": request.user,
            },
        )
        messages.success(request, f"Day off recorded for {day_off_date.strftime('%b %d, %Y')}.")

    fallback = (
        f"{reverse('agent-profile', args=[membership.id])}"
        f"?tab=attendance&attendance_year={day_off_date.year}&attendance_month={day_off_date.month}"
    )
    return redirect_back(request, fallback)


@login_required
def agent_audit_view(request, membership_id):
    """Legacy URL — redirect into the unified agent profile."""
    qs = request.GET.copy()
    qs["tab"] = qs.get("tab") or "audit"
    return redirect(f"{reverse('agent-profile', args=[membership_id])}?{qs.urlencode()}")


@login_required
def audit_log_list(request):
    organizations = _get_user_organizations(request)
    scope_qs = ServiceAuditLog.objects.filter(organization__in=organizations).select_related(
        "actor", "organization", "service_record"
    )

    memberships = OrganizationMembership.objects.filter(user=request.user, organization__in=organizations)
    owner_org_ids = list(
        memberships.filter(role=OrganizationMembership.Role.OWNER).values_list(
            "organization_id", flat=True
        )
    )
    is_owner = bool(owner_org_ids)

    if not is_owner:
        deny_access("Owner access required to view global audit logs.")

    search_query = request.GET.get('q', '').strip()
    action_filter = request.GET.get('action', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    if search_query:
        scope_qs = apply_text_search(
            scope_qs,
            search_query,
            ["actor__username", "actor__first_name", "actor__last_name", "service_record__receipt_number", "details"],
        )
        
    if action_filter:
        scope_qs = scope_qs.filter(action=action_filter)

    if date_from:
        try:
            df = timezone.datetime.strptime(date_from, "%Y-%m-%d").date()
            scope_qs = scope_qs.filter(created_at__date__gte=df)
        except ValueError:
            pass

    if date_to:
        try:
            dt = timezone.datetime.strptime(date_to, "%Y-%m-%d").date()
            scope_qs = scope_qs.filter(created_at__date__lte=dt)
        except ValueError:
            pass

    logs = scope_qs.order_by("-created_at")
    paginator = Paginator(logs, 12)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "core/all_audit_logs.html",
        {
            "page_obj": page_obj,
        }
    )

@login_required
def all_referrals(request):
    organizations = _get_user_organizations(request)
    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        organization__in=organizations
    ).select_related("organization")
    
    if not memberships.exists():
        return redirect("home")

    owner_org_ids = list(
        memberships.filter(role=OrganizationMembership.Role.OWNER).values_list(
            "organization_id", flat=True
        )
    )
    is_owner = bool(owner_org_ids)
    user_can_manage_referrals = any(
        m.can_manage_referrals or m.role == OrganizationMembership.Role.MANAGER
        for m in memberships
    )

    if not is_owner and not user_can_manage_referrals:
        deny_access("You do not have permission to manage referral entities.")

    organizations = [m.organization for m in memberships]
    
    if request.method == "POST":
        category = request.POST.get("category", "referral")
        name = request.POST.get("name")
        email = request.POST.get("email")
        phone = request.POST.get("phone")
        website = request.POST.get("website")
        address = request.POST.get("address")
        is_partner = request.POST.get("is_partner") == "on"
        
        if name:
            Referral.objects.create(
                organization=organizations[0],
                category=category,
                name=name,
                email=email,
                phone_no=phone,
                website=website,
                address=address,
                is_partner=is_partner
            )
            messages.success(request, f"Referral entity '{name}' registered successfully.")
            return redirect("all-referrals")

    primary_org = organizations[0]
    referrals_qs = Referral.objects.filter(organization__in=organizations).order_by("name")

    category_options = _referral_category_options_for_org(primary_org)

    paginator = Paginator(referrals_qs, ALL_REFERRALS_PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get("page"))
    referrals = attach_referral_list_metrics(page_obj.object_list)
    for ref in referrals:
        ref.display_category = _referral_category_label(ref.organization, ref.category)

    return render(
        request,
        "core/all_referrals.html",
        {
            "referrals": referrals,
            "page_obj": page_obj,
            "is_owner": is_owner,
            "category_options": category_options,
            "primary_org": primary_org,
        }
    )

@login_required
@require_POST
def toggle_referral_partner(request):
    referral_id = request.POST.get("referral_id")
    is_partner = request.POST.get("is_partner") == "true"
    
    memberships = request.user.organization_memberships.select_related("organization").filter(
        is_active=True,
        organization__is_active=True,
    )
    is_owner = memberships.filter(role=OrganizationMembership.Role.OWNER).exists()
    user_can_manage_referrals = any(
        m.can_manage_referrals or m.role == OrganizationMembership.Role.MANAGER
        for m in memberships
    )

    if not is_owner and not user_can_manage_referrals:
        return JsonResponse({"status": "error", "message": "Permission denied"}, status=403)

    organizations = [m.organization for m in memberships]
    referral = get_object_or_404(Referral, id=referral_id, organization__in=organizations)
    
    referral.is_partner = is_partner
    referral.save()
    
    return JsonResponse({"status": "success", "is_partner": referral.is_partner})

@login_required
def referral_profile(request, referral_id):
    memberships = request.user.organization_memberships.select_related("organization").filter(
        is_active=True,
        organization__is_active=True,
    )
    if not memberships.exists():
        return redirect("home")

    is_owner = memberships.filter(role=OrganizationMembership.Role.OWNER).exists()
    user_can_manage_referrals = any(
        m.can_manage_referrals or m.role == OrganizationMembership.Role.MANAGER
        for m in memberships
    )

    if not is_owner and not user_can_manage_referrals:
        deny_access("You do not have permission to view referral profiles.")
    can_edit_referral_fee = is_owner or any(
        m.role == OrganizationMembership.Role.MANAGER for m in memberships
    )

    organizations = [m.organization for m in memberships]
    referral = get_object_or_404(Referral, id=referral_id, organization__in=organizations)

    if request.method == "POST":
        if "upload_referral_document" in request.POST:
            from pathlib import Path
            from .models import ReferralDocument

            uploaded = request.FILES.get("document")
            title = request.POST.get("document_title", "").strip()[:200]
            allowed_extensions = {
                ".pdf", ".png", ".jpg", ".jpeg", ".webp",
                ".doc", ".docx", ".xls", ".xlsx", ".csv",
            }
            max_upload_bytes = 20 * 1024 * 1024

            if not uploaded:
                messages.error(request, "Please select a document to upload.")
            elif uploaded.size > max_upload_bytes:
                messages.error(request, "Document must be 20 MB or smaller.")
            elif Path(uploaded.name).suffix.lower() not in allowed_extensions:
                messages.error(
                    request,
                    "Unsupported file type. Upload a PDF, image, Word, Excel, or CSV file.",
                )
            else:
                ReferralDocument.objects.create(
                    referral=referral,
                    title=title,
                    document=uploaded,
                    uploaded_by=request.user,
                )
                messages.success(request, "Partner document uploaded successfully.")
            return redirect("referral-profile", referral_id=referral.id)

        if "update_referral_fee" in request.POST:
            if not can_edit_referral_fee:
                messages.error(request, "You do not have permission to change referral fees.")
                return redirect("referral-profile", referral_id=referral.id)

            fee_str = request.POST.get("referral_fee", "0").strip()
            try:
                new_fee = Decimal(fee_str)
            except Exception:
                new_fee = Decimal("-1")
            if new_fee < 0:
                messages.error(request, "Referral fee cannot be negative.")
                return redirect("referral-profile", referral_id=referral.id)

            referral.referral_fee = new_fee
            referral.save(update_fields=["referral_fee"])
            from .referral_profit import apply_referral_fee_to_records

            updated = apply_referral_fee_to_records(referral)
            messages.success(
                request,
                f"Referral fee set to ${new_fee:.2f}. "
                f"Updated profit split on {updated} service record(s).",
            )
            return redirect("referral-profile", referral_id=referral.id)

        if "mark_paid" in request.POST:
            record_id = request.POST.get("record_id")
            payment_amount_str = request.POST.get("payment_amount", "0")
            from .service_payments import log_balance_payment, normalize_payment_method
            payment_method = normalize_payment_method(request.POST.get("payment_method"))
            record = get_object_or_404(ServiceRecord, id=record_id, referral=referral)
            
            try:
                payment_amount = Decimal(payment_amount_str)
            except Exception:
                payment_amount = Decimal("0")

            if payment_amount <= Decimal("0"):
                messages.error(request, "Payment amount must be greater than zero.")
                return redirect("referral-profile", referral_id=referral.id)
            if payment_amount > record.referral_balance:
                messages.error(
                    request,
                    f"Payment amount (${payment_amount:.2f}) exceeds the outstanding balance "
                    f"(${record.referral_balance:.2f}).",
                )
                return redirect("referral-profile", referral_id=referral.id)
                
            log_balance_payment(
                record,
                payment_amount,
                payment_method,
                payment_date=request.POST.get("payment_date"),
                recorded_by=request.user,
                notes="Payment via referral profile",
            )
            record.paid_amount = (record.paid_amount or Decimal("0")) + payment_amount
            record.save()
            
            # Create payment log
            ReferralPayment.objects.create(
                referral=referral,
                amount=payment_amount,
                notes=f"Payment for specific invoice: {record.client_name} ({record.receipt_number})",
            )
            
            messages.success(request, f"Payment of ${payment_amount:.2f} applied to invoice for {record.client_name}.")
            return redirect("referral-profile", referral_id=referral.id)
            
        elif "log_bulk_payment" in request.POST:
            payment_amount_str = request.POST.get("bulk_payment_amount", "0")
            notes = request.POST.get("payment_notes", "")
            from .service_payments import log_balance_payment, normalize_payment_method
            payment_method = normalize_payment_method(request.POST.get("payment_method"))
            try:
                payment_amount = Decimal(payment_amount_str)
            except Exception:
                payment_amount = Decimal("0")
                
            if payment_amount > 0:
                # Create payment log
                ReferralPayment.objects.create(
                    referral=referral,
                    amount=payment_amount,
                    notes=notes
                )
                
                # Apply to oldest unpaid records
                remaining = payment_amount
                unpaid_records = ServiceRecord.objects.filter(referral=referral, referral_balance__gt=0).order_by("created_at")
                
                for rec in unpaid_records:
                    if remaining <= 0:
                        break
                    if rec.referral_balance <= remaining:
                        payment_applied = rec.referral_balance
                        remaining -= payment_applied
                    else:
                        payment_applied = remaining
                        remaining = Decimal("0")
                    
                    log_balance_payment(
                        rec,
                        payment_applied,
                        payment_method,
                        payment_date=request.POST.get("payment_date"),
                        recorded_by=request.user,
                        notes=notes or "Bulk referral payment",
                    )
                    rec.paid_amount = (rec.paid_amount or Decimal("0")) + payment_applied
                    rec.save()
                
                # If still remaining, apply to initial_balance
                if remaining > 0:
                    if referral.initial_balance <= remaining:
                        remaining -= referral.initial_balance
                        referral.initial_balance = Decimal("0")
                    else:
                        referral.initial_balance -= remaining
                        remaining = Decimal("0")
                    referral.save()
                
                messages.success(request, f"Bulk payment of ${payment_amount:.2f} applied to outstanding invoices.")
            return redirect("referral-profile", referral_id=referral.id)

    from .referral_profit import (
        effective_commission_for_record,
        profit_totals_for_records,
        records_for_referral,
    )

    records = records_for_referral(referral).select_related(
        "vehicle__client"
    ).order_by("-transaction_date", "-created_at")

    outstanding_balance = records.filter(is_referral_paid=False).aggregate(
        total=Sum('referral_balance')
    )['total'] or Decimal('0')
    outstanding_balance += referral.initial_balance
    
    total_revenue = records.aggregate(total=Sum('service_fee'))['total'] or Decimal('0')

    profit_totals = profit_totals_for_records(records)

    records_page = Paginator(records, REFERRAL_PROFILE_PAGE_SIZE).get_page(request.GET.get("page"))
    record_rows = []
    for record in records_page:
        commission = effective_commission_for_record(record)
        proc = record.processing_fee or Decimal("0")
        record_rows.append({
            "record": record,
            "referral_commission": commission,
            "net_profit": proc - commission,
        })
    
    # Analytics — volume by transaction_date (fallback created_at date)
    from django.db.models.functions import Coalesce, TruncDate

    thirty_days_ago = timezone.localdate() - timezone.timedelta(days=30)
    monthly_volume = (
        records.annotate(
            effective_date=Coalesce("transaction_date", TruncDate("created_at"))
        )
        .filter(effective_date__gte=thirty_days_ago)
        .count()
    )    
    # Service distribution
    service_distribution = list(records.values('service_type').annotate(count=Count('id')).order_by('-count')[:5])
    service_map = dict(ServiceRecord.SERVICE_TYPES)
    for item in service_distribution:
        item['label'] = service_map.get(item['service_type'], item['service_type'])
        
    chart_labels = [item['label'] for item in service_distribution]
    chart_data = [item['count'] for item in service_distribution]
    
    # Payment Ledger
    payments = ReferralPayment.objects.filter(referral=referral).order_by("-payment_date", "-created_at")
    documents = referral.documents.select_related("uploaded_by").all()

    return render(
        request,
        "core/referral_profile.html",
        {
            "referral": referral,
            "records": records,
            "records_page": records_page,
            "record_rows": record_rows,
            "outstanding_balance": outstanding_balance,
            "total_revenue": total_revenue,
            "gross_processing": profit_totals["gross_processing"],
            "referral_earnings": profit_totals["referral_earnings"],
            "net_psb_profit": profit_totals["net_psb_profit"],
            "monthly_volume": monthly_volume,
            "chart_labels": json.dumps(chart_labels),
            "chart_data": json.dumps(chart_data),
            "payments": payments,
            "documents": documents,
            "is_owner": is_owner,
            "can_edit_referral_fee": can_edit_referral_fee,
        }
    )






@login_required
@require_POST
def delete_referral_document(request, document_id):
    from .models import ReferralDocument

    memberships = request.user.organization_memberships.filter(
        is_active=True,
        organization__is_active=True,
    )
    organizations = [membership.organization for membership in memberships]
    can_manage = (
        memberships.filter(role=OrganizationMembership.Role.OWNER).exists()
        or any(
            membership.can_manage_referrals
            or membership.role == OrganizationMembership.Role.MANAGER
            for membership in memberships
        )
    )
    if not can_manage:
        deny_access("You do not have permission to manage partner documents.")

    document = get_object_or_404(
        ReferralDocument,
        id=document_id,
        referral__organization__in=organizations,
    )
    referral_id = document.referral_id
    if document.document:
        document.document.delete(save=False)
    document.delete()
    messages.success(request, "Partner document deleted.")
    return redirect("referral-profile", referral_id=referral_id)


@login_required
@require_POST
def run_automation_scan(request):
    memberships = OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True,
        organization__is_active=True,
    )
    can_trigger = any(m.can_trigger_automation for m in memberships)
    
    if not can_trigger:
        messages.error(request, 'You do not have permission to trigger the automation scan.')
        return redirect('dashboard')
        
    from .tasks import check_registration_reminders
    check_registration_reminders.delay()
    messages.success(request, 'Automation scan started. Check the Recent Automations log for details.')
    return redirect('dashboard')

@login_required
def all_automation_logs(request):
    logs = AutomationLog.objects.filter(
        organization__in=_get_user_organizations(request)
    ).select_related('client', 'vehicle', 'organization').order_by('-timestamp').distinct()
    
    paginator = Paginator(logs, 12)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    return render(request, 'core/all_automation_logs.html', {'page_obj': page_obj})

@login_required
def upcoming_expirations_view(request):
    organizations = _get_user_organizations(request)
    today = timezone.now().date()
    forty_five_days_later = today + timezone.timedelta(days=45)
    
    upcoming_expirations = Vehicle.objects.filter(
        client__organization__in=organizations,
        registration_expiration_date__isnull=False,
        registration_expiration_date__lte=forty_five_days_later
    ).select_related('client').order_by('registration_expiration_date')
    
    paginator = Paginator(upcoming_expirations, 12)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    return render(request, 'core/upcoming_expirations.html', {
        'page_obj': page_obj,
        'today': today,
    })
@login_required
@require_POST
def bulk_send_reminders(request):
    from .tasks import process_vehicle_reminder
    
    try:
        data = json.loads(request.body)
        vehicle_ids = data.get('vehicle_ids', [])
    except Exception:
        return JsonResponse({"status": "error", "message": "Invalid request data."}, status=400)

    if not vehicle_ids:
        return JsonResponse({"status": "error", "message": "No vehicles selected."}, status=400)

    count = 0
    today = timezone.now().date()
    
    for v_id in vehicle_ids:
        try:
            vehicle = Vehicle.objects.get(id=v_id)
            # Permission check per vehicle
            if _has_active_org_access(request.user, vehicle.client.organization_id):
                days_left = (vehicle.registration_expiration_date - today).days
                
                if days_left <= 0: log_type = "expired_warning"
                elif days_left <= 15: log_type = "reminder_15"
                elif days_left <= 30: log_type = "reminder_30"
                else: log_type = "reminder_45"
                
                process_vehicle_reminder(vehicle.id, days_left, log_type, force_sync=True)
                count += 1
        except Exception:
            continue
            
    return JsonResponse({"status": "success", "count": count})


@login_required
@require_POST
def send_manual_reminder(request, vehicle_id):
    from .tasks import process_vehicle_reminder
    vehicle = get_object_or_404(Vehicle.all_objects, id=vehicle_id)
    
    # Check permission
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        messages.error(request, "You do not have permission to send reminders for this client.")
        return redirect('dashboard')

    today = timezone.now().date()
    days_left = (vehicle.registration_expiration_date - today).days
    
    # Determine log type based on proximity
    if days_left <= 0:
        log_type = "expired_warning"
    elif days_left <= 15:
        log_type = "reminder_15"
    elif days_left <= 30:
        log_type = "reminder_30"
    else:
        log_type = "reminder_45"
        
    try:
        process_vehicle_reminder(vehicle.id, days_left, log_type, force_sync=True)
        messages.success(request, f"Registration reminder successfully sent to {vehicle.client.name}.")
    except Exception as e:
        messages.error(request, f"Failed to send email: {str(e)}")
    
    return redirect(safe_redirect_target(request, fallback="upcoming-expirations"))

@require_POST
def ocr_dl_ajax(request):
    if not _check_ocr_auth(request):
        return JsonResponse({"status": "error", "message": "Unauthorized"}, status=401)
    import re
    data = {}
    barcode_str = request.POST.get('barcode_data', '')
    
    if barcode_str:
        # AAMVA PDF417 Parser (Simplistic implementation)
        mapping = {
            "DAQ": "driver_license",
            "DCS": "last_name",
            "DAC": "first_name",
            "DAD": "middle_name",
            "DBB": "dob",
            "DBC": "gender",
            "DAG": "street_address",
            "DAI": "city",
            "DAJ": "state",
            "DAK": "zip_code",
        }
        
        def normalize_gender(val):
            v = (val or "").strip().upper()
            if v.startswith("1") or v.startswith("M"):
                return "male"
            if v.startswith("2") or v.startswith("F"):
                return "female"
            if v.startswith("3") or v.startswith("X") or v.startswith("O"):
                return "other"
            return ""

        # Look for the DL subfile start
        dl_start = barcode_str.find("DL")
        if dl_start != -1:
            content = barcode_str[dl_start:]
            for key, field in mapping.items():
                # Find key and then look for the next key or end of line
                # Standard fields are usually 3 chars followed by value
                match = re.search(f"{key}(.*?)(?=[A-Z]{{3}}|\n|\r|$)", content)
                if match:
                    val = match.group(1).strip()
                    if field == "dob":
                        # Convert MMDDYYYY to YYYY-MM-DD
                        if len(val) == 8:
                            data[field] = f"{val[4:8]}-{val[0:2]}-{val[2:4]}"
                        else:
                            data[field] = val
                    elif field == "gender":
                        g = normalize_gender(val)
                        if g:
                            data[field] = g
                    else:
                        data[field] = val
                        
    elif 'file' in request.FILES:
        try:
            validate_ocr_upload(request.FILES['file'])
        except ValidationError as exc:
            return JsonResponse({"status": "error", "message": str(exc)}, status=400)
        success, text = _perform_ocr(request.FILES['file'])
        if not success:
            return JsonResponse({"status": "error", "message": f"OCR failed: {text}"})
        
        # Advanced parser for New York State and standard DLs
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        
        # 1. Driver License
        dl_match = re.search(r'\b(?:ID\s*|\w\s+)?(\d{3}\s?\d{3}\s?\d{3})\b', text)
        if dl_match:
            data['driver_license'] = dl_match.group(1).replace(' ', '')
        
        # 2. DOB (Notice raw text has 'ров 01/03/2002' instead of DOB)
        dob_match = re.search(r'(\d{2}/\d{2}/\d{4})', text)
        if dob_match:
            try:
                parts = dob_match.group(1).split('/')
                # Check if it's MM/DD/YYYY
                if int(parts[0]) <= 12:
                    data['dob'] = f"{parts[2]}-{parts[0]}-{parts[1]}"
            except: pass
                    
        # 3. Use City, State, Zip as the Anchor for Address and Names
        csz_index = -1
        for i, line in enumerate(lines):
            csz_match = re.search(r'^(.+?)[,\s]+([A-Za-z]{2})\s+(\d{5}(?:-\d{4})?)', line)
            if csz_match:
                csz_index = i
                data['city'] = csz_match.group(1).strip()
                data['state'] = csz_match.group(2).strip().upper()
                data['zip_code'] = csz_match.group(3).strip()
                
                if data['state'] == 'NY':
                    city_upper = data['city'].upper()
                    zip_start = data['zip_code'][:3]
                    if city_upper == 'YONKERS' or zip_start in ('105', '106', '107', '108'):
                        data['county'] = 'Westchester'
                    elif zip_start in ('100', '101', '102'):
                        data['county'] = 'New York'
                    elif zip_start == '103':
                        data['county'] = 'Richmond'
                    elif zip_start == '104':
                        data['county'] = 'Bronx'
                    elif zip_start in ('110', '114', '111', '113', '116'):
                        data['county'] = 'Queens'
                    elif zip_start == '112':
                        data['county'] = 'Kings'
                break

        if csz_index != -1:
            # Index - 1: Street Address
            if csz_index - 1 >= 0:
                addr_line1 = lines[csz_index - 1]
                bno_match = re.search(r'^(\d+)\s+(.+)$', addr_line1)
                if bno_match:
                    data['building_no'] = bno_match.group(1)
                    rest_of_street = bno_match.group(2)
                    apt_match = re.search(r'(?i)\s+(APT|#|UNIT|STE|SUITE|APARTMENT)\s+(.+)$', rest_of_street)
                    if apt_match:
                        data['street_address'] = rest_of_street[:apt_match.start()].strip()
                        data['apartment'] = f"{apt_match.group(1).upper()} {apt_match.group(2).strip()}"
                    else:
                        data['street_address'] = rest_of_street
                else:
                    data['street_address'] = addr_line1

            # Index - 2: First Name, Middle Name
            if csz_index - 2 >= 0:
                name_line = lines[csz_index - 2]
                names = [n.strip() for n in name_line.replace('FIRST', '').replace('NAME', '').split(',')]
                if len(names) == 1 and ' ' in names[0]:
                    names = names[0].split(' ', 1)
                if len(names) > 0 and names[0]:
                    data['first_name'] = names[0].strip()
                if len(names) > 1:
                    data['middle_name'] = names[1].strip()

            # Index - 3: Last Name
            if csz_index - 3 >= 0:
                data['last_name'] = lines[csz_index - 3].replace('LAST', '').replace('NAME', '').strip()

        # 3. Fallbacks if strict parsing missed
        if 'driver_license' not in data:
            dl_match = re.search(r'\b(?:ID\s*)?(\d{3}\s?\d{3}\s?\d{3})\b', text)
            if dl_match:
                data['driver_license'] = dl_match.group(1).replace(' ', '')
                
        if 'dob' not in data:
            dob_match = re.search(r'(\d{2}/\d{2}/\d{4})', text)
            if dob_match:
                parts = dob_match.group(1).split('/')
                data['dob'] = f"{parts[2]}-{parts[0]}-{parts[1]}"
        
        if not data:
            data = {"status_msg": "Text extracted but could not be parsed automatically. Please fill manually.", "raw_text": text[:100]}

    
    return JsonResponse({"status": "success", "data": data})


@require_POST
def ocr_vehicle_title_ajax(request):
    """
    Title/barcode scan parser for vehicle autofill.
    Works with handheld scanner text payload OR image file upload via OCR.space.
    """
    if not _check_ocr_auth(request):
        return JsonResponse({"status": "error", "message": "Unauthorized"}, status=401)
        
    import re
    data = {}

    raw = (request.POST.get("scan_data") or "").strip().upper()

    if 'file' in request.FILES:
        try:
            validate_ocr_upload(request.FILES['file'])
        except ValidationError as exc:
            return JsonResponse({"status": "error", "message": str(exc)}, status=400)
        success, text = _perform_ocr(request.FILES['file'])
        if not success:
            return JsonResponse({"status": "error", "message": f"OCR failed: {text}"})
        raw = text.upper()

    if not raw:
        return JsonResponse({"status": "error", "message": "Missing scan data or image."}, status=400)

    # 1. VIN (17 chars) - Handle OCR misreading 1 as L
    vin_match = re.search(r"\b([1A-HJ-NPR-Z0-9]{17}|[L][A-HJ-NPR-Z0-9]{16})\b", raw)
    if vin_match:
        vin = vin_match.group(1)
        if vin.startswith('L'): # Common OCR error for NY titles
             vin = '1' + vin[1:]
        data["vin"] = vin

    # 2. Year (4 digits)
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", raw)
    if year_match:
        data["year"] = year_match.group(1)

    # 3. Make (Common NY Abbreviations)
    makes_map = {
        "CHEVR": "CHEVROLET", "TOYOT": "TOYOTA", "HONDA": "HONDA", "FORD": "FORD", 
        "NISSA": "NISSAN", "BMW": "BMW", "MERCE": "MERCEDES-BENZ", "VOLKS": "VOLKSWAGEN",
        "DODGE": "DODGE", "GMC": "GMC", "LEXUS": "LEXUS", "MAZDA": "MAZDA", 
        "SUBAR": "SUBARU", "HYUND": "HYUNDAI", "KIA": "KIA", "JEEP": "JEEP",
        "CHRYSL": "CHRYSLER", "ACURA": "ACURA", "INFIN": "INFINITI", "AUDI": "AUDI",
        "CADIL": "CADILLAC", "BUICK": "BUICK", "RAM": "RAM", "LINCO": "LINCOLN"
    }
    for code, full in makes_map.items():
        if code in raw:
            data["make"] = full
            break

    # 4. Color (2 chars)
    color_map = {
        "GY": "GRAY", "WH": "WHITE", "BK": "BLACK", "BL": "BLUE", "RD": "RED", 
        "SL": "SILVER", "BR": "BROWN", "GR": "GREEN", "OR": "ORANGE", "YW": "YELLOW", 
        "PR": "PURPLE", "TN": "TAN", "GD": "GOLD", "MR": "MAROON"
    }
    # Look for the color code, usually near 'COLOR' or on its own line
    color_match = re.search(r"\b(GY|WH|BK|BL|RD|SL|BR|GR|OR|YW|PR|TN|GD|MR)\b", raw)
    if color_match:
        data["color"] = color_map.get(color_match.group(1))

    # 5. Cylinders
    cyl_match = re.search(r"(?:CYL|PROP)\.?\s*(\d+)", raw)
    if not cyl_match: # Fallback: search for single digit near the word CYL
        cyl_match = re.search(r"CYL[\s\S]{1,20}?\b(\d)\b", raw)
    if cyl_match:
        data["cylinders"] = cyl_match.group(1)

    # 6. Weight (Usually 4 digits, near WT)
    weight_match = re.search(r"(?:WT|LGTH)\.?\s*(\d{3,5})", raw)
    if not weight_match:
        # Fallback: look for 4 digits that are NOT the year
        all_nums = re.findall(r"\b(\d{4})\b", raw)
        for num in all_nums:
            if num != data.get("year"):
                data["weight"] = num
                break
    else:
        data["weight"] = weight_match.group(1)

    # 7. Fuel
    fuel_match = re.search(r"\b(GAS|DSL|HYB|ELE|G)\b", raw)
    if fuel_match:
        f_val = fuel_match.group(1)
        data["fuel_type"] = "GAS" if f_val in ("GAS", "G") else f_val

    # 8. Document No
    doc_match = re.search(r"(?:DOCUMENT|DOC)\.?\s*NO\.?\s*(\d{7,10}[A-Z]?)", raw)
    if doc_match:
        data["document_no"] = doc_match.group(1)

    # 9. Odometer Reading
    odo_match = re.search(r"ODOMETER\s*READING:?\s*(\d+)", raw)
    if odo_match:
        data["odometer_reading"] = odo_match.group(1)

    # 10. Owner Name & Address (Brilliant Contextual Parsing)
    # NY Titles put Name and Address under 'Name and Address of Owner(s)'
    if "NAME AND ADDRESS" in raw:
        # Split text into lines to find the block
        lines = [l.strip() for l in raw.split('\n') if l.strip()]
        for i, line in enumerate(lines):
            if "OWNER(S)" in line or "NAME AND ADDRESS" in line:
                # The next 3 lines are usually Name, Street, City/Zip
                if i + 3 < len(lines):
                    name_line = lines[i+1]
                    street_line = lines[i+2]
                    city_zip_line = lines[i+3]
                    
                    # Parse Name (LAST, FIRST, MIDDLE)
                    if ',' in name_line:
                        parts = [p.strip() for p in name_line.split(',')]
                        data["last_name"] = parts[0]
                        if len(parts) > 1: data["first_name"] = parts[1]
                        if len(parts) > 2: data["middle_name"] = parts[2]
                    
                    # Parse Street (Building No + Street Name)
                    street_parts = street_line.split(' ', 1)
                    if len(street_parts) > 1 and street_parts[0].isdigit():
                        data["building_no"] = street_parts[0]
                        data["street_address"] = street_parts[1]
                    else:
                        data["street_address"] = street_line

                    # Parse City, State, Zip
                    cz_match = re.search(r"^(.*?)\s+(NY|NJ|CT)\s+(\d{5})", city_zip_line)
                    if cz_match:
                        data["city"] = cz_match.group(1)
                        data["state"] = cz_match.group(2)
                        data["zip_code"] = cz_match.group(3)

    # 11. Model (Heuristic Improvement)
    if not data.get("model"):
        model_match = re.search(r"\b(SLV|SUV|PICK|4DSD|2DSD|SUBN|TRAC|VAN|SDN|WAG|CONV)\b", raw)
        if model_match:
            data["model"] = model_match.group(1)

    if 'file' in request.FILES and not data:
        data = {"status_msg": "Image processed but no clear vehicle data found. Please fill manually.", "raw_text": raw[:100]}

    return JsonResponse({"status": "success", "data": data})
            
def _finance_crm_xlsx_response(records):
    """Excel of the Transaction CRM rows the current filters already selected."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Transactions"
    headers = [
        "Transaction Date",
        "Receipt No",
        "PSB",
        "Service Type",
        "Client",
        "Phone",
        "Status",
        "Agent",
        "Payment Method",
        "Source",
        "Referral",
        "Plate Type",
        "DMV Fee",
        "Other DMV",
        "DMV Tax",
        "Processing",
        "Other PSB",
        "Sales Tax",
        "CC Fee",
        "Total",
    ]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)

    plate_labels = dict(Vehicle.PLATE_TYPES)
    money_start = headers.index("DMV Fee") + 1
    for record in records:
        vehicle = record.vehicle if record.vehicle_id else None
        client = vehicle.client if vehicle and vehicle.client_id else None
        agent = record.handled_by
        tx_date = record.transaction_date
        sheet.append([
            tx_date.isoformat() if tx_date else "",
            record.receipt_number or "",
            record.organization.name if record.organization_id else "",
            record.service_type_label,
            client.name if client else (record.client_name or ""),
            (client.phone_number if client and client.phone_number else "") or (record.phone_no or ""),
            record.get_status_display(),
            (agent.get_full_name() or agent.username) if agent else "",
            record.get_payment_method_display() if record.payment_method else "",
            record.source or "",
            record.referral.name if record.referral_id else "",
            plate_labels.get(vehicle.plate_type, vehicle.plate_type or "") if vehicle else "",
            float(record.dmv_fee or 0),
            float(record.other_dmv_fee or 0),
            float(record.dmv_sales_tax or 0),
            float(record.processing_fee or 0),
            float(record.other_fees or 0),
            float(record.sales_tax or 0),
            float(record.credit_card_fee or 0),
            float(record.service_fee or 0),
        ])

    for row in sheet.iter_rows(min_row=2, min_col=money_start, max_col=len(headers)):
        for cell in row:
            cell.number_format = "#,##0.00"

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="finance-transactions.xlsx"'
    return response


@login_required
def finance_hub(request):
    """
    Brilliant Financial & BI Hub for PSB Analytics.
    """
    if not _can_access_finance_hub(request.user):
        messages.error(
            request,
            "Finance & BI access is disabled for your account. Ask an owner to enable it from Agent permissions.",
        )
        return redirect("dashboard")

    organizations = _get_user_organizations(request).filter(
        Q(memberships__role=OrganizationMembership.Role.OWNER) | Q(memberships__can_view_reports=True)
    ).distinct()
    records = ServiceRecord.objects.filter(organization__in=organizations).select_related(
        "organization",
        "handled_by",
    )

    org_filter = request.GET.get("organization", "").strip()
    status_filter = request.GET.get("status", "").strip()
    service_filter = request.GET.get("service_type", "").strip()
    agent_filter = request.GET.get("agent", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    compare_a = request.GET.get("compare_a", "").strip()
    compare_b = request.GET.get("compare_b", "").strip()
    compare_mode = request.GET.get("compare_mode", "month").strip().lower()
    hub_tab = request.GET.get("tab", "analytics").strip().lower()
    if hub_tab not in {"analytics", "crm", "expenses"}:
        hub_tab = "analytics"
    search_query = request.GET.get("q", "").strip()
    payment_filter = request.GET.get("payment_method", "").strip()
    min_amount = request.GET.get("min_amount", "").strip()
    max_amount = request.GET.get("max_amount", "").strip()
    crm_sort_by = request.GET.get("sort_by", "-created_at").strip() or "-created_at"
    sort_by = crm_sort_by
    referral_filter = request.GET.get("referral", "").strip()
    source_filter = request.GET.get("source", "").strip()
    plate_type_filter = request.GET.get("plate_type", "").strip()

    if org_filter.isdigit():
        records = records.filter(organization_id=int(org_filter))
    if status_filter in dict(ServiceRecord.STATUS_CHOICES):
        records = records.filter(status=status_filter)
    if service_filter:
        records = records.filter(service_type=service_filter)
    if agent_filter.isdigit():
        records = records.filter(handled_by_id=int(agent_filter))

    # Hero metrics (daily intake, month goal) ignore advanced date-range filters.
    metrics_records = records
    if date_from:
        records = records.filter(transaction_date__gte=date_from)
    if date_to:
        records = records.filter(transaction_date__lte=date_to)
    
    # KPIs
    totals = records.aggregate(
        total_revenue=Sum("service_fee"),
        total_services=Count("id"),
        dmv_gross_profit=Sum("processing_fee"),
    )
    total_revenue = totals["total_revenue"] or Decimal("0")
    total_services = totals["total_services"] or 0
    dmv_gross_profit = totals["dmv_gross_profit"] or Decimal("0")

    # Expenses management and Net Profit
    try:
        for org in organizations:
            if not ExpenseLabel.objects.filter(organization=org).exists():
                ensure_default_expense_labels(org)
    except Exception:
        pass

    expense_qs = Expense.objects.filter(organization__in=organizations).select_related(
        "label", "created_by", "organization"
    )
    if org_filter.isdigit():
        expense_qs = expense_qs.filter(organization_id=int(org_filter))
    if date_from:
        expense_qs = expense_qs.filter(expense_date__gte=date_from)
    if date_to:
        expense_qs = expense_qs.filter(expense_date__lte=date_to)

    total_expenses = expense_qs.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    net_profit = dmv_gross_profit - total_expenses
    profit_margin_pct = (
        (net_profit / dmv_gross_profit * Decimal("100")) if dmv_gross_profit > Decimal("0") else Decimal("0")
    )

    expense_labels_qs = ExpenseLabel.objects.filter(organization__in=organizations)
    if org_filter.isdigit():
        expense_labels_qs = expense_labels_qs.filter(organization_id=int(org_filter))
    expense_labels = expense_labels_qs.order_by("name")

    expense_breakdown = list(
        expense_qs.values("label__id", "label__name")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")
    )
    expenses_list = list(expense_qs.order_by("-expense_date", "-created_at")[:60])
    
    today_date = timezone.localdate()
    month_start_date = today_date.replace(day=1)
    month_revenue = metrics_records.filter(monthly_record_q(month_start_date, today_date)).aggregate(Sum("service_fee"))["service_fee__sum"] or Decimal("0")
    
    # Last 12 Months Chart Data - single grouped query
    chart_end = month_start_date
    chart_start = (chart_end - timedelta(days=365)).replace(day=1)
    monthly_rows = (
        records.filter(transaction_date__gte=chart_start)
        .annotate(month=TruncMonth("transaction_date"))
        .values("month")
        .annotate(revenue=Sum("service_fee"))
        .order_by("month")
    )

    def _chart_month_key(value):
        from datetime import datetime as dt_cls

        if isinstance(value, dt_cls):
            value = value.date()
        return value.strftime("%Y-%m")

    month_map = {_chart_month_key(row["month"]): float(row["revenue"] or 0) for row in monthly_rows}
    chart_labels = []
    chart_data = []
    cursor = chart_start
    end_cursor = chart_end
    while cursor <= end_cursor:
        key = cursor.strftime("%Y-%m")
        chart_labels.append(cursor.strftime("%b %Y"))
        chart_data.append(month_map.get(key, 0))
        if cursor.month == 12:
            cursor = cursor.replace(year=cursor.year + 1, month=1)
        else:
            cursor = cursor.replace(month=cursor.month + 1)

    # Service Type Breakdown
    service_counts = records.values("service_type").annotate(count=Count("id")).order_by("-count")[:6]
    service_type_map = dict(ServiceRecord.SERVICE_TYPES)
    custom_service_map = {
        ct.key: ct.label for ct in CustomServiceType.objects.filter(organization__in=organizations)
    }
    service_type_map.update(custom_service_map)
    pie_labels = [service_type_map.get(s["service_type"], s["service_type"].replace("_", " ").title()) for s in service_counts]
    pie_data = [s["count"] for s in service_counts]

    avg_order_value = total_revenue / total_services if total_services > 0 else Decimal("0")

    def _parse_month(value):
        try:
            month_start_date = timezone.datetime.strptime(value, "%Y-%m").date().replace(day=1)
            if month_start_date.month == 12:
                next_month_date = month_start_date.replace(year=month_start_date.year + 1, month=1, day=1)
            else:
                next_month_date = month_start_date.replace(month=month_start_date.month + 1, day=1)
            return month_start_date, next_month_date
        except Exception:
            return None, None

    def _add_months(d, months):
        y = d.year + (d.month - 1 + months) // 12
        m = (d.month - 1 + months) % 12 + 1
        return d.replace(year=y, month=m, day=1)

    def _quarter_label(start_date):
        q = ((start_date.month - 1) // 3) + 1
        return f"Q{q} {start_date.year}"

    compare_data = None
    if compare_a and compare_b:
        a_start, a_end = _parse_month(compare_a)
        b_start, b_end = _parse_month(compare_b)
        if a_start and b_start:
            if compare_mode == "quarter":
                # Treat compare_a/compare_b as quarter start months and compare 3-month ranges.
                a_end = _add_months(a_start, 3)
                b_end = _add_months(b_start, 3)

            a_qs = records.filter(transaction_date__gte=a_start, transaction_date__lt=a_end)
            b_qs = records.filter(transaction_date__gte=b_start, transaction_date__lt=b_end)
            a_stats = a_qs.aggregate(revenue=Sum("service_fee"), records=Count("id"), profit=Sum("processing_fee"))
            b_stats = b_qs.aggregate(revenue=Sum("service_fee"), records=Count("id"), profit=Sum("processing_fee"))

            a_revenue = a_stats["revenue"] or Decimal("0")
            b_revenue = b_stats["revenue"] or Decimal("0")
            a_records = a_stats["records"] or 0
            b_records = b_stats["records"] or 0
            a_profit = a_stats["profit"] or Decimal("0")
            b_profit = b_stats["profit"] or Decimal("0")

            def pct_delta(current, previous):
                if previous in (0, Decimal("0")):
                    return Decimal("0")
                return ((current - previous) / previous) * Decimal("100")

            compare_data = {
                "a_label": _quarter_label(a_start) if compare_mode == "quarter" else a_start.strftime("%B %Y"),
                "b_label": _quarter_label(b_start) if compare_mode == "quarter" else b_start.strftime("%B %Y"),
                "a_revenue": a_revenue,
                "b_revenue": b_revenue,
                "a_records": a_records,
                "b_records": b_records,
                "a_profit": a_profit,
                "b_profit": b_profit,
                "revenue_delta_pct": pct_delta(b_revenue, a_revenue),
                "records_delta_pct": pct_delta(Decimal(b_records), Decimal(a_records)),
                "profit_delta_pct": pct_delta(b_profit, a_profit),
            }

    agents_for_filter = User.objects.filter(
        organization_memberships__organization__in=organizations,
        organization_memberships__is_active=True,
    ).distinct().order_by("first_name", "last_name", "username")
    service_choices_all = list(ServiceRecord.SERVICE_TYPES)
    seen_keys = {key for key, _ in service_choices_all}
    for ct in CustomServiceType.objects.filter(organization__in=organizations).order_by("label"):
        if ct.key not in seen_keys:
            service_choices_all.append((ct.key, ct.label))
            seen_keys.add(ct.key)

    try:
        strategy_note = getattr(getattr(request.user, "finance_strategy_note", None), "content", "")
    except (OperationalError, ProgrammingError):
        # DB migrations not applied yet (table missing). Keep page functional.
        strategy_note = ""

    daily_date_str = request.GET.get("daily_date", "").strip()
    try:
        from datetime import datetime as dt_parse

        daily_payment_date = (
            dt_parse.strptime(daily_date_str, "%Y-%m-%d").date()
            if daily_date_str
            else today_date
        )
    except ValueError:
        daily_payment_date = today_date
    daily_is_today = daily_payment_date == today_date

    daily_payment_cards, daily_payment_total = build_daily_payment_cards(
        metrics_records, daily_payment_date
    )
    goal_forecast = build_month_goal_forecast(metrics_records, today_date)

    crm_page_obj = None
    crm_query_string_no_page = ""
    payment_choices = ServiceRecord.PAYMENT_METHODS
    sources_for_filter = _build_source_choices_for_service_records(organizations)
    referrals_for_filter = Referral.objects.filter(
        organization__in=organizations,
        deleted_at__isnull=True,
    ).order_by("name")

    if hub_tab == "crm":
        crm_qs = ServiceRecord.objects.filter(organization__in=organizations).select_related(
            "organization",
            "handled_by",
            "vehicle__client",
            "referral",
        )
        if org_filter.isdigit():
            crm_qs = crm_qs.filter(organization_id=int(org_filter))
        if status_filter in dict(ServiceRecord.STATUS_CHOICES):
            crm_qs = crm_qs.filter(status=status_filter)
        if service_filter:
            crm_qs = crm_qs.filter(service_type=service_filter)
        if agent_filter.isdigit():
            crm_qs = crm_qs.filter(handled_by_id=int(agent_filter))
        if date_from:
            crm_qs = crm_qs.filter(transaction_date__gte=date_from)
        if date_to:
            crm_qs = crm_qs.filter(transaction_date__lte=date_to)
        if search_query:
            from .client_search import build_client_name_search_q

            crm_qs = apply_text_search(
                crm_qs,
                search_query,
                [
                    "client_name",
                    "client_identifier",
                    "receipt_number",
                    "vehicle__client__first_name",
                    "vehicle__client__last_name",
                    "vehicle__client__business_name",
                ],
                extra_q=build_client_name_search_q(search_query, prefix="vehicle__client__"),
            )
        payment_choice_keys = {key for key, _ in payment_choices}
        if payment_filter in payment_choice_keys:
            crm_qs = crm_qs.filter(payment_method=payment_filter)
        referral_ids = set(referrals_for_filter.values_list("id", flat=True))
        if referral_filter.isdigit() and int(referral_filter) in referral_ids:
            crm_qs = crm_qs.filter(referral_id=int(referral_filter))
        if source_filter:
            crm_qs = crm_qs.filter(source_filter_q(source_filter))
        plate_type_choices = dict(Vehicle.PLATE_TYPES)
        if plate_type_filter in plate_type_choices:
            crm_qs = crm_qs.filter(vehicle__plate_type=plate_type_filter)
        try:
            if min_amount:
                crm_qs = crm_qs.filter(service_fee__gte=Decimal(min_amount))
            if max_amount:
                crm_qs = crm_qs.filter(service_fee__lte=Decimal(max_amount))
        except Exception:
            pass

        sort_map = {
            "-created_at": "-transaction_date",
            "created_at": "transaction_date",
            "-service_fee": "-service_fee",
            "service_fee": "service_fee",
            "client_name": "client_name",
            "-status": "-status",
        }
        crm_sort_field = sort_map.get(sort_by, "-transaction_date")
        crm_qs = crm_qs.order_by(crm_sort_field, "-created_at")

        if request.GET.get("export", "").strip().lower() == "xlsx":
            return _finance_crm_xlsx_response(crm_qs[:MAX_SERVICE_EXPORT_ROWS])

        crm_paginator = Paginator(crm_qs, 15)
        crm_page_obj = crm_paginator.get_page(request.GET.get("page"))
        crm_query = request.GET.copy()
        crm_query.pop("page", None)
        crm_query.pop("export", None)
        crm_query["tab"] = "crm"
        crm_query_string_no_page = crm_query.urlencode()

    hub_query = request.GET.copy()
    hub_query.pop("page", None)
    hub_query_analytics = hub_query.copy()
    hub_query_analytics["tab"] = "analytics"
    hub_query_expenses = hub_query.copy()
    hub_query_expenses["tab"] = "expenses"
    hub_query_crm = hub_query.copy()
    hub_query_crm["tab"] = "crm"

    context = {
        "total_revenue": total_revenue,
        "total_services": total_services,
        "month_revenue": month_revenue,
        "avg_order_value": avg_order_value,
        "dmv_gross_profit": dmv_gross_profit,
        "total_expenses": total_expenses,
        "net_profit": net_profit,
        "profit_margin_pct": profit_margin_pct,
        "expense_labels": expense_labels,
        "expenses_list": expenses_list,
        "expense_breakdown": expense_breakdown,
        "expense_count": len(expenses_list),
        "daily_payment_cards": daily_payment_cards,
        "daily_payment_total": daily_payment_total,
        "goal_forecast": goal_forecast,
        "chart_labels": json.dumps(chart_labels),
        "chart_data": json.dumps(chart_data),
        "pie_labels": json.dumps(pie_labels),
        "pie_data": json.dumps(pie_data),
        "today": today_date,
        "daily_payment_date": daily_payment_date,
        "daily_is_today": daily_is_today,
        "organizations_for_filter": organizations.order_by("name"),
        "agents_for_filter": agents_for_filter,
        "status_choices": ServiceRecord.STATUS_CHOICES,
        "service_choices": service_choices_all,
        "org_filter": org_filter,
        "status_filter": status_filter,
        "service_filter": service_filter,
        "agent_filter": agent_filter,
        "date_from": date_from,
        "date_to": date_to,
        "compare_a": compare_a,
        "compare_b": compare_b,
        "compare_mode": compare_mode,
        "compare_data": compare_data,
        "strategy_note": strategy_note,
        "hub_tab": hub_tab,
        "search_query": search_query,
        "payment_filter": payment_filter,
        "payment_choices": payment_choices,
        "min_amount": min_amount,
        "max_amount": max_amount,
        "sort_by": sort_by,
        "referral_filter": referral_filter,
        "source_filter": source_filter,
        "plate_type_filter": plate_type_filter,
        "plate_type_choices": Vehicle.PLATE_TYPES,
        "referrals_for_filter": referrals_for_filter,
        "sources_for_filter": sources_for_filter,
        "crm_page_obj": crm_page_obj,
        "crm_query_string_no_page": crm_query_string_no_page,
        "hub_query_analytics": hub_query_analytics.urlencode(),
        "hub_query_expenses": hub_query_expenses.urlencode(),
        "hub_query_crm": hub_query_crm.urlencode(),
    }
    return render(request, "core/finance_hub.html", context)


@login_required
@require_POST
def save_finance_strategy_note(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        payload = {}

    content = (payload.get("content") or "").strip()
    try:
        note, _ = FinanceStrategyNote.objects.get_or_create(user=request.user)
        note.content = content
        note.save(update_fields=["content", "updated_at"])
        return JsonResponse({"status": "success", "updated_at": note.updated_at.isoformat()})
    except (OperationalError, ProgrammingError):
        return JsonResponse(
            {
                "status": "error",
                "message": "Database table missing. Run migrations: python manage.py migrate",
            },
            status=500,
        )


@login_required
@require_POST
def add_expense_label(request):
    """
    Ajax/POST endpoint to dynamically create a new ExpenseLabel for an organization.
    """
    if not _can_access_finance_hub(request.user):
        return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)

    user_orgs = _get_user_organizations(request).filter(
        Q(memberships__role=OrganizationMembership.Role.OWNER) | Q(memberships__can_view_reports=True)
    ).distinct()

    if request.content_type == "application/json":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        name = (payload.get("name") or "").strip()
        org_id = payload.get("organization_id")
    else:
        name = request.POST.get("name", "").strip()
        org_id = request.POST.get("organization_id")

    if not name:
        return JsonResponse({"status": "error", "message": "Expense label name is required."}, status=400)

    target_org = None
    if org_id and str(org_id).isdigit():
        target_org = user_orgs.filter(id=int(org_id)).first()
    if not target_org:
        target_org = user_orgs.first()

    if not target_org:
        return JsonResponse({"status": "error", "message": "No active organization found."}, status=400)

    label, created = ExpenseLabel.objects.get_or_create(
        organization=target_org,
        name=name,
    )
    return JsonResponse({
        "status": "success",
        "created": created,
        "label": {
            "id": label.id,
            "name": label.name,
            "organization_id": target_org.id,
        },
    })


@login_required
@require_POST
def save_expense(request):
    """
    Record an expense item in the Finance & BI hub.
    """
    if not _can_access_finance_hub(request.user):
        if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.content_type == "application/json":
            return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)
        messages.error(request, "Permission denied.")
        return redirect("finance-hub")

    user_orgs = _get_user_organizations(request).filter(
        Q(memberships__role=OrganizationMembership.Role.OWNER) | Q(memberships__can_view_reports=True)
    ).distinct()

    is_json = request.content_type == "application/json"
    if is_json:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        label_id = payload.get("label_id")
        amount_raw = payload.get("amount")
        expense_date_raw = payload.get("expense_date")
        description = (payload.get("description") or "").strip()
        org_id = payload.get("organization_id")
    else:
        label_id = request.POST.get("label_id")
        amount_raw = request.POST.get("amount")
        expense_date_raw = request.POST.get("expense_date")
        description = request.POST.get("description", "").strip()
        org_id = request.POST.get("organization_id")

    try:
        amount = Decimal(str(amount_raw).replace("$", "").replace(",", "").strip())
        if amount <= Decimal("0"):
            raise ValueError()
    except Exception:
        err_msg = "Please enter a valid positive expense amount."
        if is_json or request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"status": "error", "message": err_msg}, status=400)
        messages.error(request, err_msg)
        return redirect("finance-hub")

    try:
        expense_label = ExpenseLabel.objects.filter(organization__in=user_orgs).get(id=int(label_id))
    except (ExpenseLabel.DoesNotExist, ValueError, TypeError):
        err_msg = "Please select a valid expense category."
        if is_json or request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"status": "error", "message": err_msg}, status=400)
        messages.error(request, err_msg)
        return redirect("finance-hub")

    # Expense date
    if expense_date_raw:
        try:
            expense_date = timezone.datetime.strptime(str(expense_date_raw).strip(), "%Y-%m-%d").date()
        except Exception:
            expense_date = timezone.localdate()
    else:
        expense_date = timezone.localdate()

    org = expense_label.organization
    expense = Expense.objects.create(
        organization=org,
        label=expense_label,
        amount=amount,
        expense_date=expense_date,
        description=description,
        created_by=request.user,
    )

    if is_json or request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "status": "success",
            "message": f"Recorded ${amount:.2f} for {expense_label.name}.",
            "expense": {
                "id": expense.id,
                "label": expense_label.name,
                "amount": float(expense.amount),
                "date": expense.expense_date.strftime("%Y-%m-%d"),
                "description": expense.description,
            },
        })

    messages.success(request, f"Expense of ${amount:.2f} ({expense_label.name}) recorded successfully.")
    redirect_url = request.META.get("HTTP_REFERER") or reverse("finance-hub")
    return redirect(redirect_url)


@login_required
@require_POST
def delete_expense(request, expense_id):
    """
    Delete an expense item from Finance & BI.
    """
    if not _can_access_finance_hub(request.user):
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)
        messages.error(request, "Permission denied.")
        return redirect("finance-hub")

    user_orgs = _get_user_organizations(request).filter(
        Q(memberships__role=OrganizationMembership.Role.OWNER) | Q(memberships__can_view_reports=True)
    ).distinct()

    expense = get_object_or_404(Expense, id=expense_id, organization__in=user_orgs)
    label_name = expense.label.name
    amount = expense.amount
    expense.delete()

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "status": "success",
            "message": f"Deleted expense of ${amount:.2f} ({label_name}).",
        })

    messages.success(request, f"Expense of ${amount:.2f} deleted successfully.")
    redirect_url = request.META.get("HTTP_REFERER") or reverse("finance-hub")
    return redirect(redirect_url)


@login_required
def yearly_report_pdf(request):
    organizations = _get_user_organizations(request).filter(memberships__role=OrganizationMembership.Role.OWNER)
    owner_org_ids = list(organizations.values_list("id", flat=True))
    if not owner_org_ids: deny_access("Owner access required.")
    
    today = timezone.localdate()
    year_start = today.replace(month=1, day=1)
    qs = ServiceRecord.objects.filter(
        organization_id__in=owner_org_ids,
    ).filter(yearly_record_q(year_start, today))
    return _generate_report_v2(request, qs, "Annual Audit", f"Fiscal Year Summary | {today.year}", f"yearly-audit-{today.year}.pdf")


@login_required
def custom_range_report_pdf(request):
    start_str, end_str = request.GET.get('from'), request.GET.get('to')
    if not start_str or not end_str: return HttpResponse("Missing date parameters.", status=400)
    
    from datetime import datetime
    start, end = datetime.strptime(start_str, '%Y-%m-%d').date(), datetime.strptime(end_str, '%Y-%m-%d').date()
    organizations = _get_user_organizations(request).filter(memberships__role=OrganizationMembership.Role.OWNER)
    owner_org_ids = list(organizations.values_list("id", flat=True))
    
    qs = ServiceRecord.objects.filter(
        organization_id__in=owner_org_ids,
        transaction_date__gte=start,
        transaction_date__lte=end,
    )
    return _generate_report_v2(request, qs, "Custom Audit", f"Range: {start} to {end}", f"custom-audit-{start}-to-{end}.pdf")

def _generate_report_v2(request, qs, title, subtitle, filename):
    from decimal import Decimal
    totals = qs.aggregate(rev=Sum('service_fee'), prof=Sum('processing_fee'))
    status_counts = {"total": qs.count(), "comp": qs.filter(status='completed').count()}
    
    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    pdf = canvas.Canvas(response, pagesize=A4)
    width, height = A4
    margin = 40
    
    # Elite Navy Theme
    navy, gold = colors.Color(0.06, 0.09, 0.16), colors.Color(0.85, 0.65, 0.13)
    
    # Header
    pdf.setFillColor(navy)
    pdf.rect(0, height-120, width, 120, fill=1, stroke=0)
    pdf.setFillColor(gold); pdf.rect(0, height-123, width, 3, fill=1, stroke=0)
    
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 24); pdf.drawString(margin, height-60, title)
    pdf.setFont("Helvetica", 11); pdf.setFillColor(colors.Color(0.8,0.8,0.8))
    pdf.drawString(margin, height-80, subtitle)
    
    # Stats
    y = height - 180
    pdf.setFillColor(colors.Color(0.97,0.98,1.0)); pdf.roundRect(margin, y-60, width-(margin*2), 70, 10, fill=1, stroke=0)
    pdf.setFillColor(navy); pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin+20, y-10, "AGENCY PROFIT (NET)"); pdf.drawString(width/2 - 40, y-10, "GROSS REVENUE"); pdf.drawString(width-margin-100, y-10, "TOTAL VOLUME")
    
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(margin+20, y-35, _currency(totals['prof'] or 0))
    pdf.drawString(width/2 - 40, y-35, _currency(totals['rev'] or 0))
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(width-margin-100, y-35, str(status_counts['total']))
    
    # Table
    y -= 120
    pdf.setFont("Helvetica-Bold", 12); pdf.setFillColor(navy); pdf.drawString(margin, y, "Service Breakdown")
    pdf.setFillColor(gold); pdf.rect(margin, y-4, 40, 2, fill=1, stroke=0)
    
    y -= 40
    pdf.setFillColor(navy); pdf.roundRect(margin, y-5, width-(margin*2), 25, 5, fill=1, stroke=0)
    pdf.setFillColor(colors.white); pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(margin+10, y+2, "SERVICE TYPE"); pdf.drawRightString(width-margin-10, y+2, "NET PROFIT")
    
    y -= 30
    rows = qs.values('service_type').annotate(t=Count('id'), a=Sum('processing_fee')).order_by('-t')
    service_map = dict(ServiceRecord.SERVICE_TYPES)
    for row in rows:
        pdf.setFillColor(navy); pdf.setFont("Helvetica", 10)
        pdf.drawString(margin+10, y, service_map.get(row['service_type'], row['service_type']).upper())
        pdf.drawRightString(width-margin-10, y, _currency(row['a']))
        pdf.setStrokeColor(colors.lightgrey); pdf.line(margin, y-5, width-margin, y-5)
        y -= 25
        if y < 50: pdf.showPage(); y = height - 50
        
    pdf.save()
    return response


@login_required
def session_heartbeat(request):
    """
    Lightweight endpoint for the frontend to check if the session is still active.
    If the SingleSessionMiddleware has logged the user out, this will return a redirect
    which the frontend will detect.
    """
    return JsonResponse({"status": "active", "user": request.user.username})


@login_required
@require_POST
def set_portal_timezone(request):
    """Store the browser's IANA timezone so portal dates/times match the user's area."""
    from .timezone_utils import is_valid_timezone, timezone_label

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}

    tz_name = (payload.get("timezone") or request.POST.get("timezone") or "").strip()
    if not is_valid_timezone(tz_name):
        return JsonResponse(
            {"status": "error", "message": "Invalid timezone."},
            status=400,
        )

    request.session["portal_timezone"] = tz_name
    request.session.modified = True
    return JsonResponse(
        {
            "status": "ok",
            "timezone": tz_name,
            "label": timezone_label(tz_name),
        }
    )


@require_POST
@login_required
def toggle_psb_automation(request):
    """
    Toggles the is_automation_enabled field for an Organization.
    Only accessible by the Organization Owner.
    """
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"status": "error", "message": "Invalid request payload."}, status=400)
    psb_id = data.get("psb_id")
    enabled = data.get("enabled")

    if not psb_id:
        return JsonResponse({"status": "error", "message": "Missing psb_id."}, status=400)
    if not _has_active_owner_access(request.user, psb_id):
        return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)

    membership = get_object_or_404(
        OrganizationMembership,
        organization_id=psb_id,
        user=request.user,
        role=OrganizationMembership.Role.OWNER,
        is_active=True,
        organization__is_active=True,
    )
    
    psb = membership.organization
    psb.is_automation_enabled = enabled
    psb.save()

    return JsonResponse({
        "status": "success",
        "psb_id": psb.id,
        "is_automation_enabled": psb.is_automation_enabled
    })


@require_POST
@login_required
def toggle_agent_active(request):
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"status": "error", "message": "Invalid request payload."}, status=400)
    membership_id = data.get("membership_id")
    enabled = data.get("enabled")

    membership = get_object_or_404(OrganizationMembership, id=membership_id)

    is_owner = _has_active_owner_access(request.user, membership.organization_id)
    if not is_owner:
        return JsonResponse({"status": "error", "message": "Permission denied."}, status=403)

    if membership.role == OrganizationMembership.Role.OWNER and not bool(enabled):
        owner_count = OrganizationMembership.objects.filter(
            organization=membership.organization,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        ).count()
        if owner_count <= 1:
            return JsonResponse(
                {"status": "error", "message": "Cannot disable the last active owner."},
                status=400,
            )

    membership.is_active = bool(enabled)
    membership.save(update_fields=["is_active"])

    return JsonResponse(
        {"status": "success", "membership_id": membership.id, "is_active": membership.is_active}
    )


@login_required
def branch_analytics(request, org_id):
    from django.db.models.functions import ExtractHour
    from .models import CustomServiceType
    import calendar
    
    # Ensure user has access to this organization
    organizations = _get_user_organizations(request)
    if not organizations.filter(id=org_id).exists():
        deny_access('You do not have access to this branch.')
    
    org = get_object_or_404(Organization, id=org_id)
    
    # Analytics Logic
    today = timezone.localdate()
    month_start = today.replace(day=1)
    year_start = today.replace(month=1, day=1)
    
    records = ServiceRecord.objects.filter(organization=org)
    
    # --- TRENDS ---
    trend = records.filter(transaction_date__gte=today - timedelta(days=30))\
                  .values('transaction_date')\
                  .annotate(count=Count('id'), revenue=Sum('service_fee'))\
                  .order_by('transaction_date')
    
    # --- SMART FORECAST ---
    # Calc average daily revenue from last 7 days for more recency
    last_7_days_rev = records.filter(transaction_date__gte=today - timedelta(days=7))\
                             .aggregate(total=Sum('service_fee'))['total'] or Decimal('0')
    avg_daily_recent = last_7_days_rev / 7
    
    # How many days left in the month?
    _, num_days = calendar.monthrange(today.year, today.month)
    remaining_days = num_days - today.day
    current_month_rev = records.filter(monthly_record_q(month_start, today)).aggregate(total=Sum('service_fee'))['total'] or Decimal('0')
    
    # Forecast = What we have + (Current Rate * Remaining Days)
    projected_month = current_month_rev + (avg_daily_recent * Decimal(str(remaining_days)))
    
    # Growth indicator: Compare last 7 days vs previous 7 days
    prev_7_days_rev = records.filter(
        transaction_date__gte=today - timedelta(days=14),
        transaction_date__lt=today - timedelta(days=7),
    ).aggregate(total=Sum('service_fee'))['total'] or Decimal('0')
    growth_rate = 0
    if prev_7_days_rev > 0:
        growth_rate = ((last_7_days_rev - prev_7_days_rev) / prev_7_days_rev) * 100

    # --- BI INSIGHTS ---
    # 1. Capacity
    agent_count = OrganizationMembership.objects.filter(
        organization=org, is_active=True
    ).exclude(role=OrganizationMembership.Role.OWNER).count() or 1
    # Assume 1 agent can comfortably handle 15 records a day
    monthly_capacity = agent_count * 15 * 22 # 22 working days
    current_monthly_count = records.filter(monthly_record_q(month_start, today)).count()
    capacity_usage = (current_monthly_count / monthly_capacity) * 100 if monthly_capacity > 0 else 0
    
    # 2. Peak Hour (entry time; scoped to recent transaction dates)
    peak_hour_data = records.filter(transaction_date__gte=today - timedelta(days=30))\
                            .annotate(hour=ExtractHour('created_at'))\
                            .values('hour')\
                            .annotate(count=Count('id'))\
                            .order_by('-count').first()
    peak_hour = peak_hour_data['hour'] if peak_hour_data else 10
    peak_label = f"{peak_hour % 12 or 12} {'AM' if peak_hour < 12 else 'PM'}"

    # 3. Referral Mix
    referral_records_count = records.filter(referral__isnull=False).count()
    total_recs = records.count()
    referral_percentage = (referral_records_count / total_recs * 100) if total_recs > 0 else 0

    # --- SERVICE DISTRIBUTION ---
    dist = records.values('service_type').annotate(count=Count('id')).order_by('-count')
    service_map = dict(ServiceRecord.SERVICE_TYPES)
    custom_map = {c.key: c.label for c in CustomServiceType.objects.filter(organization=org)}
    service_map.update(custom_map)
    
    dist_data = []
    for item in dist:
        dist_data.append({
            'label': service_map.get(item['service_type'], item['service_type']),
            'count': item['count']
        })

    return render(request, 'core/branch_analytics.html', {
        'organization': org,
        'trend_json': json.dumps([{'date': str(i['transaction_date']), 'revenue': float(i['revenue'])} for i in trend]),
        'dist_json': json.dumps(dist_data),
        'avg_daily': avg_daily_recent,
        'projected_month': projected_month,
        'growth_rate': growth_rate,
        'capacity_usage': round(capacity_usage, 1),
        'peak_hour': peak_label,
        'referral_percentage': round(referral_percentage, 1),
        'total_revenue': records.aggregate(Sum('service_fee'))['service_fee__sum'] or 0,
        'total_count': total_recs,
        'monthly_revenue': current_month_rev,
        'yearly_revenue': records.filter(yearly_record_q(year_start, today)).aggregate(Sum('service_fee'))['service_fee__sum'] or 0,
    })

@login_required
def edit_client(request, client_id):
    from .forms import ClientForm
    client = get_object_or_404(Client, id=client_id)
    orgs = _get_user_organizations(request)
    if not orgs.filter(id=client.organization_id).exists():
        deny_access()
    
    if request.method == 'POST':
        form = ClientForm(request.POST, instance=client, organizations=orgs)
        if form.is_valid():
            try:
                from django.db import transaction
                with transaction.atomic():
                    client = form.save(commit=False)
                    
                    from .client_referral import apply_client_referral_from_form
                    apply_client_referral_from_form(client, form, is_edit=True)
                    client.save()
                    from .models import ServiceDocument
                    for doc in ServiceDocument.objects.filter(vehicle__client=client, document_type="mv82"):
                        try:
                            regenerate_mv82_document(doc)
                        except Exception:
                            pass
                messages.success(request, f"Client {client.name} updated successfully.")
                return redirect('client-detail', client_id=client.id)
            except Exception as e:
                messages.error(request, f"An error occurred: {e}")
    else:
        form = ClientForm(instance=client, organizations=orgs)
    
    return render(request, 'core/add_client.html', {
        'form': form,
        'edit_mode': True,
        'client': client,
        'title': 'Edit Client Profile',
        'organizations': orgs,
    })

@login_required
def edit_service(request, service_id):
    from .forms import VehicleServiceForm
    service = get_object_or_404(ServiceRecord, id=service_id)
    orgs = _get_user_organizations(request)
    
    if not orgs.filter(id=service.organization_id).exists():
        deny_access()
    
    if request.method == 'POST':
        form = VehicleServiceForm(request.POST, instance=service, organization=service.organization)
        if form.is_valid():
            record = form.save(commit=False)

            # Auto-link to referral if this client came from a referralship and record doesn't have one
            if not record.referral and record.vehicle and record.vehicle.client.referral:
                record.referral = record.vehicle.client.referral

            record.save()
            from .models import ServiceDocument
            from .service_payments import reset_ledger_after_edit
            reset_ledger_after_edit(record)
            for doc in ServiceDocument.objects.filter(service_record=record, document_type="mv82"):
                try:
                    regenerate_mv82_document(doc)
                except Exception:
                    pass
            messages.success(request, "Service record updated successfully.")
            if record.vehicle_id:
                return redirect('vehicle-detail', vehicle_id=record.vehicle_id)
            return redirect('dashboard')
        else:
            messages.error(request, "Error updating service record. Please check the form.")
    else:
        form = VehicleServiceForm(instance=service, organization=service.organization)

    # Compute primary and secondary base amounts for split payment display in edit mode.
    # paid_amount_2 is now stored as fee-inclusive (p2_base + p2_cc_fee).
    # The Amount-1 field (id_paid_amount_1) should show the raw base for method 1,
    # and the Amount-2 field should show the raw base for method 2.
    service_paid_amount_1 = Decimal("0.00")
    service_paid_amount_2 = Decimal("0.00")
    if service.payment_method_2:
        def get_rate(method):
            if method == 'american_express':
                return Decimal('0.05')
            elif method in ['visa', 'mastercard', 'discover', 'diners_club']:
                return Decimal('0.035')
            return Decimal('0.0')

        # paid_amount_2 is fee-inclusive; derive raw p1 base:
        # p1_total (fee-incl) = paid_amount - paid_amount_2
        p1_inclusive = (service.paid_amount or Decimal("0")) - (service.paid_amount_2 or Decimal("0"))
        rate1 = get_rate(service.payment_method)
        # Reverse the CC fee to get the raw base: base = inclusive / (1 + rate)
        p1_base = p1_inclusive / (Decimal("1") + rate1) if rate1 else p1_inclusive
        service_paid_amount_1 = p1_base.quantize(Decimal("0.01"))

        rate2 = get_rate(service.payment_method_2)
        p2_inclusive = service.paid_amount_2 or Decimal("0")
        p2_base = p2_inclusive / (Decimal("1") + rate2) if rate2 else p2_inclusive
        service_paid_amount_2 = p2_base.quantize(Decimal("0.01"))


    return render(request, 'core/start_process.html', {
        'form': form,
        'edit_mode': True,
        'service': service,
        'vehicle': service.vehicle,
        'title': 'Edit Transaction',
        'service_paid_amount_1': service_paid_amount_1,
        'service_paid_amount_2': service_paid_amount_2,
    })


@login_required
def edit_vehicle(request, vehicle_id):
    from django.db import IntegrityError

    from .forms import VehicleForm
    vehicle = get_object_or_404(Vehicle.all_objects, id=vehicle_id)
    if not _has_active_org_access(request.user, vehicle.client.organization_id):
        deny_access()
    
    if request.method == 'POST':
        form = VehicleForm(request.POST, instance=vehicle, client=vehicle.client)
        if form.is_valid():
            try:
                vehicle = form.save()
                from .models import ServiceDocument
                for doc in ServiceDocument.objects.filter(vehicle=vehicle, document_type="mv82"):
                    try:
                        regenerate_mv82_document(doc)
                    except Exception:
                        pass
                messages.success(request, "Vehicle updated successfully.")
                return redirect('vehicle-detail', vehicle_id=vehicle.id)
            except IntegrityError:
                messages.error(
                    request,
                    "This client already has an active vehicle with that VIN.",
                )
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, error)
    else:
        form = VehicleForm(instance=vehicle, client=vehicle.client)

    from .vin_validation import VIN_DECODE_VEHICLE_TYPES
    import json

    return render(request, 'core/add_vehicle.html', {
        'form': form,
        'edit_mode': True,
        'vehicle': vehicle,
        'client': vehicle.client,
        'title': 'Edit Vehicle Profile',
        'vin_decode_vehicle_types_json': json.dumps(sorted(VIN_DECODE_VEHICLE_TYPES)),
    })


@login_required
def portal_intake_list(request):
    """CRM for portal intake submissions — all PSB members when intake is enabled."""
    organizations = _get_user_organizations(request)
    intake_orgs = organizations.filter(is_public_intake_enabled=True)
    if not intake_orgs.exists():
        deny_access("Public intake portal is not enabled for your PSB.")

    intake_org_ids = list(intake_orgs.values_list("id", flat=True))
    intakes = (
        ClientIntake.objects.filter(organization__in=intake_orgs)
        .select_related("organization", "processed_by", "selected_referral")
        .order_by("-created_at")
    )

    query = request.GET.get("q", "").strip()
    selected_status = request.GET.get("status", "").strip()
    selected_source = request.GET.get("source", "").strip()
    selected_referral = request.GET.get("referral", "").strip()
    selected_processor = request.GET.get("processed_by", "").strip()
    selected_org = request.GET.get("organization", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    profit_period_raw = request.GET.get("profit_period", "month").strip() or "month"
    profit_date_from = request.GET.get("profit_date_from", "").strip()
    profit_date_to = request.GET.get("profit_date_to", "").strip()

    if query:
        intakes = apply_text_search(
            intakes,
            query,
            ["first_name", "last_name", "business_name", "vin", "phone_number", "email", "driver_license"],
        )

    valid_statuses = {key for key, _ in ClientIntake.Status.choices}
    if selected_status in valid_statuses:
        intakes = intakes.filter(status=selected_status)

    if selected_source:
        intakes = intakes.filter(source_filter_q(selected_source))

    if selected_referral and selected_referral.isdigit():
        intakes = intakes.filter(selected_referral_id=int(selected_referral))

    processor_ids = set(
        User.objects.filter(
            organization_memberships__organization__in=intake_orgs,
            organization_memberships__is_active=True,
        ).values_list("id", flat=True)
    )
    if selected_processor and selected_processor.isdigit():
        pid = int(selected_processor)
        if pid in processor_ids:
            intakes = intakes.filter(processed_by_id=pid)

    if selected_org and selected_org.isdigit():
        oid = int(selected_org)
        if oid in intake_org_ids:
            intakes = intakes.filter(organization_id=oid)

    if date_from:
        intakes = intakes.filter(created_at__date__gte=date_from)
    if date_to:
        intakes = intakes.filter(created_at__date__lte=date_to)

    db_sources = ClientIntake.objects.filter(
        organization__in=intake_orgs,
    ).values_list("source", flat=True).distinct()
    source_choices = build_source_choices(db_sources, organizations=intake_orgs)
    referrals = Referral.objects.filter(organization__in=intake_orgs).order_by("name")
    processors = (
        User.objects.filter(id__in=processor_ids)
        .order_by("first_name", "last_name", "username")
        .distinct()
    )

    pending_count = ClientIntake.objects.filter(
        organization__in=intake_orgs,
        status=ClientIntake.Status.PENDING,
    ).count()

    is_intake_owner = OrganizationMembership.objects.filter(
        user=request.user,
        organization__in=intake_orgs,
        role=OrganizationMembership.Role.OWNER,
        is_active=True,
    ).exists()
    user_can_view_net_profit = OrganizationMembership.objects.filter(
        user=request.user,
        organization__in=intake_orgs,
        can_view_net_profit=True,
        is_active=True,
    ).exists()
    show_intake_profit = is_intake_owner or user_can_view_net_profit

    intake_source_profit_cards = []
    intake_profit_grand_total = Decimal("0.00")
    profit_period = "month"
    profit_period_start = None
    profit_period_end = None
    if show_intake_profit:
        from .intake_profit_metrics import build_intake_source_profit_cards

        profit_period_start, profit_period_end, profit_period = resolve_bank_period_bounds(
            profit_period_raw,
            profit_date_from,
            profit_date_to,
            today=timezone.localdate(),
        )
        if profit_period == "custom":
            profit_date_from = (
                profit_period_start.isoformat() if profit_period_start else profit_date_from
            )
            profit_date_to = (
                profit_period_end.isoformat() if profit_period_end else profit_date_to
            )
        else:
            profit_date_from = ""
            profit_date_to = ""

        profit_org_ids = intake_org_ids
        if selected_org and selected_org.isdigit():
            oid = int(selected_org)
            if oid in intake_org_ids:
                profit_org_ids = [oid]

        profit_records = ServiceRecord.objects.filter(
            organization_id__in=profit_org_ids,
            deleted_at__isnull=True,
        ).exclude(status="refund").select_related(
            "referral",
            "vehicle__client",
            "vehicle__client__referral",
        )

        if profit_period_start is not None:
            profit_records = profit_records.filter(
                transaction_date__gte=profit_period_start
            )
        if profit_period_end is not None:
            profit_records = profit_records.filter(
                transaction_date__lte=profit_period_end
            )

        profit_db_sources = set(
            Client.objects.filter(organization_id__in=profit_org_ids).values_list(
                "source", flat=True
            )
        )
        profit_db_sources.update(
            ServiceRecord.objects.filter(
                organization_id__in=profit_org_ids,
                vehicle__isnull=True,
            ).values_list("source", flat=True)
        )
        profit_source_choices = build_source_choices(
            profit_db_sources,
            organizations=intake_orgs.filter(id__in=profit_org_ids),
        )
        intake_source_profit_cards, intake_profit_grand_total = build_intake_source_profit_cards(
            profit_records,
            profit_source_choices,
            selected_source=selected_source,
        )

    def _intake_list_query(**overrides):
        from urllib.parse import urlencode

        params = {
            "q": query,
            "status": selected_status,
            "source": selected_source,
            "referral": selected_referral,
            "processed_by": selected_processor,
            "organization": selected_org,
            "date_from": date_from,
            "date_to": date_to,
            "profit_period": profit_period if show_intake_profit else "",
            "profit_date_from": profit_date_from if show_intake_profit else "",
            "profit_date_to": profit_date_to if show_intake_profit else "",
        }
        params.update(overrides)
        return urlencode(
            [(key, value) for key, value in params.items() if value not in (None, "")]
        )

    profit_period_urls = {}
    if show_intake_profit:
        for key in ("today", "week", "month", "year", "all"):
            qs = _intake_list_query(
                profit_period=key,
                profit_date_from="",
                profit_date_to="",
            )
            profit_period_urls[key] = f"?{qs}" if qs else "?"

    intake_query_string = _intake_list_query()

    paginator = Paginator(intakes, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    from .intake_approval import attach_client_profiles_to_intakes
    attach_client_profiles_to_intakes(page_obj.object_list)

    return render(
        request,
        "core/portal_intake_list.html",
        {
            "page_obj": page_obj,
            "search_query": query,
            "selected_status": selected_status,
            "selected_source": selected_source,
            "selected_referral": selected_referral,
            "selected_processor": selected_processor,
            "selected_org": selected_org,
            "date_from": date_from,
            "date_to": date_to,
            "source_choices": source_choices,
            "referrals": referrals,
            "processors": processors,
            "intake_orgs": intake_orgs,
            "status_choices": ClientIntake.Status.choices,
            "pending_count": pending_count,
            "show_intake_profit": show_intake_profit,
            "intake_source_profit_cards": intake_source_profit_cards,
            "intake_profit_grand_total": intake_profit_grand_total,
            "profit_period": profit_period,
            "profit_period_start": profit_period_start,
            "profit_period_end": profit_period_end,
            "profit_date_from": profit_date_from,
            "profit_date_to": profit_date_to,
            "profit_period_urls": profit_period_urls,
            "intake_query_string": intake_query_string,
        },
    )


from .intake_views import (  # noqa: E402, F401
    approve_intake,
    public_intake_portal,
    public_intake_success,
    reject_intake,
)

@login_required
@require_POST
def merge_client_profiles(request, client_id):
    """Fold another profile in this office into the open client."""
    from .client_merge import ClientMergeError, merge_clients

    keeper = get_object_or_404(Client, id=client_id)
    if not _has_active_org_access(request.user, keeper.organization_id):
        deny_access("Access denied.")

    other_raw = (request.POST.get("other_client_id") or "").strip()
    if not other_raw.isdigit():
        messages.error(request, "Choose the profile you want to merge in.")
        return redirect("client-detail", client_id=keeper.id)

    source = get_object_or_404(
        Client,
        id=int(other_raw),
        organization_id=keeper.organization_id,
    )
    try:
        merge_clients(keeper, source, actor=request.user)
    except ClientMergeError as exc:
        messages.error(request, str(exc))
        return redirect("client-detail", client_id=keeper.id)

    messages.success(
        request,
        "Those two profiles are now one. Insurance, DMV, and the rest of the records "
        "are on this profile for the whole office.",
    )
    return redirect("client-detail", client_id=keeper.id)


@login_required
def client_search_ajax(request):
    """
    Lightweight JSON endpoint for the dashboard command bar live search.
    Searches by name, driver license, phone, plate, business name, or EIN.
    Optional ?organization=<id> scopes results to one accessible organization.
    """
    q = request.GET.get("q", "").strip()
    limit = min(int(request.GET.get("limit", "8")), 20)

    if len(q) < 2:
        return JsonResponse({"results": []})

    organizations = _get_user_organizations(request)
    org_raw = (request.GET.get("organization") or "").strip()
    if org_raw.isdigit():
        organizations = organizations.filter(id=int(org_raw))
        if not organizations.exists():
            return JsonResponse({"results": []})

    from .client_search import search_clients_ranked, serialize_client_search_result

    clients = search_clients_ranked(organizations, q, limit=limit)
    return JsonResponse({"results": [serialize_client_search_result(c) for c in clients]})


@login_required
def outstanding_balances(request):
    """Show all outstanding (unpaid) service record balances across referrals and direct clients."""
    organizations = _get_user_organizations(request)
    if not organizations.exists():
        deny_access()

    filter_type = request.GET.get("filter", "all")  # all | referral | direct

    qs = ServiceRecord.objects.filter(
        organization__in=organizations,
        referral_balance__gt=0,
        is_referral_paid=False,
    ).select_related("vehicle__client", "referral", "organization").order_by("-created_at")

    if filter_type == "referral":
        qs = qs.filter(referral__isnull=False)
    elif filter_type == "direct":
        qs = qs.filter(referral__isnull=True)

    total = qs.aggregate(t=Sum("referral_balance"))["t"] or Decimal("0")

    page_obj = Paginator(qs, 25).get_page(request.GET.get("page", 1))

    return render(request, "core/outstanding_balances.html", {
        "records": page_obj,
        "page_obj": page_obj,
        "total": total,
        "filter_type": filter_type,
        "title": "Outstanding Balances",
    })


@login_required
@require_POST
def mark_balance_paid(request, record_id):
    """
    AJAX endpoint — apply a full or partial payment to a ServiceRecord's
    outstanding referral balance.

    Hardening checklist:
    ✓ Input sanitisation & range validation before any DB write
    ✓ select_for_update() prevents race-condition double-payments
    ✓ Atomic transaction — referral payment log rolls back on failure
    ✓ Specific exception types caught with descriptive JSON errors
    ✓ Never raises an unhandled 500 — always returns JSON
    """
    from django.http import JsonResponse
    from django.db import transaction, IntegrityError, OperationalError

    # ── 1. Authorisation ────────────────────────────────────────────────
    organizations = _get_user_organizations(request)
    if not organizations.exists():
        return JsonResponse(
            {"success": False, "error": "You do not have access to any organisation."},
            status=403,
        )

    # ── 2. Input validation BEFORE touching the DB ───────────────────────
    payment_str = (request.POST.get("payment_amount") or "").strip()

    if payment_str:
        # Reject obviously malicious or garbage strings early
        if len(payment_str) > 20:
            return JsonResponse(
                {"success": False, "error": "Payment amount value is too long."},
                status=400,
            )
        try:
            payment = Decimal(payment_str)
        except Exception:
            return JsonResponse(
                {"success": False, "error": "Invalid payment amount. Please enter a valid number."},
                status=400,
            )
        if payment < Decimal("0.01"):
            return JsonResponse(
                {"success": False, "error": "Payment amount must be at least $0.01."},
                status=400,
            )
        if payment > Decimal("999999.99"):
            return JsonResponse(
                {"success": False, "error": "Payment amount exceeds the maximum allowed value."},
                status=400,
            )
    else:
        payment = None  # will be resolved to full balance inside the transaction

    from .service_payments import log_balance_payment, normalize_payment_method
    payment_method = normalize_payment_method(request.POST.get("payment_method"))

    # ── 3. Atomic DB operation with row-level lock ────────────────────────
    try:
        with transaction.atomic():
            # Lock this specific row so concurrent requests queue up instead
            # of both reading the same balance and double-paying
            try:
                record = (
                    ServiceRecord.objects
                    .select_for_update(nowait=True)
                    .select_related("referral")
                    .get(id=record_id, organization__in=organizations)
                )
            except ServiceRecord.DoesNotExist:
                return JsonResponse(
                    {"success": False, "error": "Record not found or you do not have access to it."},
                    status=404,
                )
            except OperationalError:
                # Another request already holds the lock
                return JsonResponse(
                    {"success": False,
                     "error": "This record is being updated by another request. Please wait a moment and try again."},
                    status=429,
                )

            # Guard: already paid
            if record.is_referral_paid or record.referral_balance <= Decimal("0"):
                return JsonResponse(
                    {"success": False,
                     "error": "This record is already marked as paid. Refresh the page to see the current state."},
                    status=409,
                )

            # Resolve full-payment shorthand now that we have the live balance
            if payment is None:
                payment = record.referral_balance

            # Guard: paying more than owed
            if payment > record.referral_balance:
                return JsonResponse(
                    {"success": False,
                     "error": f"Payment amount (${payment:.2f}) exceeds the outstanding balance "
                              f"(${record.referral_balance:.2f})."},
                    status=422,
                )

            # Log payment row before updating paid_amount so opening snapshot stays correct.
            log_balance_payment(
                record,
                payment,
                payment_method,
                payment_date=request.POST.get("payment_date"),
                recorded_by=request.user,
                notes="Payment via Outstanding Balances",
            )
            record.paid_amount = (record.paid_amount or Decimal("0")) + payment
            record.save(update_fields=["paid_amount", "referral_balance", "is_referral_paid", "updated_at"])

            # Log against the referral entity if one is linked
            if record.referral_id:
                ReferralPayment.objects.create(
                    referral_id=record.referral_id,
                    amount=payment,
                    notes=f"Payment via Outstanding Balances hub — {record.client_name} ({record.receipt_number})",
                )

    except IntegrityError as e:
        # Constraint violation (e.g. unique receipt_number race — extremely rare)
        return JsonResponse(
            {"success": False, "error": "A database integrity error occurred. No changes were made."},
            status=500,
        )
    except Exception as e:
        # Last-resort catch — never let Django emit a raw 500 HTML page
        import logging
        logging.getLogger("core.views").error(
            "mark_balance_paid unexpected error: record_id=%s user=%s err=%s",
            record_id, request.user.id, e, exc_info=True,
        )
        return JsonResponse(
            {"success": False,
             "error": "An unexpected server error occurred. No changes were made. Please try again."},
            status=500,
        )

    return JsonResponse({
        "success": True,
        "remaining": float(record.referral_balance),
        "is_paid": record.is_referral_paid,
    })


# =========================================================================
# SITE NEWS FEED & INVENTORY MARKETING VIEWS
# =========================================================================

@login_required
def site_news_list(request):
    from .models import SiteNews, OrganizationMembership
    from django.db.models import Q
    from .site_news import (
        clear_reads_for_news,
        mark_all_news_read,
        news_organization_for_post,
        news_scope_for_organizations,
        organizations_for_request,
        user_can_access_news,
    )

    organizations = organizations_for_request(request)

    can_manage = request.user.is_superuser or request.user.is_staff or OrganizationMembership.objects.filter(
        user=request.user,
        is_active=True
    ).filter(
        Q(can_manage_news=True) | Q(role=OrganizationMembership.Role.OWNER)
    ).exists()

    def _can_manage_item(news):
        if not can_manage:
            return False
        if request.user.is_superuser:
            return True
        if news.organization_id is None:
            return True
        return organizations.filter(id=news.organization_id).exists()

    if request.method == "POST" and can_manage:
        action = request.POST.get("action", "")
        if action == "delete":
            news_id = request.POST.get("news_id")
            news = SiteNews.objects.filter(id=news_id).first()
            if news and _can_manage_item(news):
                news.delete()
                messages.success(request, "News item deleted.")
            else:
                messages.error(request, "News item not found or access denied.")
        elif action == "edit":
            news_id = request.POST.get("news_id", "").strip()
            title = request.POST.get("title", "").strip()
            content = request.POST.get("content", "").strip()
            is_active = request.POST.get("is_active") == "on"
            news = SiteNews.objects.filter(id=news_id).first()
            if news and _can_manage_item(news) and title and content:
                changed = news.title != title or news.content != content
                news.title = title
                news.content = content
                news.is_active = is_active
                news.save()
                if changed:
                    clear_reads_for_news(news)
                messages.success(request, "News item updated successfully.")
            elif not news or not _can_manage_item(news):
                messages.error(request, "News item not found or access denied.")
            else:
                messages.error(request, "Title and content are required.")
        else:
            title = request.POST.get("title", "").strip()
            content = request.POST.get("content", "").strip()
            is_active = request.POST.get("is_active") == "on"
            if title and content:
                org = news_organization_for_post(request, organizations)
                SiteNews.objects.create(
                    title=title,
                    content=content,
                    is_active=is_active,
                    organization=org,
                    published_by=request.user,
                )
                messages.success(request, "News item published successfully.")
            else:
                messages.error(request, "Title and content are required.")
        return redirect("site-news-list")

    mark_all_news_read(request.user, organizations)
    news_items = news_scope_for_organizations(organizations).order_by("-created_at")
    return render(request, "core/site_news_list.html", {
        "news_items": news_items,
        "can_manage": can_manage,
    })


@login_required
@require_POST
def mark_site_news_read(request):
    from .models import SiteNews
    from .site_news import (
        mark_all_news_read,
        mark_news_read,
        organizations_for_request,
        unread_news_count,
        user_can_access_news,
    )

    organizations = organizations_for_request(request)
    mark_all = request.POST.get("mark_all") == "1"
    if mark_all:
        mark_all_news_read(request.user, organizations)
    else:
        news_id = request.POST.get("news_id")
        try:
            news_id = int(news_id)
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid news id."}, status=400)
        news = SiteNews.objects.filter(id=news_id, is_active=True).first()
        if not news or not user_can_access_news(request.user, news, organizations):
            return JsonResponse({"error": "News not found."}, status=404)
        mark_news_read(request.user, news)

    return JsonResponse({
        "unread_count": unread_news_count(request.user, organizations),
    })


@login_required
def inventory_list(request):
    from django.utils.text import slugify
    from .models import Space
    organizations = _get_user_organizations(request)
    
    # Check if user has active membership in any accessible org
    if request.user.is_superuser:
        is_active_member = True
    else:
        memberships = OrganizationMembership.objects.filter(
            user=request.user,
            is_active=True,
            organization__is_active=True,
            organization__in=organizations
        )
        is_active_member = memberships.exists()
    
    # Allow any active member (agent or owner) to manage spaces
    is_owner = is_active_member
    owner_orgs = organizations

    if request.method == "POST":
        if not is_owner:
            messages.error(request, "You do not have permission to add spaces.")
            return redirect("spaces-home")
        
        org_id = request.POST.get("organization")
        if not org_id:
            messages.error(request, "Organization is required.")
            return redirect("spaces-home")
            
        if not organizations.filter(id=org_id).exists():
            messages.error(request, "Invalid organization chosen.")
            return redirect("spaces-home")
            
        org = get_object_or_404(Organization, id=org_id)

        label = request.POST.get("label", "").strip()
        key_raw = request.POST.get("key", "").strip()
        description = request.POST.get("description", "").strip()

        key = slugify(key_raw or label).replace("-", "_")
        from .inventory_spaces import INVENTORY_KIND, grant_space_to_owners

        space_kind = (request.POST.get("space_kind") or "").strip()
        kind = INVENTORY_KIND if space_kind == INVENTORY_KIND else ""

        if not label:
            messages.error(request, "Space label is required.")
            return redirect("spaces-home")
        if not key:
            messages.error(request, "Give the space a name that can be saved.")
            return redirect("spaces-home")

        reserved_keys = {
            "insurance",
            "knowledge_hub",
            "motorclub",
            "defense_driving",
            "staff",
            "licenses",
            "documents",
            "tlc",
            "directory",
        }
        if key in reserved_keys:
            messages.error(request, f"'{label}' is already a built-in space.")
            return redirect("spaces-home")

        if Space.objects.filter(organization=org, key=key).exists():
            messages.error(request, f"A space with code '{key}' already exists in this PSB.")
            return redirect("spaces-home")

        if kind == INVENTORY_KIND and not description:
            description = "Product inventory, sales invoices, and stock tracking"

        try:
            space = Space.objects.create(
                organization=org,
                key=key,
                label=label,
                description=description,
                kind=kind,
            )
            if kind == INVENTORY_KIND:
                grant_space_to_owners(org, space)
                messages.success(request, f"Inventory '{label}' is ready.")
            else:
                messages.success(request, f"Space '{label}' created successfully.")
        except Exception as e:
            messages.error(request, f"Error creating space: {e}")
        
        redirect_target = request.POST.get("redirect_to", "spaces-home")
        return redirect(redirect_target)

    return redirect("spaces-home")


def _redirect_to_insurance_detail(org, tab=None, query_params=None, request=None):
    from .insurance_area_views import insurance_url_for_tab
    from .policies import redirect_back

    url = insurance_url_for_tab(tab, query_params)
    if request is not None:
        return redirect_back(request, url)
    return redirect(url)


def build_insurance_context(request, card, membership, is_owner, user_can_view_banking, sections=None):
    """Insurance context for the given page sections (all when None).

    Returns an HttpResponse for the live CRM table partial.
    """
    from .models import Client

    def want(*names):
        return sections is None or any(name in sections for name in names)

    from .models import InsuranceCompany, InsurancePolicy, InsuranceWholesaler, BankAccount, BankTransaction
    active_org = card.organization
    
    clients = Client.objects.filter(organization=active_org).order_by("first_name", "last_name")[:500]
    insurance_companies = prefetch_insurance_companies(active_org)
    bank_accounts = BankAccount.objects.filter(organization=active_org)
    all_bank_transactions = BankTransaction.objects.filter(bank_account__organization=active_org).select_related("bank_account", "insurance_company")
    
    # Get query parameters for filtering
    search_query = request.GET.get("q", "").strip()
    stage_filter = request.GET.get("stage", "").strip()
    status_filter = request.GET.get("status", "").strip()
    type_filter = request.GET.get("insurance_type", "").strip()
    source_filter = request.GET.get("source", "").strip()
    business_type_filter = request.GET.get("business_type", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    company_filter = request.GET.get("insurance_company", "").strip()
    agent_filter = request.GET.get("agent", "").strip()
    min_premium = request.GET.get("min_premium", "").strip()
    max_premium = request.GET.get("max_premium", "").strip()

    comp_mode = request.GET.get("comp_mode", "monthly").strip()
    comp_month_offset = 0
    try:
        comp_month_offset = int(request.GET.get("comp_month_offset", "0"))
    except Exception:
        pass
    comp_custom_from = request.GET.get("comp_from", "").strip()
    comp_custom_to = request.GET.get("comp_to", "").strip()
    comp_start, comp_end = resolve_insurance_period_bounds(
        comp_mode, comp_month_offset, comp_custom_from, comp_custom_to
    )
    prev_start, prev_end = previous_insurance_period_bounds(
        comp_mode, comp_month_offset, comp_custom_from, comp_custom_to
    )

    # Base query for all policies
    all_policies = InsurancePolicy.objects.filter(organization=active_org).select_related(
        "client", "insurance_company", "wholesaler", "added_by"
    )

    from django.utils.dateparse import parse_date

    def _quote_date(raw):
        try:
            return parse_date(raw) if raw else None
        except ValueError:
            return None

    quote_from = _quote_date(date_from)
    quote_to = _quote_date(date_to)
    date_from = quote_from.isoformat() if quote_from else ""
    date_to = quote_to.isoformat() if quote_to else ""

    # Quote From / To replaces the selected period so earlier months show up too.
    if quote_from or quote_to:
        policies = filter_policies_by_quote_dates(all_policies, quote_from, quote_to)
        if quote_from and quote_to:
            crm_period_label = f"from {quote_from:%b %d, %Y} to {quote_to:%b %d, %Y}"
        elif quote_from:
            crm_period_label = f"from {quote_from:%b %d, %Y} onward"
        else:
            crm_period_label = f"up to {quote_to:%b %d, %Y}"
    elif search_query or status_filter == "inactive" or request.GET.get("all_dates") == "1":
        policies = all_policies
        if search_query:
            crm_period_label = f"matching '{search_query}' (all dates)"
        elif status_filter == "inactive":
            crm_period_label = "all inactive policies"
        else:
            crm_period_label = "all dates"
    else:
        policies = filter_policies_by_quote_period(all_policies, comp_start, comp_end)
        crm_period_label = f"in {comp_start:%b %d} – {comp_end:%b %d, %Y}"
    if search_query:
        policies = filter_policies_by_search(policies, search_query)
    if stage_filter:
        policies = filter_policies_by_stage(policies, stage_filter)
    if status_filter:
        policies = policies.filter(status=status_filter)
    if type_filter:
        policies = policies.filter(insurance_type=type_filter)
    if source_filter:
        policies = policies.filter(source=source_filter)
    if business_type_filter:
        policies = policies.filter(business_type=business_type_filter)
    if company_filter.isdigit():
        policies = policies.filter(insurance_company_id=company_filter)
    if agent_filter.isdigit():
        policies = policies.filter(added_by_id=agent_filter)
    if min_premium:
        try:
            policies = policies.filter(premium__gte=Decimal(min_premium))
        except Exception:
            pass
    if max_premium:
        try:
            policies = policies.filter(premium__lte=Decimal(max_premium))
        except Exception:
            pass

    if request.GET.get("partial") == "crm_policies":
        return_query = request.GET.copy()
        return_query.pop("partial", None)
        return_url = f"{request.path}?{return_query.urlencode()}" if return_query else request.path
        if request.headers.get("x-requested-with") != "XMLHttpRequest":
            return redirect(return_url)
        crm_page_num = request.GET.get("page", 1)
        crm_policies_page = Paginator(
            policies.order_by(*quote_period_ordering()), 12
        ).get_page(crm_page_num)
        inactive_for_unearned = InsurancePolicy.objects.filter(
            organization=active_org,
            status="inactive",
        ).only(
            "id",
            "stage",
            "status",
            "commission_amount",
            "commission_received",
            "commission_rate",
            "premium",
            "inactive_date",
            "start_date",
            "end_date",
            "insurance_period_months",
            "insurance_company_id",
        )
        decorate_policies(
            crm_policies_page,
            build_adjusted_unearned_for_org(insurance_companies, inactive_for_unearned),
        )
        for policy in crm_policies_page:
            policy.can_edit = can_edit_insurance_policy(
                request.user, policy, membership=membership
            )
        query = request.GET.copy()
        query.pop("page", None)
        query.pop("partial", None)
        query["tab"] = "insurance"
        return render(
            request,
            "core/partials/insurance_crm_policies_table.html",
            {
                "policies": crm_policies_page,
                "crm_policies_page": crm_policies_page,
                "user_can_view_banking": user_can_view_banking,
                "can_delete_insurance_policies": bool(
                    request.user.is_superuser
                    or (membership and is_owner_or_manager_role(membership.role))
                ),
                "insurance_policies_query_string": query.urlencode(),
                "policies_return_url": return_url,
            },
        )

    # ── Banking period hero + advanced filters ────────────────────────────
    bank_period_raw = request.GET.get("bank_period", "month").strip()
    bank_search = request.GET.get("bq", "").strip()
    bank_account_filter = request.GET.get("bank_account", "").strip()
    bank_type_filter = request.GET.get("bank_type", "").strip()
    bank_category_filter = request.GET.get("bank_category", "").strip()
    bank_company_filter = request.GET.get("bank_company", "").strip()
    bank_date_from = request.GET.get("bank_date_from", "").strip()
    bank_date_to = request.GET.get("bank_date_to", "").strip()
    bank_min_amount = request.GET.get("bank_min_amount", "").strip()
    bank_max_amount = request.GET.get("bank_max_amount", "").strip()

    bank_period_start, bank_period_end, bank_period = resolve_bank_period_bounds(
        bank_period_raw, bank_date_from, bank_date_to, today=timezone.localdate()
    )
    # Keep date inputs in sync with selected period pills (except custom/all).
    if bank_period not in ("custom", "all"):
        bank_date_from = bank_period_start.isoformat() if bank_period_start else ""
        bank_date_to = bank_period_end.isoformat() if bank_period_end else ""
    elif bank_period == "all":
        bank_date_from = ""
        bank_date_to = ""

    if want("finance"):
        bank_cashflow = bank_cashflow_metrics(
            all_bank_transactions, bank_period_start, bank_period_end
        )
        total_bank_balance = bank_accounts.aggregate(total=Sum("balance"))["total"] or Decimal("0.00")
    else:
        bank_cashflow = {}
        total_bank_balance = Decimal("0.00")

    bank_transactions = all_bank_transactions
    if bank_search:
        bank_transactions = apply_text_search(
            bank_transactions,
            bank_search,
            ["category", "description", "bank_account__account_name"],
        )
    if bank_account_filter:
        bank_transactions = bank_transactions.filter(bank_account_id=bank_account_filter)
    if bank_type_filter:
        bank_transactions = bank_transactions.filter(transaction_type=bank_type_filter)
    if bank_category_filter:
        bank_transactions = bank_transactions.filter(category__icontains=bank_category_filter)
    if bank_company_filter:
        bank_transactions = bank_transactions.filter(insurance_company_id=bank_company_filter)
    if bank_date_from:
        bank_transactions = bank_transactions.filter(date__gte=bank_date_from)
    if bank_date_to:
        bank_transactions = bank_transactions.filter(date__lte=bank_date_to)
    if bank_min_amount:
        try:
            bank_transactions = bank_transactions.filter(amount__gte=Decimal(bank_min_amount))
        except Exception:
            pass
    if bank_max_amount:
        try:
            bank_transactions = bank_transactions.filter(amount__lte=Decimal(bank_max_amount))
        except Exception:
            pass

    # Global metrics calculations (unfiltered total stats)
    active_policies = all_policies.filter(status="active")
    inactive_policies = all_policies.filter(status="inactive")

    active_totals = active_policies.aggregate(
        total_premium=Sum("premium"),
        total_commission=Sum("commission_amount"),
    )
    total_premium = active_totals["total_premium"] or Decimal("0")
    total_commission = active_totals["total_commission"] or Decimal("0")

    # ── CRM Comparison Stats ──────────────────────────────────────────────
    comp_current = period_stats(all_policies, comp_start, comp_end)
    comp_previous = period_stats(all_policies, prev_start, prev_end)
    comp_period_label = f"{comp_start.strftime('%b %d')} – {comp_end.strftime('%b %d, %Y')}"
    prev_period_label = f"{prev_start.strftime('%b %d')} – {prev_end.strftime('%b %d, %Y')}"

    from .insurance_commissions import policy_refund_owed

    if want("policies", "companies", "finance"):
        inactive_for_unearned = InsurancePolicy.objects.filter(
            organization=active_org,
            status="inactive",
        ).only(
            "id",
            "stage",
            "status",
            "commission_amount",
            "commission_received",
            "commission_rate",
            "premium",
            "inactive_date",
            "start_date",
            "end_date",
            "insurance_period_months",
            "insurance_company_id",
        )
        adjusted_unearned_map = build_adjusted_unearned_for_org(
            insurance_companies, inactive_for_unearned
        )
    else:
        inactive_for_unearned = []
        adjusted_unearned_map = {}
    company_summaries = (
        build_company_summaries(insurance_companies, all_policies) if want("companies") else []
    )
    from .insurance_company_license import (
        companies_needing_license_attention,
        sync_org_company_license_alerts,
    )

    license_sync_key = f"ins-license-sync:{active_org.id}"
    if cache.add(license_sync_key, 1, 15 * 60):
        try:
            sync_org_company_license_alerts(active_org)
        except Exception:
            cache.delete(license_sync_key)
            logger.exception("License alert sync failed for organization %s", active_org.id)
    license_attention = companies_needing_license_attention(active_org)
    license_attention_has_expired = any(
        row["status"]["state"] == "expired" for row in license_attention
    )
    total_unearned_commission = sum(
        (adjusted_unearned_map.get(p.id, policy_refund_owed(p)) for p in inactive_for_unearned),
        Decimal("0.00"),
    )

    if want("policies"):
        crm_page_num = request.GET.get("page", 1)
        crm_policies_page = Paginator(policies.order_by(*quote_period_ordering()), 12).get_page(crm_page_num)
        decorate_policies(crm_policies_page, adjusted_unearned_map)
        for policy in crm_policies_page:
            policy.can_edit = can_edit_insurance_policy(
                request.user, policy, membership=membership
            )
    else:
        crm_policies_page = None
    can_delete_insurance_policies = bool(
        request.user.is_superuser
        or (membership and is_owner_or_manager_role(membership.role))
    )

    insurance_policies_query = request.GET.copy()
    insurance_policies_query.pop("page", None)
    insurance_policies_query["tab"] = "insurance"
    insurance_policies_query_string = insurance_policies_query.urlencode()

    month_prev_query = insurance_policies_query.copy()
    month_prev_query["comp_month_offset"] = str(comp_month_offset - 1)
    insurance_month_prev_query_string = month_prev_query.urlencode()
    month_next_query = insurance_policies_query.copy()
    month_next_query["comp_month_offset"] = str(comp_month_offset + 1)
    insurance_month_next_query_string = month_next_query.urlencode()

    if want("finance"):
        bank_transactions_page = Paginator(
            bank_transactions.order_by("-date", "-created_at"), 20
        ).get_page(request.GET.get("bank_page", 1))
    else:
        bank_transactions_page = None

    bank_transactions_query = request.GET.copy()
    bank_transactions_query.pop("bank_page", None)
    bank_transactions_query["tab"] = "banking"
    bank_transactions_query_string = bank_transactions_query.urlencode()

    insurance_memberships = OrganizationMembership.objects.filter(
        organization=active_org,
        can_deal_with_insurance=True,
        is_active=True,
        user__is_active=True,
    ).select_related("user")
    if want("agents"):
        agent_stats, best_performer = build_agent_stats(
            all_policies, insurance_memberships, comp_start, comp_end
        )
    else:
        agent_stats, best_performer = [], None

    chart_agent_names = [s["fullname"] for s in agent_stats]
    chart_agent_premiums = [float(s["total_premium"]) for s in agent_stats]
    chart_agent_profits = [float(s["total_profit"]) for s in agent_stats]
    
    agent_chart_data = {
        "names": chart_agent_names,
        "premiums": chart_agent_premiums,
        "profits": chart_agent_profits,
    }
    
    import json
    agent_chart_data_json = json.dumps(agent_chart_data)
    
    # Build automatic analysis
    analysis_points = []
    if best_performer:
        from django.utils.html import escape

        analysis_points.append(f"🏆 <strong>{escape(best_performer['fullname'])}</strong> is the top performer this period, driving a total of <strong>${best_performer['total_premium']:,.2f}</strong> in premium volume.")
    
    total_quotes = sum(s["quotes_count"] for s in agent_stats)
    total_bound = sum(s["policies_bound"] for s in agent_stats)
    
    if total_quotes > 0 or total_bound > 0:
        total_leads = total_quotes + total_bound
        conversion_rate = (total_bound / total_leads * 100) if total_leads > 0 else 0
        analysis_points.append(f"📈 Overall quote-to-bind conversion rate is <strong>{conversion_rate:.1f}%</strong> across all active insurance agents.")
    else:
        analysis_points.append("ℹ️ Quote-to-bind conversion rate cannot be calculated (no quotes/policies logged yet).")
        
    avg_premium = (sum(s["total_premium"] for s in agent_stats) / total_bound) if total_bound > 0 else Decimal("0.00")
    if avg_premium > 0:
        analysis_points.append(f"💼 Average premium per bound policy is <strong>${avg_premium:,.2f}</strong>.")
        
    total_agent_profits = sum(s["total_profit"] for s in agent_stats)
    if total_agent_profits > 0:
        analysis_points.append(f"💵 Total profits brought in by all agents (commission + broker fees) is <strong>${total_agent_profits:,.2f}</strong>.")
        
    income_categories = json.dumps(["Insurance Premium Receipt", "Commission Payment", "Producer Repayment", "Interest", "Other Income"])
    expense_categories = json.dumps(["Rent", "Utilities", "Payroll", "Producer Commission", "Office Supplies", "Marketing", "Other Expense"])

    # Daily Payment Transactions
    from datetime import datetime as dt_parse
    from .models import DailyPaymentTransaction
    from .daily_payments import (
        DAILY_PAGE_SIZE,
        daily_filter_query,
        daily_period,
        filter_daily_transactions,
        resolve_daily_filters,
        summarize_daily_payments,
        enrich_daily_transactions,
        compute_payable_total,
        sum_payment_grand_totals,
    )

    if want("payments"):
        daily_filters = resolve_daily_filters(request, active_org.id)
        daily_range_start, daily_range_end, daily_is_range = daily_period(daily_filters)
        daily_payment_date = timezone.localdate() if daily_is_range else daily_range_start

        daily_tx_qs = filter_daily_transactions(
            DailyPaymentTransaction.objects.filter(
                organization=active_org,
                transaction_date__gte=daily_range_start,
                transaction_date__lte=daily_range_end,
            ),
            daily_filters,
        )
        daily_method_cards, daily_grand_total = summarize_daily_payments(
            daily_tx_qs.only(
                "payment_method", "payment_type", "amount", "section_2119", "broker_fee", "credit_card_fee"
            ).iterator()
        )
        daily_page_obj = Paginator(
            daily_tx_qs.select_related(
                "client", "recorded_by", "updated_by", "insurance_policy", "insurance_company"
            ).order_by("-transaction_date", "-id"),
            DAILY_PAGE_SIZE,
        ).get_page(request.GET.get("daily_page"))
        daily_transactions = enrich_daily_transactions(list(daily_page_obj.object_list))
        daily_filter_qs = daily_filter_query(daily_filters)
        daily_has_filters = any(
            daily_filters.get(key)
            for key in ("daily_company", "daily_method", "daily_type", "daily_agent", "daily_q", "daily_min", "daily_max")
        )

        daily_available_dates = list(
            DailyPaymentTransaction.objects.filter(organization=active_org)
            .order_by("-transaction_date")
            .values_list("transaction_date", flat=True)
            .distinct()[:90]
        )
        daily_is_today = not daily_is_range and daily_payment_date == timezone.localdate()
    else:
        daily_filters = {}
        daily_range_start = daily_range_end = None
        daily_is_range = False
        daily_payment_date = timezone.localdate()
        daily_method_cards, daily_grand_total = [], Decimal("0.00")
        daily_page_obj = None
        daily_transactions = []
        daily_filter_qs = ""
        daily_has_filters = False
        daily_available_dates = []
        daily_is_today = False
    if want("payments", "reports"):
        daily_payable_total = compute_payable_total(active_org)
        today_local = timezone.localdate()
        mtd_collections = sum_payment_grand_totals(
            DailyPaymentTransaction.objects.filter(
                organization=active_org,
                transaction_date__gte=today_local.replace(day=1),
                transaction_date__lte=today_local,
            )
        )
    else:
        daily_payable_total = mtd_collections = Decimal("0.00")

    from .insurance_quote_pipeline_views import build_quote_pipeline_context
    from .insurance_quote_permissions import membership_for_org as quote_membership_for_org

    if want("pipeline"):
        quote_membership = membership or quote_membership_for_org(request.user, active_org)
        quote_pipeline = build_quote_pipeline_context(
            request, active_org, quote_membership
        )
    else:
        quote_pipeline = {}

    from .insurance_targets_metrics import (
        build_insurance_targets_dashboard,
        resolve_target_month,
    )

    if want("targets"):
        target_year, target_month = resolve_target_month(
            request.GET.get("target_month", ""),
            today=timezone.localdate(),
        )
        insurance_targets = build_insurance_targets_dashboard(
            active_org,
            all_policies,
            year=target_year,
            month=target_month,
            today=timezone.localdate(),
            type_options=_insurance_type_options_for_org(active_org),
        )
        from .insurance_targets_metrics import serialize_targets_dashboard
        import json as _json

        _dash_json = serialize_targets_dashboard(insurance_targets)
        insurance_targets["trends_json"] = _json.dumps(_dash_json["trends"])
        insurance_targets["charts_json"] = _json.dumps(
            {
                "trends": _dash_json["trends"],
                "lines": [
                    {
                        "label": c["label"],
                        "premium_actual": c["premium_actual"],
                        "premium_target": c["premium_target"],
                        "commission_actual": c["commission_actual"],
                        "binds": c["binds"],
                        "quotes": c["quotes"],
                        "conversion": c["conversion"],
                        "progress_pct": c["progress_pct"],
                    }
                    for c in _dash_json["line_cards"]
                    if c.get("is_active")
                    or float(c.get("premium_actual") or 0)
                    or float(c.get("premium_target") or 0)
                    or c.get("binds")
                    or c.get("quotes")
                ],
                "premium_pace": _dash_json["premium_pace"],
                "commission_pace": _dash_json["commission_pace"],
                "totals": _dash_json["totals"],
            }
        ).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    else:
        insurance_targets = {}
    can_edit_insurance_targets = bool(
        is_owner or user_can_view_banking
    )
    from .insurance_esign_views import build_esign_tab_context
    if want("esign"):
        esign_tab = build_esign_tab_context(
            active_org, request=request, membership=membership, is_owner=is_owner
        )
    else:
        esign_tab = {}
    from .models import InsuranceProducer

    producers_tab = {}
    if user_can_view_banking and want("producers", "reports"):
        from .insurance_producer_views import build_producers_tab_context

        producers_tab = build_producers_tab_context(active_org)

    context = {
        "card": card,
        "is_owner": is_owner,
        "active_org": active_org,
        "clients": clients,
        "referral_partners": Referral.objects.filter(organization=active_org).order_by("name", "category"),
        "insurance_companies": insurance_companies,
        "insurance_wholesalers": InsuranceWholesaler.objects.filter(organization=active_org).prefetch_related("companies"),
        "default_commission_rate": InsurancePolicy.DEFAULT_COMMISSION_RATE,
        "company_summaries": company_summaries,
        "license_attention": license_attention,
        "license_attention_has_expired": license_attention_has_expired,
        "policies": crm_policies_page,
        "crm_policies_page": crm_policies_page,
        "bank_accounts": bank_accounts,
        "bank_transactions": bank_transactions_page,
        "bank_transactions_page": bank_transactions_page,
        "bank_period": bank_period,
        "bank_period_start": bank_period_start,
        "bank_period_end": bank_period_end,
        "bank_cashflow": bank_cashflow,
        "total_bank_balance": total_bank_balance,
        "total_premium": total_premium,
        "total_commission": total_commission,
        "total_unearned_commission": total_unearned_commission,
        "active_policies_count": active_policies.count(),
        "inactive_policies_count": inactive_policies.count(),
        "income_categories": income_categories,
        "expense_categories": expense_categories,
        
        # Auditing details
        "insurance_agents": insurance_memberships,
        "agent_stats": agent_stats,
        "best_performer": best_performer,
        "agent_chart_data_json": agent_chart_data_json,
        "analysis_points": analysis_points,
        "total_quotes_count": total_quotes,
        "total_policies_bound": total_bound,
        "total_agent_profits": total_agent_profits,
        
        # CRM comparison
        "comp_mode": comp_mode,
        "comp_month_offset": comp_month_offset,
        "comp_custom_from": comp_custom_from,
        "comp_custom_to": comp_custom_to,
        "comp_current": comp_current,
        "comp_previous": comp_previous,
        "comp_period_label": comp_period_label,
        "crm_period_label": crm_period_label,
        "prev_period_label": prev_period_label,

        # Banking filters persistence
        "bank_search": bank_search,
        "bank_account_filter": bank_account_filter,
        "bank_type_filter": bank_type_filter,
        "bank_category_filter": bank_category_filter,
        "bank_company_filter": bank_company_filter,
        "bank_date_from": bank_date_from,
        "bank_date_to": bank_date_to,
        "bank_min_amount": bank_min_amount,
        "bank_max_amount": bank_max_amount,

        # Query filters to persist in form fields
        "search_query": search_query,
        "stage_filter": stage_filter,
        "status_filter": status_filter,
        "type_filter": type_filter,
        "source_filter": source_filter,
        "business_type_filter": business_type_filter,
        "date_from": date_from,
        "date_to": date_to,
        "company_filter": company_filter,
        "agent_filter": agent_filter,
        "min_premium": min_premium,
        "max_premium": max_premium,
        "insurance_policies_query_string": insurance_policies_query_string,
        "insurance_month_prev_query_string": insurance_month_prev_query_string,
        "insurance_month_next_query_string": insurance_month_next_query_string,
        "bank_transactions_query_string": bank_transactions_query_string,
        "insurance_source_choices": INSURANCE_SOURCE_CHOICES,
        "user_can_view_banking": user_can_view_banking,
        "user_can_clear_daily_payments": user_can_view_banking,
        "can_delete_insurance_policies": can_delete_insurance_policies,
        "ledger_default_from": timezone.localdate().replace(day=1).isoformat(),
        "ledger_default_to": timezone.localdate().isoformat(),

        # Daily payments tab
        "daily_payment_date": daily_payment_date,
        "daily_is_today": daily_is_today,
        "daily_transactions": daily_transactions,
        "daily_method_cards": daily_method_cards,
        "daily_grand_total": daily_grand_total,
        "daily_payable_total": daily_payable_total,
        "mtd_collections": mtd_collections,
        "daily_available_dates": daily_available_dates,
        "daily_filters": daily_filters,
        "daily_is_range": daily_is_range,
        "daily_range_start": daily_range_start,
        "daily_range_end": daily_range_end,
        "daily_page_obj": daily_page_obj,
        "daily_filter_qs": daily_filter_qs,
        "daily_has_filters": daily_has_filters,
        "daily_method_filter": daily_filters.get("daily_method", ""),
        "daily_type_filter": daily_filters.get("daily_type", ""),
        "daily_agent_filter": daily_filters.get("daily_agent", ""),
        "daily_company_filter": daily_filters.get("daily_company", ""),
        "daily_search": daily_filters.get("daily_q", ""),
        "daily_min_amount": daily_filters.get("daily_min", ""),
        "daily_max_amount": daily_filters.get("daily_max", ""),
        "daily_payment_method_choices": DailyPaymentTransaction.PaymentMethod.choices,
        "insurance_type_options": _insurance_type_options_for_org(active_org),
        "user_can_manage_insurance_intake": False,
        "pending_insurance_intakes": [],
        "pending_insurance_intake_count": 0,
        "insurance_intake_portal_url": "",
        **quote_pipeline,
        "insurance_targets": insurance_targets,
        "can_edit_insurance_targets": can_edit_insurance_targets,
        **esign_tab,
        "insurance_producers": InsuranceProducer.objects.filter(
            organization=active_org, is_active=True
        ).order_by("name"),
        **producers_tab,
    }
    return context


@login_required
def inventory_detail(request, inventory_id):
    from .models import Space, Client
    organizations = _get_user_organizations(request)

    card = get_object_or_404(Space, id=inventory_id, organization__in=organizations)

    if card.key == "insurance":
        from .insurance_area_views import insurance_url_for_tab

        request.session["active_org_id"] = card.organization_id
        return redirect(insurance_url_for_tab(request.GET.get("tab"), request.GET))

    # Resolve membership and ownership
    if request.user.is_superuser:
        is_owner = True
        membership = None
    else:
        membership = OrganizationMembership.objects.filter(
            user=request.user,
            organization=card.organization,
            is_active=True,
            organization__is_active=True
        ).first()
        if not membership:
            deny_access("Access denied.")
        is_owner = (membership.role == OrganizationMembership.Role.OWNER)
        from .space_access import require_space_access
        require_space_access(membership, card)

    user_can_view_banking = can_manage_insurance_finance(
        request.user, card.organization, membership=membership, is_owner=is_owner
    )

    if request.method == "POST":
        if not is_owner:
            messages.error(request, "You do not have permission to update spaces.")
            return redirect("inventory-detail", inventory_id=card.id)

        label = request.POST.get("label", "").strip()
        description = request.POST.get("description", "").strip()

        if not label:
            messages.error(request, "Space label is required.")
            return redirect("inventory-detail", inventory_id=card.id)

        try:
            card.label = label
            card.description = description
            card.business_address = request.POST.get("business_address", "").strip()
            card.business_phone = request.POST.get("business_phone", "").strip()
            card.business_email = request.POST.get("business_email", "").strip()
            if request.FILES.get("logo"):
                card.logo = request.FILES["logo"]
            if request.POST.get("clear_logo") == "on":
                card.logo = None
            card.save()
            messages.success(request, f"Space '{label}' updated successfully.")
        except Exception as e:
            messages.error(request, f"Error updating space: {e}")
        
        return redirect("inventory-detail", inventory_id=card.id)

    from .inventory_spaces import is_inventory_space

    if is_inventory_space(card):
        if card.key == "ezpass":
            from .ezpass_views import build_ezpass_space_context
            context = build_ezpass_space_context(request, card, is_owner, membership)
            return render(request, "core/ezpass_space.html", context)
        from .inventory_views import build_inventory_space_context
        context = build_inventory_space_context(request, card, is_owner, membership)
        return render(request, "core/inventory_space.html", context)

    if card.key == "motorclub":
        from .motorclub_views import build_motorclub_space_context
        context = build_motorclub_space_context(request, card, is_owner, membership)
        return render(request, "core/motorclub_space.html", context)

    if card.key == "defense_driving":
        from .defense_driving_views import build_defense_driving_space_context
        context = build_defense_driving_space_context(request, card, is_owner, membership)
        return render(request, "core/defense_driving_space.html", context)

    if card.key == "staff":
        from .staff_views import build_staff_space_context
        context = build_staff_space_context(request, card, is_owner, membership)
        return render(request, "core/staff_space.html", context)

    if card.key == "licenses":
        from .license_views import build_licenses_space_context
        context = build_licenses_space_context(request, card, is_owner, membership)
        return render(request, "core/licenses_space.html", context)

    if card.key == "documents":
        from .documents_views import build_documents_space_context
        context = build_documents_space_context(request, card, is_owner, membership)
        return render(request, "core/documents_space.html", context)

    if card.key == "tlc":
        from .tlc_views import build_tlc_space_context
        context = build_tlc_space_context(request, card, is_owner, membership)
        return render(request, "core/tlc_space.html", context)

    if card.key == "directory":
        from .directory_views import build_directory_space_context
        context = build_directory_space_context(request, card, is_owner, membership)
        return render(request, "core/directory_space.html", context)

    if card.key == "knowledge_hub":
        from collections import defaultdict
        # Only top-level materials (no parent)
        top_level_qs = (
            card.materials.filter(parent__isnull=True)
            .prefetch_related("sub_materials")
            .order_by("roadmap_name", "step_number", "created_at")
        )

        # Group by roadmap name, building plain dicts so template can access sub_steps freely
        roadmaps_dict = defaultdict(list)
        for mat in top_level_qs:
            sub_steps = list(mat.sub_materials.all().order_by("step_number", "created_at"))
            roadmaps_dict[mat.roadmap_name].append({
                "id": mat.id,
                "title": mat.title,
                "description": mat.description,
                "step_number": mat.step_number,
                "file": mat.file,
                "file_url": mat.file.url if mat.file else None,
                "external_url": mat.external_url,
                "sub_steps": [
                    {
                        "id": s.id,
                        "title": s.title,
                        "description": s.description,
                        "step_number": s.step_number,
                        "file": s.file,
                        "file_url": s.file.url if s.file else None,
                        "external_url": s.external_url,
                    }
                    for s in sub_steps
                ],
            })

        roadmaps = [{"name": name, "steps": steps} for name, steps in roadmaps_dict.items()]
        all_roadmap_names = list(roadmaps_dict.keys())

        # Check can_manage_knowledge_hub for agents
        can_manage_kh = is_owner
        if not is_owner and membership:
            can_manage_kh = membership.can_manage_knowledge_hub

        return render(request, "core/knowledge_hub.html", {
            "card": card,
            "is_owner": is_owner,
            "can_manage_kh": can_manage_kh,
            "active_org": card.organization,
            "materials": top_level_qs,
            "roadmaps": roadmaps,
            "all_roadmap_names": all_roadmap_names,
        })

    # Fetch service records matching this space key for the active organization
    from .models import ServiceRecord
    services = ServiceRecord.objects.filter(
        organization=card.organization, service_type=card.key
    ).select_related("vehicle", "handled_by")
    
    total_count = services.count()
    pending_count = services.filter(status="pending").count()
    completed_count = services.filter(status="completed").count()
    total_fees = sum(s.service_fee for s in services)

    return render(request, "core/custom_space.html", {
        "card": card,
        "is_owner": is_owner,
        "active_org": card.organization,
        "services": services,
        "total_count": total_count,
        "pending_count": pending_count,
        "completed_count": completed_count,
        "total_fees": total_fees,
    })






@login_required
def spaces_home(request):
    from .models import Space
    organizations = _get_user_organizations(request)
    
    active_org_id = request.session.get('active_org_id')
    active_org = None
    if active_org_id:
        active_org = organizations.filter(id=active_org_id).first()
    elif organizations.count() == 1:
        active_org = organizations.first()
        request.session['active_org_id'] = active_org.id
    
    if not active_org:
        return render(request, "core/spaces_home.html", {
            "needs_org_selection": True,
            "organizations": organizations,
        })
        
    # Resolve membership and check permissions
    from .models import OrganizationMembership
    is_owner = False
    membership = None
    if not request.user.is_superuser:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=active_org, is_active=True
        ).first()
        if not membership:
            deny_access("Access denied.")
        is_owner = (membership.role == OrganizationMembership.Role.OWNER)
        from .space_access import require_spaces_page_access
        require_spaces_page_access(membership)

    # Auto-ensure "Insurance" card exists for this active org
    Space.objects.get_or_create(
        organization=active_org, 
        key="insurance", 
        defaults={
            "label": "Insurance", 
            "description": "Insurance CRM and Financial space", 
        }
    )
    # Auto-ensure "Knowledge Hub" card exists for this active org
    Space.objects.get_or_create(
        organization=active_org, 
        key="knowledge_hub", 
        defaults={
            "label": "Knowledge Hub", 
            "description": "Training documents, roadmaps, and educational material", 
        }
    )
    from .inventory_spaces import ensure_inventory_space, grant_space_to_owners

    ensure_inventory_space(
        active_org,
        key="custom_inventory",
        label="Custom Inventory",
        description="Product inventory, sales invoices, and stock tracking",
    )
    ezpass_space = ensure_inventory_space(
        active_org,
        key="ezpass",
        label="E-ZPass",
        description="E-ZPass tags on hand, sales, and stock",
    )
    if is_owner and membership:
        grant_space_to_owners(active_org, ezpass_space)
    Space.objects.get_or_create(
        organization=active_org,
        key="motorclub",
        defaults={
            "label": "Motor Club",
            "description": "Roadside assistance memberships — insurance upsell & B2B partnerships",
        },
    )
    Space.objects.get_or_create(
        organization=active_org,
        key="defense_driving",
        defaults={
            "label": "Defense Driving Course",
            "description": "Defense Driving Course enrollments — packages, certificates & profit tracking",
        },
    )
    from .defense_driving_crm import ensure_default_packages

    ensure_default_packages(active_org)
    Space.objects.get_or_create(
        organization=active_org,
        key="staff",
        defaults={
            "label": "Staff",
            "description": "Employee profiles, CVs, and HR documents — organized in one place",
        },
    )
    Space.objects.get_or_create(
        organization=active_org,
        key="licenses",
        defaults={
            "label": "Licenses",
            "description": "State license folders, documents, and custom renewal reminders",
        },
    )
    Space.objects.get_or_create(
        organization=active_org,
        key="documents",
        defaults={
            "label": "Documents",
            "description": "Organized document records — folders, types, order numbers & ranges",
        },
    )
    Space.objects.get_or_create(
        organization=active_org,
        key="tlc",
        defaults={
            "label": "TLC",
            "description": "TLC Policy Profitability Engine — premiums, installments, DMV profit, and carrier payables",
        },
    )
    directory_space, _ = Space.objects.get_or_create(
        organization=active_org,
        key="directory",
        defaults={
            "label": "Directory",
            "description": "Companies, shared accounts, phone lines, portals, and logins",
        },
    )
    if is_owner and membership:
        membership.accessible_spaces.add(directory_space)
        
    if request.user.is_superuser:
        inventory_items = Space.objects.filter(organization=active_org)
    else:
        from .space_access import filter_accessible_spaces
        inventory_items = filter_accessible_spaces(membership, active_org)
    
    context = {
        "needs_org_selection": False,
        "active_org": active_org,
        "inventory_items": inventory_items,
        "is_owner": request.user.is_superuser or is_owner,
    }
    return render(request, "core/spaces_home.html", context)


@login_required
@require_POST
def update_space_branding(request, space_id):
    """Update a space's logo, address, phone, and email (Spaces home branding)."""
    from .models import Space

    space = get_object_or_404(Space, id=space_id)
    organizations = _get_user_organizations(request)
    if space.organization_id not in organizations.values_list("id", flat=True):
        messages.error(request, "Access denied.")
        return redirect("spaces-home")

    membership = membership_for_org(request.user, space.organization)
    if not request.user.is_superuser and not is_org_owner(request.user, space.organization, membership):
        messages.error(request, "Only owners can update space branding.")
        return redirect("spaces-home")

    label = request.POST.get("label", "").strip()
    if label:
        space.label = label
    space.business_address = request.POST.get("business_address", "").strip()
    space.business_phone = request.POST.get("business_phone", "").strip()
    space.business_email = request.POST.get("business_email", "").strip()
    if request.FILES.get("logo"):
        space.logo = request.FILES["logo"]
    if request.POST.get("clear_logo") == "on":
        space.logo = None
    space.save()
    messages.success(request, f"Branding updated for {space.label}.")
    return redirect("spaces-home")


@login_required
@require_POST
def update_insurance_space_branding(request):
    from .models import Space

    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    if not request.user.is_superuser and not is_org_owner(request.user, org, membership):
        messages.error(request, "Only PSB owners can update insurance space branding.")
        return _redirect_to_insurance_detail(org, request=request)

    space = get_object_or_404(Space, organization=org, key="insurance")
    space_label = request.POST.get("space_label", "").strip()
    intake_name = request.POST.get("insurance_intake_display_name", "").strip()
    intake_tagline = request.POST.get("insurance_intake_tagline", "").strip()
    public_portal = request.POST.get("is_public_insurance_intake_enabled") == "on"

    update_fields = ["updated_at"]
    if space_label:
        space.label = space_label
        update_fields.append("label")
    logo = request.FILES.get("logo")
    if logo:
        if logo.content_type not in ("image/png", "image/jpeg", "image/webp"):
            messages.error(request, "Logo must be a PNG, JPG or WebP image.")
            return _redirect_to_insurance_detail(org, tab="insurance", request=request)
        space.logo = logo
        update_fields.append("logo")
    elif request.POST.get("clear_logo") == "on":
        space.logo = None
        update_fields.append("logo")
    space.save(update_fields=update_fields)

    org.insurance_intake_display_name = intake_name
    org.insurance_intake_tagline = intake_tagline
    org.is_public_insurance_intake_enabled = public_portal
    review_link = (request.POST.get("insurance_review_link") or "").strip()[:500]
    if review_link and not review_link.startswith(("http://", "https://")):
        messages.error(request, "The review link needs to start with https://")
        return _redirect_to_insurance_detail(org, tab="insurance", request=request)
    org.insurance_show_review_button = request.POST.get("insurance_show_review_button") == "on"
    org.insurance_review_link = review_link
    org.save(update_fields=[
        "insurance_intake_display_name",
        "insurance_intake_tagline",
        "is_public_insurance_intake_enabled",
        "insurance_show_review_button",
        "insurance_review_link",
    ])
    messages.success(request, "Insurance space branding updated.")
    return _redirect_to_insurance_detail(org, tab="insurance", request=request)


@login_required
@require_POST
def add_insurance_policy(request):
    from .models import InsurancePolicy, Client, InsuranceCompany
    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    can_edit_commission = can_manage_insurance_finance(
        request.user, org, membership=membership, is_owner=is_owner
    )
    
    client_name = request.POST.get("client_name", "").strip()
    if not client_name:
        messages.error(request, "Client name is required.")
        return _redirect_to_insurance_detail(org, request=request)

    from .client_matching import DuplicateClientError, resolve_client_for_display_name

    try:
        client = resolve_client_for_display_name(org, client_name, source="insurance")
    except DuplicateClientError as exc:
        messages.error(request, exc.message)
        return _redirect_to_insurance_detail(org, request=request)

    from .client_referral import apply_referral_id_to_client, uses_referral_partner

    source = request.POST.get("source", "walk_in")
    if uses_referral_partner(source):
        apply_referral_id_to_client(
            client,
            request.POST.get("referral_id"),
            organization=org,
            source=source,
        )
    
    company_id = request.POST.get("insurance_company")
    company = get_object_or_404(InsuranceCompany, id=company_id, organization=org)
    
    policy_number = request.POST.get("policy_number", "").strip()
    premium = request.POST.get("premium", "0.00").strip()
    broker_fee = request.POST.get("broker_fee", "0.00").strip()
    commission_rate = request.POST.get("commission_rate", "").strip()
    try:
        if Decimal(commission_rate or "0") <= 0:
            commission_rate = ""
    except InvalidOperation:
        commission_rate = ""
    if not commission_rate:
        commission_rate = str(InsurancePolicy.DEFAULT_COMMISSION_RATE)
    stage = request.POST.get("stage", "quote")
    if stage == InsurancePolicy.StageChoices.ENDORSEMENT:
        stage = InsurancePolicy.StageChoices.BOUND
    status = request.POST.get("status", "active")
    if status == "inactive" and stage == "quote":
        stage = "bound"
    insurance_type = request.POST.get("insurance_type", "")
    business_type = request.POST.get("business_type", "new_business")
    bound_date = request.POST.get("bound_date", "").strip()
    if not bound_date:
        messages.error(request, "Quote date is required.")
        return _redirect_to_insurance_detail(org, request=request)
    start_date = request.POST.get("start_date")
    end_date = request.POST.get("end_date")
    insurance_period_months = request.POST.get("insurance_period_months", "6")
    inactive_date = request.POST.get("inactive_date")
    if status == "inactive" and not inactive_date:
        inactive_date = timezone.now().date()

    from .insurance_producers import ProducerInputError, apply_producer_from_post
    from .insurance_wholesalers import WholesalerInputError, wholesaler_for_policy

    try:
        wholesaler = wholesaler_for_policy(org, company, request.POST.get("wholesaler"))
    except WholesalerInputError as e:
        messages.error(request, str(e))
        return _redirect_to_insurance_detail(org, tab="insurance", request=request)

    try:
        policy = InsurancePolicy(
            wholesaler=wholesaler,
            organization=org,
            client=client,
            policy_number=policy_number,
            insurance_company=company,
            premium=Decimal(premium or "0.00"),
            broker_fee=Decimal(broker_fee or "0.00"),
            commission_rate=Decimal(commission_rate or "0.00"),
            stage=stage,
            status=status,
            insurance_type=insurance_type,
            source=source,
            business_type=business_type,
            bound_date=bound_date,
            start_date=start_date,
            end_date=end_date,
            insurance_period_months=int(insurance_period_months or 6),
            inactive_date=inactive_date or None,
            added_by=request.user,
        )
        apply_producer_from_post(
            policy, request.POST, organization=org, can_edit_rates=can_edit_commission
        )
        policy.save()
        if policy.stage == "bound":
            from .insurance_desk import issue_compensation_disclosure, issue_temporary_id_card

            issue_temporary_id_card(policy, request.user)
            issue_compensation_disclosure(policy, request.user)
        messages.success(request, "Insurance policy created.")
    except ProducerInputError as e:
        messages.error(request, str(e))
    except Exception as e:
        messages.error(request, f"Error saving policy: {e}")

    return _redirect_to_insurance_detail(org, tab="insurance", request=request)


@login_required
def edit_insurance_policy(request, policy_id):
    from .models import InsurancePolicy, Client, InsuranceCompany
    organizations = _get_user_organizations(request)
    policy = get_object_or_404(InsurancePolicy, id=policy_id, organization__in=organizations)
    membership = membership_for_org(request.user, policy.organization)
    is_owner = is_org_owner(request.user, policy.organization, membership)
    if not can_edit_insurance_policy(request.user, policy, membership=membership):
        if request.method == "POST":
            messages.error(request, "You can only edit policies you added.")
            return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)
        return JsonResponse(
            {"error": "You can only edit policies you added."},
            status=403,
        )
    can_edit_commission = can_manage_insurance_finance(
        request.user, policy.organization, membership=membership, is_owner=is_owner
    )
    
    if request.method == "POST":
        client_name = request.POST.get("client_name", "").strip()
        if not client_name:
            messages.error(request, "Client name is required.")
            return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)

        from .client_matching import DuplicateClientError, resolve_client_for_display_name

        try:
            client = resolve_client_for_display_name(
                policy.organization, client_name, source="insurance"
            )
        except DuplicateClientError as exc:
            messages.error(request, exc.message)
            return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)

        from .client_referral import apply_referral_id_to_client, uses_referral_partner

        source = request.POST.get("source", "walk_in")
        if uses_referral_partner(source):
            apply_referral_id_to_client(
                client,
                request.POST.get("referral_id"),
                organization=policy.organization,
                source=source,
            )
        
        company_id = (request.POST.get("insurance_company") or "").strip()
        if company_id:
            policy.insurance_company = get_object_or_404(
                InsuranceCompany, id=company_id, organization=policy.organization
            )
        if "wholesaler" in request.POST:
            from .insurance_wholesalers import WholesalerInputError, wholesaler_for_policy

            try:
                policy.wholesaler = wholesaler_for_policy(
                    policy.organization, policy.insurance_company, request.POST.get("wholesaler")
                )
            except WholesalerInputError as e:
                messages.error(request, str(e))
                return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)

        old_premium = policy.premium
        policy.client = client
        policy.policy_number = request.POST.get("policy_number", "").strip()
        policy.premium = Decimal(request.POST.get("premium", "0.00").strip() or "0.00")
        if "broker_fee" in request.POST:
            raw_broker = request.POST.get("broker_fee", "").strip()
            policy.broker_fee = Decimal(raw_broker) if raw_broker else None
        if can_edit_commission and "commission_rate" in request.POST:
            raw_rate = request.POST.get("commission_rate", "").strip()
            policy.commission_rate = Decimal(raw_rate) if raw_rate else None
        policy.stage = request.POST.get("stage", "quote")
        endorse = policy.stage == InsurancePolicy.StageChoices.ENDORSEMENT
        if endorse:
            policy.stage = InsurancePolicy.StageChoices.BOUND
        policy.status = request.POST.get("status", "active")
        if policy.status == "inactive" and policy.stage == "quote":
            policy.stage = "bound"
        if policy.commission_rate is None or policy.commission_rate <= Decimal("0.00"):
            if policy.premium and policy.premium > Decimal("0.00"):
                policy.commission_rate = InsurancePolicy.DEFAULT_COMMISSION_RATE
        policy.insurance_type = request.POST.get("insurance_type", "")
        policy.source = source
        policy.business_type = request.POST.get("business_type", "new_business")
        bound_date = request.POST.get("bound_date", "").strip()
        if not bound_date:
            messages.error(request, "Quote date is required.")
            return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)
        policy.bound_date = bound_date
        policy.start_date = request.POST.get("start_date")
        policy.end_date = request.POST.get("end_date")
        policy.insurance_period_months = int(request.POST.get("insurance_period_months", "6") or 6)

        inactive_date = request.POST.get("inactive_date")
        if policy.status == "inactive":
            policy.inactive_date = inactive_date or timezone.now().date()
        else:
            policy.inactive_date = None

        if not policy.added_by:
            policy.added_by = request.user

        from .insurance_producers import (
            ProducerInputError,
            apply_producer_from_post,
            record_premium_change,
        )

        try:
            apply_producer_from_post(
                policy,
                request.POST,
                organization=policy.organization,
                can_edit_rates=can_edit_commission,
            )
            with transaction.atomic():
                if endorse:
                    from .insurance_desk import record_transaction

                    endorsed_premium = policy.premium
                    policy.premium = old_premium
                    policy.save()
                    record_transaction(
                        policy,
                        kind="endorsement",
                        user=request.user,
                        new_premium=endorsed_premium,
                        note="Endorsed from the policy editor",
                    )
                else:
                    policy.save()
                    record_premium_change(policy, old_premium, user=request.user, note="Premium edited")
            messages.success(
                request,
                "Endorsement recorded; the policy stays bound with the new premium."
                if endorse
                else "Insurance policy updated.",
            )
        except ProducerInputError as e:
            messages.error(request, str(e))
        except Exception as e:
            messages.error(request, f"Error updating policy: {e}")
        return _redirect_to_insurance_detail(policy.organization, tab="insurance", request=request)

    return JsonResponse({
        "id": policy.id,
        "client_name": policy.client.name if policy.client else "",
        "client_id": policy.client_id,
        "referral_id": (
            str(policy.client.referral_id)
            if policy.client_id and policy.client and policy.client.referral_id
            else ""
        ),
        "insurance_company_id": policy.insurance_company_id,
        "wholesaler_id": policy.wholesaler_id or "",
        "policy_number": policy.policy_number,
        "premium": str(policy.premium),
        "broker_fee": "" if policy.broker_fee is None else str(policy.broker_fee),
        "commission_rate": "" if policy.commission_rate is None else str(policy.commission_rate),
        "stage": policy.stage,
        "status": policy.status,
        "insurance_type": policy.insurance_type,
        "source": policy.source,
        "business_type": policy.business_type,
        "bound_date": str(policy.bound_date) if policy.bound_date else "",
        "start_date": str(policy.start_date),
        "end_date": str(policy.end_date),
        "insurance_period_months": policy.insurance_period_months,
        "inactive_date": str(policy.inactive_date) if policy.inactive_date else "",
        "producer_id": policy.producer_id or "",
        "producer_rate": (
            str(policy.producer_rate)
            if can_edit_commission and policy.producer_rate is not None
            else ""
        ),
        "producer_payout": policy.producer_payout or "",
    })


@login_required
def view_insurance_policy_card(request, policy_id):
    from .models import InsurancePolicy
    from .insurance_policy_display import enrich_policy_for_display

    organizations = _get_user_organizations(request)
    policy = get_object_or_404(
        InsurancePolicy.objects.select_related("insurance_company", "added_by", "client"),
        id=policy_id,
        organization__in=organizations,
    )
    enrich_policy_for_display(policy)
    return render(request, "core/partials/insurance_policy_card.html", {"policy": policy})


@login_required
def delete_insurance_policy(request, policy_id):
    from .models import InsurancePolicy
    organizations = _get_user_organizations(request)
    policy = get_object_or_404(InsurancePolicy, id=policy_id, organization__in=organizations)
    org = policy.organization
    membership = membership_for_org(request.user, org)
    if not (
        request.user.is_superuser
        or (membership and is_owner_or_manager_role(membership.role))
    ):
        deny_access("You do not have permission to delete this policy.")
    policy.delete()
    messages.success(request, "Policy deleted.")
    return _redirect_to_insurance_detail(org, tab="insurance", request=request)


@login_required
@require_POST
def delete_document(request, doc_id):
    """Delete a ServiceDocument (uploaded file) by its ID."""
    doc = get_object_or_404(ServiceDocument, id=doc_id)
    
    # Permission check: user must belong to the org of the linked vehicle or service_record
    org = None
    if doc.vehicle:
        org = doc.vehicle.client.organization
    elif doc.service_record:
        org = doc.service_record.organization
    
    if org is None or not _get_user_organizations(request).filter(id=org.id).exists():
        return JsonResponse({"status": "error", "message": "Access denied."}, status=403)

    try:
        # Delete the physical file from storage
        if doc.file:
            import os
            if os.path.isfile(doc.file.path):
                os.remove(doc.file.path)
    except Exception:
        pass  # File may already be gone; proceed with DB deletion
    
    doc.delete()
    return JsonResponse({"status": "ok", "message": "Document deleted."})


@login_required
@require_POST
def rename_document(request, doc_id):
    """Update only the display title (custom_name) of a ServiceDocument."""
    doc = get_object_or_404(ServiceDocument, id=doc_id)

    org = None
    if doc.vehicle_id:
        org = doc.vehicle.client.organization
    elif doc.service_record_id:
        org = doc.service_record.organization

    if not org or not _has_active_org_access(request.user, org.id):
        return JsonResponse({"status": "error", "message": "Access denied."}, status=403)

    title = (request.POST.get("custom_name") or request.POST.get("title") or "").strip()
    if not title:
        try:
            import json

            payload = json.loads(request.body.decode() or "{}")
            title = (payload.get("custom_name") or payload.get("title") or "").strip()
        except Exception:
            title = ""

    if not title:
        return JsonResponse({"status": "error", "message": "Document title is required."}, status=400)
    if len(title) > 150:
        return JsonResponse({"status": "error", "message": "Title must be 150 characters or fewer."}, status=400)

    doc.custom_name = title
    doc.save(update_fields=["custom_name"])
    return JsonResponse({"status": "ok", "message": "Document title updated.", "display_name": doc.display_name})


@login_required
@require_POST
def delete_vehicle(request, vehicle_id):
    """Soft-delete a vehicle. Owners or agents with can_delete_vehicle may do this."""
    vehicle = get_object_or_404(Vehicle, id=vehicle_id)
    org_id = vehicle.client.organization_id

    if not _has_active_org_access(request.user, org_id):
        return JsonResponse({"status": "error", "message": "Access denied."}, status=403)

    if not user_can_delete_vehicle(request.user, org_id):
        return JsonResponse(
            {"status": "error", "message": "You do not have permission to remove vehicles."},
            status=403,
        )

    label = f"{vehicle.year or ''} {vehicle.make or ''} {vehicle.model or ''}".strip() or f"Vehicle #{vehicle.id}"
    client_id = vehicle.client_id
    vehicle.delete()

    import logging

    logging.getLogger(__name__).info(
        "Vehicle %s (ID %s) deleted by %s",
        label,
        vehicle_id,
        request.user.username,
    )
    return JsonResponse(
        {
            "status": "ok",
            "message": "Vehicle removed.",
            "client_id": client_id,
            "label": label,
        }
    )


@login_required
@require_POST
def delete_service_record(request, service_id):
    """Delete a ServiceRecord. Only owners or agents with can_delete_receipt=True can do this."""
    record = get_object_or_404(ServiceRecord, id=service_id)

    # Resolve the membership for this user in the record's org
    membership = OrganizationMembership.objects.filter(
        user=request.user,
        organization=record.organization,
        is_active=True,
    ).first()

    if not membership:
        return JsonResponse({"status": "error", "message": "Access denied."}, status=403)

    if not user_can_delete_receipt(request.user, record.organization_id):
        return JsonResponse({"status": "error", "message": "You do not have permission to delete receipts."}, status=403)

    receipt_number = record.receipt_number
    record.delete()

    import logging
    logger = logging.getLogger(__name__)
    logger.info(
        "Receipt %s (ID %s) deleted by %s",
        receipt_number, service_id, request.user.username,
    )

    return JsonResponse({"status": "ok", "message": "Receipt deleted successfully."})


@login_required
@require_POST
def issue_service_refund_view(request, service_id):
    """Refund a service receipt and add a refund row on the vehicle transaction history."""
    from .service_refunds import can_refund_service_record, issue_service_refund

    record = get_object_or_404(ServiceRecord, id=service_id)

    if not _has_active_org_access(request.user, record.organization_id):
        return JsonResponse({"status": "error", "message": "Access denied."}, status=403)

    if not user_can_issue_refund(request.user, record.organization_id):
        return JsonResponse(
            {"status": "error", "message": "You do not have permission to issue refunds."},
            status=403,
        )

    if not record.vehicle_id:
        return JsonResponse(
            {"status": "error", "message": "This receipt is not linked to a vehicle."},
            status=400,
        )

    if not can_refund_service_record(record):
        return JsonResponse(
            {"status": "error", "message": "This transaction cannot be refunded."},
            status=400,
        )

    try:
        refund_record = issue_service_refund(record, recorded_by=request.user)
    except ValueError as exc:
        return JsonResponse({"status": "error", "message": str(exc)}, status=400)

    return JsonResponse(
        {
            "status": "ok",
            "message": "Refund issued successfully.",
            "refund_id": refund_record.id,
            "refund_receipt": refund_record.receipt_number,
            "refund_amount": str(refund_record.paid_amount),
        }
    )


@login_required
@require_POST
def add_referral_category_option(request):
    from .models import ReferralCategoryOption

    organizations = _get_user_organizations(request)
    org_id = request.POST.get("organization")
    org = get_object_or_404(organizations, id=org_id)

    label = request.POST.get("label", "").strip()
    if not label:
        return JsonResponse({"success": False, "error": "Category name cannot be empty."}, status=400)

    key = slugify(label).replace("-", "_")[:50]
    if not key:
        return JsonResponse({"success": False, "error": "Invalid category name."}, status=400)

    if key in dict(Referral.CATEGORY_CHOICES):
        return JsonResponse(
            {"success": False, "error": "That category already exists."},
            status=400,
        )

    obj, created = ReferralCategoryOption.objects.get_or_create(
        organization=org,
        key=key,
        defaults={"label": label},
    )
    if not created and obj.label != label:
        obj.label = label
        obj.save(update_fields=["label"])

    return JsonResponse({"success": True, "key": obj.key, "label": obj.label, "created": created})


@login_required
@require_POST
def add_insurance_type_option(request):
    from .models import InsurancePolicy, InsuranceTypeOption

    organizations = _get_user_organizations(request)
    org_id = request.POST.get("organization")
    org = get_object_or_404(organizations, id=org_id)

    label = request.POST.get("label", "").strip()
    if not label:
        return JsonResponse({"success": False, "error": "Insurance type name cannot be empty."}, status=400)

    key = slugify(label).replace("-", "_")[:30]
    if not key:
        return JsonResponse({"success": False, "error": "Invalid insurance type name."}, status=400)

    if key in dict(InsurancePolicy.INSURANCE_TYPE_CHOICES):
        return JsonResponse(
            {"success": False, "error": "That insurance type already exists."},
            status=400,
        )

    obj, created = InsuranceTypeOption.objects.get_or_create(
        organization=org,
        key=key,
        defaults={"label": label},
    )
    if not created and obj.label != label:
        obj.label = label
        obj.save(update_fields=["label"])

    return JsonResponse({"success": True, "key": obj.key, "label": obj.label, "created": created})


@login_required
@require_POST
def add_insurance_company(request):
    from datetime import datetime
    from .models import InsuranceCompany
    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)

    name = request.POST.get("name", "").strip()
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")

    if not name:
        if is_ajax:
            return JsonResponse({"success": False, "error": "Company name cannot be empty."}, status=400)
        messages.error(request, "Company name cannot be empty.")
        return _redirect_to_insurance_detail(org, tab="companies", request=request)

    def _parse_date(val):
        val = (val or "").strip()
        if not val:
            return None
        try:
            return datetime.strptime(val, "%Y-%m-%d").date()
        except ValueError:
            return None

    license_number = (request.POST.get("license_number") or "").strip()[:80]
    effective = _parse_date(request.POST.get("license_effective_date"))
    expiration = _parse_date(request.POST.get("license_expiration_date"))
    broker_arrangement = (request.POST.get("broker_arrangement") or "").strip().lower()
    if broker_arrangement not in (InsuranceCompany.BrokerArrangement.BR, InsuranceCompany.BrokerArrangement.BC):
        broker_arrangement = ""

    try:
        company, created = InsuranceCompany.objects.get_or_create(
            organization=org,
            name=name,
            defaults={
                "license_number": license_number,
                "license_effective_date": effective,
                "license_expiration_date": expiration,
                "broker_arrangement": broker_arrangement,
            },
        )
        if not created and (license_number or effective or expiration or broker_arrangement):
            if license_number:
                company.license_number = license_number
            if effective:
                company.license_effective_date = effective
            if expiration:
                company.license_expiration_date = expiration
            if broker_arrangement:
                company.broker_arrangement = broker_arrangement
            company.save()
        if request.POST.getlist("wholesalers"):
            from .insurance_wholesalers import set_company_wholesalers

            set_company_wholesalers(company, request.POST)

        if is_ajax:
            return JsonResponse({"success": True, "id": company.id, "name": company.name, "created": created})

        if created:
            messages.success(request, f"Insurance company '{company.name}' added successfully.")
        else:
            messages.info(request, f"Insurance company '{company.name}' updated.")
        return _redirect_to_insurance_detail(org, tab="companies", request=request)
    except Exception as e:
        if is_ajax:
            return JsonResponse({"success": False, "error": str(e)}, status=500)
        messages.error(request, f"Error adding company: {e}")
        return _redirect_to_insurance_detail(org, tab="companies", request=request)



@login_required
@require_POST
def edit_insurance_company_license(request, company_id):
    """Update license metadata, BR/BC arrangement, and renewal alert window."""
    from datetime import datetime

    from django.urls import reverse

    from .insurance_company_license import clamp_alert_days, sync_company_license_alerts
    from .models import InsuranceCompany

    organizations = _get_user_organizations(request)
    company = get_object_or_404(InsuranceCompany, id=company_id, organization__in=organizations)
    org = company.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)

    def _parse_date(value):
        value = (value or "").strip()
        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            return None

    arrangement = (request.POST.get("broker_arrangement") or "").strip().lower()
    if arrangement not in ("", InsuranceCompany.BrokerArrangement.BR, InsuranceCompany.BrokerArrangement.BC):
        messages.error(request, "Invalid BR/BC selection.")
        return redirect_back(request, reverse("insurance-company-detail", kwargs={"company_id": company.id}))

    effective = _parse_date(request.POST.get("license_effective_date"))
    expiration = _parse_date(request.POST.get("license_expiration_date"))
    if effective and expiration and expiration < effective:
        messages.error(request, "License expiration cannot be before the effective date.")
        return redirect_back(request, reverse("insurance-company-detail", kwargs={"company_id": company.id}))

    portal = (request.POST.get("quote_portal_url") or "").strip()[:500]
    if portal and not portal.startswith(("http://", "https://")):
        messages.error(request, "Quote portal address must start with http:// or https://.")
        return redirect_back(request, reverse("insurance-company-detail", kwargs={"company_id": company.id}))

    company.license_number = (request.POST.get("license_number") or "").strip()[:80]
    company.license_effective_date = effective
    company.license_expiration_date = expiration
    company.license_alert_days = clamp_alert_days(request.POST.get("license_alert_days"), default=5)
    company.broker_arrangement = arrangement
    company.naic = (request.POST.get("naic") or "").strip()[:10]
    company.quote_portal_url = portal
    company.save(
        update_fields=[
            "license_number",
            "license_effective_date",
            "license_expiration_date",
            "license_alert_days",
            "broker_arrangement",
            "naic",
            "quote_portal_url",
        ]
    )
    if request.POST.get("wholesalers_present"):
        from .insurance_wholesalers import set_company_wholesalers

        set_company_wholesalers(company, request.POST)
    try:
        sync_company_license_alerts(company)
    except Exception:
        pass
    messages.success(request, "Company license details saved.")
    return redirect_back(request, reverse("insurance-company-detail", kwargs={"company_id": company.id}))


@login_required
@require_POST
def edit_psb_license(request):
    """Owner-only update of PSB (Organization) license number, dates, and alert window."""
    from datetime import datetime
    from urllib.parse import urlparse

    from .insurance_company_license import clamp_alert_days
    from .psb_license import sync_psb_license_alerts

    org_id = (request.POST.get("organization_id") or "").strip()
    if not org_id.isdigit():
        messages.error(request, "Invalid PSB.")
        return redirect("dashboard")

    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=int(org_id))
    membership = membership_for_org(request.user, org)
    if not is_org_owner(request.user, org, membership):
        deny_access("Owner access required to update the PSB license.")

    def _parse_date(value):
        value = (value or "").strip()
        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            return None

    effective = _parse_date(request.POST.get("psbc_license_effective_date"))
    expiration = _parse_date(request.POST.get("psbc_license_expiration_date"))
    if effective and expiration and expiration < effective:
        messages.error(request, "PSB license expiration cannot be before the effective date.")
        return redirect("dashboard")

    org.psbc_license = (request.POST.get("psbc_license") or "").strip()[:60]
    org.psbc_license_effective_date = effective
    org.psbc_license_expiration_date = expiration
    org.psbc_license_alert_days = clamp_alert_days(request.POST.get("psbc_license_alert_days"), default=5)
    org.save(
        update_fields=[
            "psbc_license",
            "psbc_license_effective_date",
            "psbc_license_expiration_date",
            "psbc_license_alert_days",
        ]
    )
    try:
        sync_psb_license_alerts(org)
    except Exception:
        pass
    messages.success(request, "PSB license details saved.")

    next_url = (request.POST.get("next") or "").strip()
    if next_url:
        parsed = urlparse(next_url)
        if not parsed.netloc and parsed.path.startswith("/"):
            return redirect(next_url)
    return redirect("dashboard")


@login_required
def delete_insurance_company(request, company_id):
    from .models import InsuranceCompany
    organizations = _get_user_organizations(request)
    company = get_object_or_404(InsuranceCompany, id=company_id, organization__in=organizations)
    org = company.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)
    company.delete()
    messages.success(request, "Company deleted.")
    return _redirect_to_insurance_detail(org, request=request)


@login_required
@require_POST
def add_daily_payment(request):
    from datetime import datetime as dt_parse
    from .models import DailyPaymentTransaction, Client, InsuranceCompany
    from .daily_payments import VALID_PAYMENT_METHODS, VALID_PAYMENT_TYPES

    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    can_clear_payments = can_manage_insurance_finance(
        request.user, org, membership=membership, is_owner=is_owner
    )

    client_id = request.POST.get("client_id", "").strip()
    amount = request.POST.get("amount", "0.00").strip()
    payment_type = request.POST.get("payment_type", "").strip()
    payment_method = request.POST.get("payment_method", "").strip()
    transaction_date = request.POST.get("transaction_date", "").strip()
    notes = request.POST.get("notes", "").strip()
    company_id = request.POST.get("insurance_company", "").strip()

    try:
        tx_date = dt_parse.strptime(transaction_date, "%Y-%m-%d").date() if transaction_date else timezone.localdate()
    except ValueError:
        tx_date = timezone.localdate()

    client = None
    if client_id.isdigit():
        client = Client.objects.filter(organization=org, id=int(client_id)).first()
    if not client:
        messages.error(
            request,
            "Select an existing client from search. Daily payments cannot create a new client profile.",
        )
        return _redirect_to_insurance_detail(
            org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request
        )

    company = None
    if company_id.isdigit():
        company = InsuranceCompany.objects.filter(organization=org, id=int(company_id)).first()
    if not company:
        messages.error(request, "Company name is required.")
        return _redirect_to_insurance_detail(
            org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request
        )

    if payment_type not in VALID_PAYMENT_TYPES:
        messages.error(request, "Invalid payment type.")
        return _redirect_to_insurance_detail(org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request)

    if payment_method not in VALID_PAYMENT_METHODS:
        messages.error(request, "Invalid payment method.")
        return _redirect_to_insurance_detail(org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request)

    is_cleared = request.POST.get("is_cleared") in ("1", "on", "true")
    if is_cleared and not can_clear_payments:
        is_cleared = False
    cleared_date_str = request.POST.get("cleared_date", "").strip()
    cleared_date = None
    if is_cleared:
        try:
            cleared_date = (
                dt_parse.strptime(cleared_date_str, "%Y-%m-%d").date()
                if cleared_date_str
                else timezone.localdate()
            )
        except ValueError:
            cleared_date = timezone.localdate()

    try:
        amount_value = Decimal(amount or "0.00")
        payment = DailyPaymentTransaction(
            organization=org,
            client=client,
            insurance_company=company,
            transaction_date=tx_date,
            amount=amount_value,
            payment_type=payment_type,
            payment_method=payment_method,
            recorded_by=request.user,
            notes=notes,
            is_cleared=is_cleared,
            cleared_date=cleared_date,
        )
        from .insurance_report_pdf import (
            apply_daily_payment_receipt_fields,
            resolve_payment_policy_link,
        )
        resolve_payment_policy_link(payment, request.POST.get("policy_number", ""))
        apply_daily_payment_receipt_fields(payment, request.POST)
        payment.save()
        messages.success(request, "Daily payment recorded.")
    except Exception as e:
        messages.error(request, f"Error saving payment: {e}")

    return _redirect_to_insurance_detail(org,
        tab="daily-payments",
        query_params=[f"daily_date={tx_date}"], request=request)


@login_required
@require_POST
def edit_daily_payment(request, transaction_id):
    from datetime import datetime as dt_parse
    from .models import DailyPaymentTransaction, Client, InsuranceCompany
    from .daily_payments import VALID_PAYMENT_METHODS, VALID_PAYMENT_TYPES

    organizations = _get_user_organizations(request)
    tx = get_object_or_404(
        DailyPaymentTransaction,
        id=transaction_id,
        organization__in=organizations,
    )
    org = tx.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    if not can_manage_insurance_finance(
        request.user, org, membership=membership, is_owner=is_owner
    ):
        messages.error(request, "You do not have permission to edit daily payments.")
        return _redirect_to_insurance_detail(org,
            tab="daily-payments",
            query_params=[f"daily_date={tx.transaction_date}"], request=request)

    client_id = request.POST.get("client_id", "").strip()
    amount = request.POST.get("amount", "0.00").strip()
    payment_type = request.POST.get("payment_type", "").strip()
    payment_method = request.POST.get("payment_method", "").strip()
    transaction_date = request.POST.get("transaction_date", "").strip()
    notes = request.POST.get("notes", "").strip()
    company_id = request.POST.get("insurance_company", "").strip()

    try:
        tx_date = (
            dt_parse.strptime(transaction_date, "%Y-%m-%d").date()
            if transaction_date
            else tx.transaction_date
        )
    except ValueError:
        tx_date = tx.transaction_date

    client = tx.client
    if client_id.isdigit():
        found_client = Client.objects.filter(organization=org, id=int(client_id)).first()
        if found_client:
            client = found_client
        else:
            messages.error(request, "Selected client was not found.")
            return _redirect_to_insurance_detail(
                org,
                tab="daily-payments",
                query_params=[f"daily_date={tx_date}"],
                request=request,
            )
    elif not client_id:
        messages.error(
            request,
            "Select an existing client from search. Daily payments cannot create a new client profile.",
        )
        return _redirect_to_insurance_detail(
            org,
            tab="daily-payments",
            query_params=[f"daily_date={tx_date}"],
            request=request,
        )

    company = tx.insurance_company
    if company_id.isdigit():
        found_co = InsuranceCompany.objects.filter(organization=org, id=int(company_id)).first()
        if found_co:
            company = found_co

    if payment_type not in VALID_PAYMENT_TYPES:
        messages.error(request, "Invalid payment type.")
        return _redirect_to_insurance_detail(org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request)

    if payment_method not in VALID_PAYMENT_METHODS:
        messages.error(request, "Invalid payment method.")
        return _redirect_to_insurance_detail(org, tab="daily-payments", query_params=[f"daily_date={tx_date}"], request=request)

    is_cleared = request.POST.get("is_cleared") in ("1", "on", "true")
    cleared_date_str = request.POST.get("cleared_date", "").strip()
    cleared_date = None
    if is_cleared:
        try:
            cleared_date = (
                dt_parse.strptime(cleared_date_str, "%Y-%m-%d").date()
                if cleared_date_str
                else timezone.localdate()
            )
        except ValueError:
            cleared_date = timezone.localdate()

    try:
        tx.client = client
        tx.insurance_company = company
        tx.transaction_date = tx_date
        tx.amount = Decimal(amount or "0.00")
        tx.payment_type = payment_type
        tx.payment_method = payment_method
        tx.notes = notes
        tx.is_cleared = is_cleared
        tx.cleared_date = cleared_date if is_cleared else None
        tx.updated_by = request.user
        tx.updated_at = timezone.now()
        from .insurance_report_pdf import (
            apply_daily_payment_receipt_fields,
            resolve_payment_policy_link,
        )
        resolve_payment_policy_link(tx, request.POST.get("policy_number", ""))
        apply_daily_payment_receipt_fields(tx, request.POST)
        tx.save()
        messages.success(request, "Daily payment updated.")
    except Exception as e:
        messages.error(request, f"Error updating payment: {e}")

    return _redirect_to_insurance_detail(org,
        tab="daily-payments",
        query_params=[f"daily_date={tx_date}"], request=request)


@login_required
def delete_daily_payment(request, transaction_id):
    from .models import DailyPaymentTransaction
    organizations = _get_user_organizations(request)
    tx = get_object_or_404(
        DailyPaymentTransaction,
        id=transaction_id,
        organization__in=organizations,
    )
    org = tx.organization
    tx_date = tx.transaction_date
    tx.delete()
    messages.success(request, "Payment transaction removed.")
    return _redirect_to_insurance_detail(org,
        tab="daily-payments",
        query_params=[f"daily_date={tx_date}"], request=request)


@login_required
@require_POST
def toggle_daily_payment_clear(request, transaction_id):
    from datetime import datetime as dt_parse
    from .models import DailyPaymentTransaction

    organizations = _get_user_organizations(request)
    tx = get_object_or_404(
        DailyPaymentTransaction,
        id=transaction_id,
        organization__in=organizations,
    )
    membership = membership_for_org(request.user, tx.organization)
    is_owner = is_org_owner(request.user, tx.organization, membership)
    if not can_manage_insurance_finance(
        request.user, tx.organization, membership=membership, is_owner=is_owner
    ):
        return JsonResponse({"ok": False, "error": "Access denied."}, status=403)

    is_cleared = request.POST.get("is_cleared") in ("1", "on", "true")
    cleared_date_str = request.POST.get("cleared_date", "").strip()

    if is_cleared:
        try:
            tx.cleared_date = (
                dt_parse.strptime(cleared_date_str, "%Y-%m-%d").date()
                if cleared_date_str
                else timezone.localdate()
            )
        except ValueError:
            tx.cleared_date = timezone.localdate()
        tx.is_cleared = True
    else:
        tx.is_cleared = False
        tx.cleared_date = None

    tx.save(update_fields=["is_cleared", "cleared_date"])

    return JsonResponse({
        "ok": True,
        "is_cleared": tx.is_cleared,
        "cleared_date": tx.cleared_date.isoformat() if tx.cleared_date else "",
        "amount": str(tx.amount),
    })


@login_required
@require_POST
def add_bank_account(request):
    from .models import BankAccount
    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)
    
    account_name = request.POST.get("account_name", "").strip()
    bank_name = request.POST.get("bank_name", "").strip()
    account_number = request.POST.get("account_number", "").strip()
    balance = request.POST.get("balance", "0.00").strip()
    
    if account_name:
        try:
            BankAccount.objects.create(
                organization=org,
                account_name=account_name,
                bank_name=bank_name,
                account_number=account_number,
                balance=Decimal(balance or "0.00")
            )
            messages.success(request, "Bank account added.")
        except Exception as e:
            messages.error(request, f"Error: {e}")
    return _redirect_to_insurance_detail(org, request=request)


@login_required
def delete_bank_account(request, account_id):
    from .models import BankAccount
    organizations = _get_user_organizations(request)
    account = get_object_or_404(BankAccount, id=account_id, organization__in=organizations)
    org = account.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)
    account.delete()
    messages.success(request, "Bank account deleted.")
    return _redirect_to_insurance_detail(org, request=request)


@login_required
@require_POST
def edit_bank_account(request, account_id):
    from .models import BankAccount
    organizations = _get_user_organizations(request)
    account = get_object_or_404(BankAccount, id=account_id, organization__in=organizations)
    org = account.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)

    account_name = request.POST.get("account_name", "").strip()
    bank_name = request.POST.get("bank_name", "").strip()
    account_number = request.POST.get("account_number", "").strip()
    balance = request.POST.get("balance", "").strip()

    if account_name:
        account.account_name = account_name
    if bank_name is not None:
        account.bank_name = bank_name
    if account_number is not None:
        account.account_number = account_number
    if balance:
        try:
            account.balance = Decimal(balance)
        except Exception:
            messages.error(request, "Invalid balance amount.")
            return _redirect_to_insurance_detail(org, request=request)

    account.save()
    messages.success(request, "Bank account updated.")
    return _redirect_to_insurance_detail(org, request=request)


@login_required
@require_POST
def add_bank_transaction(request):
    from .models import BankTransaction, BankAccount, InsuranceCompany
    org_id = request.POST.get("organization")
    organizations = _get_user_organizations(request)
    org = get_object_or_404(organizations, id=org_id)
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)
    
    account_id = request.POST.get("bank_account")
    account = get_object_or_404(BankAccount, id=account_id, organization=org)
    
    transaction_type = request.POST.get("transaction_type")
    amount = request.POST.get("amount", "0.00").strip()
    category = request.POST.get("category", "").strip()
    description = request.POST.get("description", "").strip()
    date = request.POST.get("date")
    
    company_id = request.POST.get("insurance_company")
    company = None
    if company_id:
        company = get_object_or_404(InsuranceCompany, id=company_id, organization=org)
    
    transaction_type = request.POST.get("transaction_type", "").strip()
    valid_types = {choice.value for choice in BankTransaction.TransactionType}
    if transaction_type not in valid_types:
        messages.error(request, "Invalid transaction type.")
        return _redirect_to_insurance_detail(org, tab="banking", request=request)

    try:
        tx = BankTransaction(
            bank_account=account,
            transaction_type=transaction_type,
            amount=Decimal(amount or "0.00"),
            category=category,
            description=description,
            date=date or timezone.now().date(),
            insurance_company=company,
        )
        uploaded = request.FILES.get("attachment")
        if uploaded:
            tx.attachment = uploaded
        tx.save()
        messages.success(request, "Transaction recorded.")
    except Exception as e:
        messages.error(request, f"Error: {e}")
        
    return _redirect_to_insurance_detail(org, tab="banking", request=request)


@login_required
@require_POST
def edit_bank_transaction(request, transaction_id):
    from .models import BankTransaction, BankAccount, InsuranceCompany
    organizations = _get_user_organizations(request)
    transaction = get_object_or_404(
        BankTransaction,
        id=transaction_id,
        bank_account__organization__in=organizations,
    )
    org = transaction.bank_account.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)

    account_id = request.POST.get("bank_account")
    if account_id:
        account = get_object_or_404(BankAccount, id=account_id, organization=org)
        transaction.bank_account = account

    transaction_type = request.POST.get("transaction_type", "").strip()
    valid_types = {choice.value for choice in BankTransaction.TransactionType}
    if transaction_type in valid_types:
        transaction.transaction_type = transaction_type

    amount = request.POST.get("amount", "").strip()
    if amount:
        try:
            transaction.amount = Decimal(amount)
        except Exception:
            messages.error(request, "Invalid amount.")
            return _redirect_to_insurance_detail(org, tab="banking", request=request)

    category = request.POST.get("category", "").strip()
    if category:
        transaction.category = category

    if "description" in request.POST:
        transaction.description = request.POST.get("description", "").strip()

    date = request.POST.get("date", "").strip()
    if date:
        transaction.date = date

    company_id = request.POST.get("insurance_company", "").strip()
    if company_id:
        transaction.insurance_company = get_object_or_404(
            InsuranceCompany, id=company_id, organization=org
        )
    elif "insurance_company" in request.POST:
        transaction.insurance_company = None

    if request.POST.get("clear_attachment") == "1":
        if transaction.attachment:
            transaction.attachment.delete(save=False)
        transaction.attachment = None
    uploaded = request.FILES.get("attachment")
    if uploaded:
        if transaction.attachment:
            transaction.attachment.delete(save=False)
        transaction.attachment = uploaded

    try:
        transaction.save()
        messages.success(request, "Transaction updated.")
    except Exception as e:
        messages.error(request, f"Error: {e}")
    return _redirect_to_insurance_detail(org, tab="banking", request=request)


@login_required
def delete_bank_transaction(request, transaction_id):
    from .models import BankTransaction
    organizations = _get_user_organizations(request)
    transaction = get_object_or_404(
        BankTransaction, 
        id=transaction_id, 
        bank_account__organization__in=organizations
    )
    org = transaction.bank_account.organization
    membership = membership_for_org(request.user, org)
    is_owner = is_org_owner(request.user, org, membership)
    _require_insurance_finance(request, org, membership=membership, is_owner=is_owner)
    org = transaction.bank_account.organization
    transaction.delete()
    messages.success(request, "Transaction deleted.")
    return _redirect_to_insurance_detail(org, tab="banking", request=request)


@login_required
def export_insurance_report_pdf(request):
    from .models import InsurancePolicy, InsuranceCompany, BankTransaction
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    
    organizations = _get_user_organizations(request)
    active_org_id = request.session.get('active_org_id')
    org = get_object_or_404(organizations, id=active_org_id)
        
    start_date_str = request.GET.get("start_date")
    end_date_str = request.GET.get("end_date")
    
    policies = InsurancePolicy.objects.filter(organization=org).select_related("client", "insurance_company")
    
    if start_date_str:
        policies = policies.filter(start_date__gte=start_date_str)
    if end_date_str:
        policies = policies.filter(start_date__lte=end_date_str)
        
    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="insurance-report-{org.id}.pdf"'
    
    pdf = canvas.Canvas(response, pagesize=A4)
    width, height = A4
    margin_x = 40
    content_width = width - (margin_x * 2)
    y = height - 60
    
    pdf.setFillColorRGB(0.06, 0.24, 0.47)
    pdf.roundRect(margin_x, y - 40, content_width, 60, 8, fill=1, stroke=0)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawCentredString(width / 2, y - 8, f"{org.name} - Insurance & Commission Report")
    pdf.setFont("Helvetica", 9)
    date_range_label = f"Range: {start_date_str or 'All Time'} to {end_date_str or 'All Time'}"
    pdf.drawCentredString(width / 2, y - 24, date_range_label)
    
    y -= 80
    pdf.setFillColorRGB(0.1, 0.1, 0.1)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin_x, y, "Operational Metrics Summary:")
    
    # Convert querysets to lists to safely mutate Python attributes
    policies_list = list(policies)
    
    # Calculate adjusted unearned commissions using the same distribution logic
    insurance_companies = InsuranceCompany.objects.filter(organization=org)
    all_inactive_policies = InsurancePolicy.objects.filter(
        organization=org,
        stage__in=InsurancePolicy.BOUND_STAGES,
        status="inactive"
    ).order_by('inactive_date', 'id')
    
    # Pre-fetch all bank transactions for the company (both income and expense)
    refunds = BankTransaction.objects.filter(
        insurance_company__in=insurance_companies
    )
    if start_date_str:
        refunds = refunds.filter(date__gte=start_date_str)
    if end_date_str:
        refunds = refunds.filter(date__lte=end_date_str)
        
    adjusted_unearned_map = {}
    for company in insurance_companies:
        company_refunds = list(refunds.filter(insurance_company=company))
        company_refunded = refund_total(company_refunds)

        comp_inactive = list(all_inactive_policies.filter(insurance_company=company))
        if start_date_str:
            comp_inactive = [p for p in comp_inactive if p.start_date and str(p.start_date) >= start_date_str]
        if end_date_str:
            comp_inactive = [p for p in comp_inactive if p.start_date and str(p.start_date) <= end_date_str]

        company_adjusted = build_adjusted_unearned_map(comp_inactive, company_refunded)
        adjusted_unearned_map.update(company_adjusted)
                
    from .insurance_commissions import policy_refund_owed

    for p in policies_list:
        if p.stage in InsurancePolicy.BOUND_STAGES and p.status == "inactive":
            p.unearned_commission = adjusted_unearned_map.get(
                p.id, policy_refund_owed(p)
            )
            
    active_policies_list = [p for p in policies_list if p.stage in InsurancePolicy.BOUND_STAGES and p.status == "active"]
    inactive_policies_list = [p for p in policies_list if p.stage in InsurancePolicy.BOUND_STAGES and p.status == "inactive"]
    
    tot_premium = sum((p.premium or 0) for p in active_policies_list)
    tot_commission = sum((p.commission_amount or 0) for p in active_policies_list)
    tot_unearned = sum((p.unearned_commission or 0) for p in inactive_policies_list)
    
    y -= 18
    pdf.setFont("Helvetica", 9)
    pdf.drawString(margin_x, y, f"Active Policies: {len(active_policies_list)}")
    pdf.drawString(margin_x + 150, y, f"Total Active Premiums: ${tot_premium:,.2f}")
    pdf.drawString(margin_x + 350, y, f"Total Active Commissions: ${tot_commission:,.2f}")
    
    y -= 14
    pdf.drawString(margin_x, y, f"Inactive Policies: {len(inactive_policies_list)}")
    pdf.drawString(margin_x + 150, y, f"Total Unearned Commissions (Due back): ${tot_unearned:,.2f}")
    
    y -= 30
    pdf.setFillColorRGB(0.9, 0.9, 0.95)
    pdf.rect(margin_x, y - 4, content_width, 16, fill=1, stroke=0)
    pdf.setFillColorRGB(0.06, 0.24, 0.47)
    pdf.setFont("Helvetica-Bold", 8)
    
    cols = [
        ("Client", 110),
        ("Policy #", 80),
        ("Company", 90),
        ("Premium", 60),
        ("Rate", 45),
        ("Comm Amount", 70),
        ("Status", 55),
    ]
    
    current_x = margin_x + 4
    for title, w in cols:
        pdf.drawString(current_x, y, title)
        current_x += w
        
    y -= 4
    pdf.setFillColorRGB(0.1, 0.1, 0.1)
    pdf.setFont("Helvetica", 8)
    
    for p in policies_list:
        y -= 16
        if y < 40:
            pdf.showPage()
            y = height - 60
            pdf.setFont("Helvetica-Bold", 8)
            pdf.setFillColorRGB(0.06, 0.24, 0.47)
            pdf.setFillColorRGB(0.9, 0.9, 0.95)
            pdf.rect(margin_x, y - 4, content_width, 16, fill=1, stroke=0)
            pdf.setFillColorRGB(0.06, 0.24, 0.47)
            current_x = margin_x + 4
            for title, w in cols:
                pdf.drawString(current_x, y, title)
                current_x += w
            y -= 20
            pdf.setFillColorRGB(0.1, 0.1, 0.1)
            pdf.setFont("Helvetica", 8)
            
        current_x = margin_x + 4
        client_name = p.client.name if p.client else "N/A"
        if len(client_name) > 22:
            client_name = client_name[:20] + ".."
            
        pdf.drawString(current_x, y, client_name)
        current_x += 110
        pdf.drawString(current_x, y, p.policy_number)
        current_x += 80
        pdf.drawString(current_x, y, p.insurance_company.name if p.insurance_company else "N/A")
        current_x += 90
        pdf.drawString(current_x, y, f"${p.premium:,.2f}")
        current_x += 60
        pdf.drawString(current_x, y, f"{p.commission_rate}%")
        current_x += 45
        pdf.drawString(current_x, y, f"${p.commission_amount:,.2f}")
        current_x += 70
        
        status_label = f"{p.stage.upper()} / {p.status.upper()}"
        if p.stage in InsurancePolicy.BOUND_STAGES and p.status == "inactive":
            status_label += f" (${p.unearned_commission:,.2f} unearned)"
        pdf.drawString(current_x, y, status_label)
        
    pdf.save()
    return response


@login_required
def export_insurance_ledger_pdf(request):
    """Branded payment general ledger for Insurance Space (carrier evidence)."""
    from .insurance_ledger_pdf import parse_ledger_filters, render_insurance_ledger_pdf

    organizations = _get_user_organizations(request)
    active_org_id = request.session.get("active_org_id")
    org = get_object_or_404(organizations, id=active_org_id)
    start, end, company_id, method = parse_ledger_filters(request)
    prepared_by = request.user.get_full_name() or request.user.username
    pdf_bytes = render_insurance_ledger_pdf(
        org,
        start=start,
        end=end,
        company_id=company_id,
        method=method,
        prepared_by=prepared_by,
    )
    start_label = start.isoformat() if start else "all"
    end_label = end.isoformat() if end else "all"
    filename = f"insurance-payment-ledger-{org.id}-{start_label}-to-{end_label}.pdf"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    return response


# ─────────────────────────────────────────────────────────────────────────────
# INSURANCE COMPANY DETAIL PAGE
# ─────────────────────────────────────────────────────────────────────────────

@login_required
@login_required
def insurance_company_ledger_fragment(request, company_id):
    from .models import InsuranceCompany

    company = get_object_or_404(InsuranceCompany, id=company_id)
    if not OrganizationMembership.objects.filter(
        user=request.user,
        organization=company.organization,
        is_active=True,
    ).exists():
        deny_access()
    transactions = company.transactions.select_related("bank_account").order_by(
        "-date", "-created_at"
    )[:150]
    return render(request, "core/partials/company_ledger_table.html", {
        "transactions": transactions,
    })


@login_required
def insurance_company_detail(request, company_id):
    from .models import InsuranceCompany, InsurancePolicy, InsuranceCompanyDocument, BankTransaction
    organizations = _get_user_organizations(request)
    company = get_object_or_404(InsuranceCompany, id=company_id, organization__in=organizations)
    active_org = company.organization

    # Permission check
    membership = None
    if not request.user.is_superuser:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=active_org, is_active=True
        ).first()
        if not membership:
            deny_access("Access denied.")
    is_owner = request.user.is_superuser or bool(
        membership and membership.role == OrganizationMembership.Role.OWNER
    )
    _require_insurance_finance(request, active_org, membership=membership, is_owner=is_owner)

    # Policy filters
    search_query = request.GET.get("q", "").strip()
    stage_filter = request.GET.get("stage", "").strip()
    status_filter = request.GET.get("status", "").strip()
    type_filter = request.GET.get("insurance_type", "").strip()
    source_filter = request.GET.get("source", "").strip()
    business_type_filter = request.GET.get("business_type", "").strip()
    agent_filter = request.GET.get("agent", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    min_premium = request.GET.get("min_premium", "").strip()
    max_premium = request.GET.get("max_premium", "").strip()

    policies = InsurancePolicy.objects.filter(
        organization=active_org, insurance_company=company
    ).select_related("client", "added_by")

    if search_query:
        policies = filter_policies_by_search(policies, search_query)
    if stage_filter:
        policies = filter_policies_by_stage(policies, stage_filter)
    if status_filter:
        policies = policies.filter(status=status_filter)
    if type_filter:
        policies = policies.filter(insurance_type=type_filter)
    if source_filter:
        policies = policies.filter(source=source_filter)
    if business_type_filter:
        policies = policies.filter(business_type=business_type_filter)
    if agent_filter.isdigit():
        policies = policies.filter(added_by_id=agent_filter)
    if date_from or date_to:
        policies = filter_policies_by_quote_dates(
            policies, _filter_date(date_from), _filter_date(date_to)
        )
    if min_premium:
        try:
            policies = policies.filter(premium__gte=Decimal(min_premium))
        except Exception:
            pass
    if max_premium:
        try:
            policies = policies.filter(premium__lte=Decimal(max_premium))
        except Exception:
            pass

    # Pagination for policies
    policy_page_num = request.GET.get("page", 1)
    policy_paginator = Paginator(policies, 15)
    try:
        policies_page = policy_paginator.page(policy_page_num)
    except Exception:
        policies_page = policy_paginator.page(1)
    for p in policies_page:
        p.commission_earned_part, p.commission_unearned_part = policy_commission_split(p)

    # Metrics
    all_policies = InsurancePolicy.objects.filter(organization=active_org, insurance_company=company)
    active_count = all_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES, status="active").count()
    quote_count = all_policies.filter(stage__in=InsurancePolicy.QUOTE_STAGES).count()
    bound_count = all_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES).count()
    inactive_count = all_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES, status="inactive").count()
    pending_count = all_policies.filter(status="pending").count()
    rejected_count = all_policies.filter(status="rejected").count()
    all_policies_list = list(all_policies)
    total_premium = sum((p.premium or 0) for p in all_policies_list if p.stage in InsurancePolicy.BOUND_STAGES and p.status == "active")

    # Documents
    documents = InsuranceCompanyDocument.objects.filter(insurance_company=company)

    # Bank transactions for this company
    company_transactions = BankTransaction.objects.filter(
        insurance_company=company
    ).select_related("bank_account").order_by("-date", "-created_at")
    company_transactions_list = list(company_transactions)

    commission_summary = company_commission_summary(all_policies_list, company_transactions_list)
    total_commission = commission_summary["earned_commission"]
    total_received_commission = commission_summary["received_commission"]
    total_unearned = commission_summary["unearned_commission"]

    # Bank accounts for deposit modal
    from .models import BankAccount
    bank_accounts = BankAccount.objects.filter(organization=active_org)

    import json
    income_categories = json.dumps(["Insurance Premium Receipt", "Commission Payment", "Producer Repayment", "Interest", "Other Income"])
    expense_categories = json.dumps(["Rent", "Utilities", "Payroll", "Producer Commission", "Office Supplies", "Marketing", "Other Expense"])

    # Insurance agents for agent filter
    insurance_agents = OrganizationMembership.objects.filter(
        organization=active_org,
        can_deal_with_insurance=True,
        is_active=True,
        user__is_active=True
    ).select_related("user")

    membership = membership_for_org(request.user, active_org)
    is_owner = is_org_owner(request.user, active_org, membership)
    can_manage_commission = can_manage_insurance_finance(
        request.user, active_org, membership=membership, is_owner=is_owner
    )

    from .insurance_company_license import company_license_status, sync_company_license_alerts

    try:
        sync_company_license_alerts(company)
    except Exception:
        pass
    license_status = company_license_status(company)

    return render(request, "core/insurance_company_detail.html", {
        "company": company,
        "active_org": active_org,
        "policies_page": policies_page,
        "documents": documents,
        "company_transactions": company_transactions,
        "bank_accounts": bank_accounts,
        "active_count": active_count,
        "quote_count": quote_count,
        "bound_count": bound_count,
        "inactive_count": inactive_count,
        "pending_count": pending_count,
        "rejected_count": rejected_count,
        "total_premium": total_premium,
        "total_commission": total_commission,
        "total_received_commission": total_received_commission,
        "total_unearned": total_unearned,
        "insurance_agents": insurance_agents,
        "income_categories": income_categories,
        "expense_categories": expense_categories,
        "insurance_space_id": _get_insurance_space_id(active_org),
        # Filter persistence
        "search_query": search_query,
        "stage_filter": stage_filter,
        "status_filter": status_filter,
        "type_filter": type_filter,
        "source_filter": source_filter,
        "business_type_filter": business_type_filter,
        "agent_filter": agent_filter,
        "date_from": date_from,
        "date_to": date_to,
        "min_premium": min_premium,
        "max_premium": max_premium,
        "policies_query_string": _query_string_without_page(request),
        "insurance_source_choices": INSURANCE_SOURCE_CHOICES,
        "can_manage_commission": can_manage_commission,
        "license_status": license_status,
        "broker_arrangement_choices": InsuranceCompany.BrokerArrangement.choices,
        "org_wholesalers": company.organization.insurance_wholesalers.all(),
        "company_wholesalers": list(company.wholesalers.all()),
        "company_wholesaler_ids": set(company.wholesalers.values_list("id", flat=True)),
    })


@login_required
@require_POST
def toggle_policy_commission_received(request, policy_id):
    from django.http import JsonResponse
    from .models import InsurancePolicy, BankTransaction

    policy = get_object_or_404(
        InsurancePolicy.objects.select_related("insurance_company", "organization"),
        id=policy_id,
    )
    organizations = _get_user_organizations(request)
    if not organizations.filter(id=policy.organization_id).exists():
        return JsonResponse({"ok": False, "error": "Access denied."}, status=403)

    if not request.user.is_superuser:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=policy.organization, is_active=True
        ).first()
        is_owner = bool(
            membership and membership.role == OrganizationMembership.Role.OWNER
        )
        if not can_manage_insurance_finance(
            request.user, policy.organization, membership=membership, is_owner=is_owner
        ):
            return JsonResponse({"ok": False, "error": "Access denied."}, status=403)

    received = request.POST.get("received") in ("1", "true", "on", "yes")
    if received and policy.stage not in InsurancePolicy.BOUND_STAGES:
        return JsonResponse(
            {"ok": False, "error": "Only bound policies can be marked as received."}, status=400
        )
    policy.commission_received = received
    policy.save(update_fields=["commission_received", "updated_at"])
    policy_earned, policy_unearned = policy_commission_split(policy)

    all_policies = list(
        InsurancePolicy.objects.filter(
            organization=policy.organization,
            insurance_company=policy.insurance_company,
        )
    )
    company_transactions = list(
        BankTransaction.objects.filter(insurance_company=policy.insurance_company)
    )
    summary = company_commission_summary(all_policies, company_transactions)

    return JsonResponse({
        "ok": True,
        "commission_received": received,
        "received_commission": f"{summary['received_commission']:.2f}",
        "earned_commission": f"{summary['earned_commission']:.2f}",
        "unearned_commission": f"{summary['unearned_commission']:.2f}",
        "policy_earned": f"{policy_earned:.2f}",
        "policy_unearned": f"{policy_unearned:.2f}",
    })


def _get_insurance_space_id(org):
    from .models import Space
    space = Space.objects.filter(organization=org, key="insurance").first()
    return space.id if space else 0


@login_required
@require_POST
def insurance_company_upload_document(request, company_id):
    from .models import InsuranceCompany, InsuranceCompanyDocument
    organizations = _get_user_organizations(request)
    company = get_object_or_404(InsuranceCompany, id=company_id, organization__in=organizations)

    title = request.POST.get("title", "").strip()
    document_date = request.POST.get("document_date", "") or None
    uploaded_file = request.FILES.get("document")

    if not uploaded_file:
        messages.error(request, "Please select a file to upload.")
        return redirect_back(request, f"/dashboard/spaces/insurance/company/{company.id}/")

    try:
        InsuranceCompanyDocument.objects.create(
            insurance_company=company,
            title=title,
            document=uploaded_file,
            document_date=document_date or None,
        )
        messages.success(request, "Document uploaded successfully.")
    except Exception as e:
        messages.error(request, f"Upload error: {e}")

    return redirect_back(request, f"/dashboard/spaces/insurance/company/{company.id}/")


@login_required
def insurance_company_delete_document(request, doc_id):
    from .models import InsuranceCompanyDocument
    organizations = _get_user_organizations(request)
    doc = get_object_or_404(InsuranceCompanyDocument, id=doc_id, insurance_company__organization__in=organizations)
    company_id = doc.insurance_company_id
    try:
        import os
        if doc.document and os.path.isfile(doc.document.path):
            os.remove(doc.document.path)
    except Exception:
        pass
    doc.delete()
    messages.success(request, "Document deleted.")
    return redirect_back(request, f"/dashboard/spaces/insurance/company/{company_id}/")


# ─────────────────────────────────────────────────────────────────────────────
# INSURANCE AGENT DETAIL PAGE
# ─────────────────────────────────────────────────────────────────────────────

@login_required
def insurance_agent_detail(request, user_id):
    from django.contrib.auth import get_user_model
    from .models import InsurancePolicy, InsuranceCompany
    import calendar as _calendar
    User = get_user_model()
    organizations = _get_user_organizations(request)

    agent = get_object_or_404(User, id=user_id, is_active=True)

    # Determine active org from session
    active_org_id = request.session.get("active_org_id")
    active_org = None
    if active_org_id:
        active_org = organizations.filter(id=active_org_id).first()
    if not active_org:
        active_org = organizations.filter(
            memberships__user=agent,
            memberships__is_active=True
        ).first()
    if not active_org:
        deny_access("No organization context found.")

    # Prefer unified agent profile unless explicitly staying on CRM table view
    if request.GET.get("from_profile") != "1" and request.GET.get("crm") != "1":
        mem = OrganizationMembership.objects.filter(
            user=agent, organization=active_org, is_active=True
        ).first()
        if mem:
            qs = request.GET.copy()
            qs["tab"] = "insurance"
            return redirect(f"{reverse('agent-profile', args=[mem.id])}?{qs.urlencode()}")

    # Permission check
    if not request.user.is_superuser:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=active_org, is_active=True
        ).first()
        if not membership:
            deny_access("Access denied.")

    # ── Period Auditing ──────────────────────────────────────────────────────
    today = timezone.localdate()
    period = request.GET.get("period", "today").strip()
    custom_from_str = request.GET.get("date_from", "").strip()
    custom_to_str = request.GET.get("date_to", "").strip()

    audit_start = None
    audit_end = None

    if period == "today":
        audit_start = today
        audit_end = today
    elif period == "month":
        audit_start = today.replace(day=1)
        audit_end = today.replace(day=_calendar.monthrange(today.year, today.month)[1])
    elif period == "year":
        audit_start = today.replace(month=1, day=1)
        audit_end = today.replace(month=12, day=31)
    elif period == "custom" and custom_from_str and custom_to_str:
        try:
            from django.utils import timezone as tz
            audit_start = tz.datetime.strptime(custom_from_str, "%Y-%m-%d").date()
            audit_end = tz.datetime.strptime(custom_to_str, "%Y-%m-%d").date()
        except Exception:
            audit_start = today
            audit_end = today
    # period == "all" leaves audit_start/audit_end as None (no date filter)

    # All agent policies (unfiltered by date – used for lifetime metrics)
    all_agent_policies = InsurancePolicy.objects.filter(
        organization=active_org, added_by=agent
    ).select_related("client", "insurance_company")

    # Period-scoped policies (for auditing metrics) — match Insurance Space agent auditing
    if audit_start and audit_end:
        period_policies = filter_policies_by_quote_period(all_agent_policies, audit_start, audit_end)
    else:
        period_policies = all_agent_policies

    # ── CRM Table Filters ─────────────────────────────────────────────────────
    search_query = request.GET.get("q", "").strip()
    stage_filter = request.GET.get("stage", "").strip()
    status_filter = request.GET.get("status", "").strip()
    type_filter = request.GET.get("insurance_type", "").strip()
    source_filter = request.GET.get("source", "").strip()
    business_type_filter = request.GET.get("business_type", "").strip()
    company_filter = request.GET.get("insurance_company", "").strip()
    table_date_from = request.GET.get("tbl_date_from", "").strip()
    table_date_to = request.GET.get("tbl_date_to", "").strip()

    policies = all_agent_policies
    if search_query:
        policies = filter_policies_by_search(policies, search_query)
    if stage_filter:
        policies = filter_policies_by_stage(policies, stage_filter)
    if status_filter:
        policies = policies.filter(status=status_filter)
    if type_filter:
        policies = policies.filter(insurance_type=type_filter)
    if source_filter:
        policies = policies.filter(source=source_filter)
    if business_type_filter:
        policies = policies.filter(business_type=business_type_filter)
    if company_filter:
        policies = policies.filter(insurance_company_id=company_filter)
    if table_date_from or table_date_to:
        policies = filter_policies_by_quote_dates(
            policies, _filter_date(table_date_from), _filter_date(table_date_to)
        )

    # Pagination
    page_num = request.GET.get("page", 1)
    paginator = Paginator(policies, 15)
    try:
        policies_page = paginator.page(page_num)
    except Exception:
        policies_page = paginator.page(1)

    # ── Period Metrics ────────────────────────────────────────────────────────
    bound_policies_period = period_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES)
    active_policies_period = period_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES, status="active")
    inactive_policies_period = period_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES, status="inactive")
    pending_policies_period = period_policies.filter(status="pending")
    rejected_policies_period = period_policies.filter(status="rejected")

    quote_count = period_policies.filter(stage__in=InsurancePolicy.QUOTE_STAGES).count()
    bound_count = bound_policies_period.count()
    active_count = active_policies_period.count()
    inactive_count = inactive_policies_period.count()
    pending_count = pending_policies_period.count()
    rejected_count = rejected_policies_period.count()

    total_premium = sum((p.premium or 0) for p in active_policies_period)
    total_commission = sum((p.commission_amount or 0) for p in bound_policies_period)
    total_broker_fees = sum((p.broker_fee or 0) for p in bound_policies_period)
    total_profit = total_commission + total_broker_fees
    conversion_rate = (bound_count / (quote_count + bound_count) * 100) if (quote_count + bound_count) > 0 else 0

    insurance_companies = InsuranceCompany.objects.filter(organization=active_org)
    insurance_space_id = _get_insurance_space_id(active_org)

    # Portal workboard: tasks + progress + activity for insurance agents
    agent_membership = OrganizationMembership.objects.filter(
        user=agent,
        organization=active_org,
        is_active=True,
        can_deal_with_insurance=True,
    ).select_related("organization", "user").first()
    portal_workboard = None
    monthly_attendance = None
    can_owner_assign_tasks = False
    assign_form = None
    if agent_membership:
        from .agent_portal_services import agent_workboard_payload, owner_can_review_agent, monthly_attendance_for_membership
        from .agent_portal_forms import AgentTaskAssignForm

        portal_workboard = agent_workboard_payload(agent_membership)
        monthly_attendance = monthly_attendance_for_membership(agent_membership)
        viewer = OrganizationMembership.objects.filter(
            user=request.user,
            organization=active_org,
            is_active=True,
            role=OrganizationMembership.Role.OWNER,
        ).first()
        can_owner_assign_tasks = owner_can_review_agent(viewer, agent_membership)
        if can_owner_assign_tasks:
            assign_form = AgentTaskAssignForm(
                organization=active_org,
                fixed_assignee=agent_membership,
            )

    return render(request, "core/insurance_agent_detail.html", {
        "agent": agent,
        "active_org": active_org,
        "insurance_space_id": insurance_space_id,
        "policies_page": policies_page,
        "insurance_companies": insurance_companies,
        "agent_membership": agent_membership,
        "portal_workboard": portal_workboard,
        "monthly_attendance": monthly_attendance,
        "can_owner_assign_tasks": can_owner_assign_tasks,
        "assign_form": assign_form,
        # Period auditing
        "period": period,
        "audit_start": audit_start,
        "audit_end": audit_end,
        "custom_from_str": custom_from_str,
        "custom_to_str": custom_to_str,
        # Metrics
        "quote_count": quote_count,
        "bound_count": bound_count,
        "active_count": active_count,
        "inactive_count": inactive_count,
        "pending_count": pending_count,
        "rejected_count": rejected_count,
        "total_premium": total_premium,
        "total_commission": total_commission,
        "total_broker_fees": total_broker_fees,
        "total_profit": total_profit,
        "conversion_rate": conversion_rate,
        # Filter persistence
        "search_query": search_query,
        "stage_filter": stage_filter,
        "status_filter": status_filter,
        "type_filter": type_filter,
        "source_filter": source_filter,
        "business_type_filter": business_type_filter,
        "company_filter": company_filter,
        "table_date_from": table_date_from,
        "table_date_to": table_date_to,
        "policies_query_string": _query_string_without_page(request, extra={"period": period}),
        "insurance_source_choices": INSURANCE_SOURCE_CHOICES,
    })


@login_required
@require_POST
def add_knowledge_material(request, space_id):
    from .models import Space, KnowledgeHubMaterial, OrganizationMembership
    organizations = _get_user_organizations(request)
    space = get_object_or_404(Space, id=space_id, organization__in=organizations)
    
    # Check if user is owner, superuser, or has can_manage_knowledge_hub
    can_manage = False
    if request.user.is_superuser:
        can_manage = True
    else:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=space.organization, is_active=True
        ).first()
        if membership:
            is_owner = (membership.role == OrganizationMembership.Role.OWNER)
            has_space_access = membership.accessible_spaces.filter(id=space.id).exists()
            can_manage = is_owner or (membership.can_manage_knowledge_hub and has_space_access)

    if not can_manage:
        deny_access("You do not have permission to add training materials.")
        
    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "").strip()
    step_number = request.POST.get("step_number", "1").strip()
    external_url = request.POST.get("external_url", "").strip()
    roadmap_name = request.POST.get("roadmap_name", "General Roadmap").strip() or "General Roadmap"
    parent_id = request.POST.get("parent_id", "").strip()
    
    try:
        step_number = int(step_number)
    except ValueError:
        step_number = 1
        
    file_attachment = request.FILES.get("file")
    
    if not title:
        messages.error(request, "Material title is required.")
        return redirect("inventory-detail", inventory_id=space.id)
    
    parent_obj = None
    if parent_id:
        try:
            parent_obj = KnowledgeHubMaterial.objects.get(id=int(parent_id), space=space)
        except (KnowledgeHubMaterial.DoesNotExist, ValueError):
            parent_obj = None
        
    KnowledgeHubMaterial.objects.create(
        space=space,
        parent=parent_obj,
        roadmap_name=roadmap_name if not parent_obj else parent_obj.roadmap_name,
        title=title,
        description=description,
        step_number=step_number,
        external_url=external_url,
        file=file_attachment
    )
    messages.success(request, f"Successfully added '{title}' to '{roadmap_name}'.")
    return redirect("inventory-detail", inventory_id=space.id)


@login_required
@require_POST
def delete_knowledge_material(request, material_id):
    from .models import KnowledgeHubMaterial, OrganizationMembership
    material = get_object_or_404(KnowledgeHubMaterial, id=material_id)
    space = material.space
    
    # Check if user is owner, superuser, or has can_manage_knowledge_hub
    can_manage = False
    if request.user.is_superuser:
        can_manage = True
    else:
        membership = OrganizationMembership.objects.filter(
            user=request.user, organization=space.organization, is_active=True
        ).first()
        if membership:
            is_owner = (membership.role == OrganizationMembership.Role.OWNER)
            has_space_access = membership.accessible_spaces.filter(id=space.id).exists()
            can_manage = is_owner or (membership.can_manage_knowledge_hub and has_space_access)

    if not can_manage:
        deny_access("You do not have permission to delete training materials.")
        
    title = material.title
    material.delete()
    messages.success(request, f"Deleted material '{title}'.")
    return redirect("inventory-detail", inventory_id=space.id)


