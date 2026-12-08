"""Live numbers an AI employee may read. Counts and short labels only."""

from __future__ import annotations

from django.db import models
from django.db.models import Count
from django.utils import timezone


def _count(qs):
    return qs.count()


def company_rate_line(organization, company_id: int) -> str:
    """The rate already filed on the newest quote for one insurance company."""
    from .insurance_desk_models import InsuranceQuoteOption
    from .models import InsuranceCompany

    company = InsuranceCompany.objects.filter(organization=organization, id=company_id).first()
    if company is None:
        return "This company is not on file for this office."
    found = newest_quote(organization)
    if not found:
        return f"No quote is on file yet, so I have no {company.name} rate. I do not log into the carrier."
    lead = found["lead"]
    option = (
        InsuranceQuoteOption.objects.filter(lead=lead)
        .filter(models.Q(company=company) | models.Q(carrier_name__iexact=company.name))
        .order_by("-id")
        .first()
    )
    if option is None or not option.term_premium:
        return (
            f"No {company.name} rate is filed on the newest quote ({lead.client_name}, stage {lead.stage}). "
            "Run that company in the quote engine, then ask me again. I do not log into the carrier."
        )
    return (
        f"{company.name} rate on the newest quote ({lead.client_name}): "
        f"${option.term_premium} for {option.term_months} months. Decision {option.decision}."
    )


def desk_brief(organization, department_code: str, role_code: str = "", message: str = "", context: str = "") -> str:
    if (role_code or "").startswith("carrier_rate_"):
        raw = role_code.rsplit("_", 1)[-1]
        if raw.isdigit():
            try:
                return company_rate_line(organization, int(raw))
            except Exception:
                return "I could not read that company's rate just now. Nothing was changed."
    code = (department_code or "").upper()
    if code == "K":
        from .hq_finance import finance_audit

        try:
            return finance_audit(organization, message, role_code, context=context)
        except Exception:
            return "I could not read the finance desk just now. Nothing was changed."
    reader = _READERS.get(code, _office_counts)
    try:
        return reader(organization)
    except Exception:
        return "I could not read that desk just now. Nothing was changed."


def _office_counts(organization) -> str:
    from .hq_models import HqDepartment, HqWorkforceMember

    divisions = _count(HqDepartment.objects.filter(organization=organization, is_active=True))
    people = _count(
        HqWorkforceMember.objects.filter(organization=organization, kind=HqWorkforceMember.Kind.AI, is_active=True)
    )
    return f"{divisions} active divisions. {people} AI employees are seated. No customer list is included in this briefing."


def newest_quote(organization):
    """The most recently added quote lead, plus its latest runner job if one exists."""
    from .models import InsuranceQuoteLead
    from .quote_engine_models import QuoteEngineJob

    lead = (
        InsuranceQuoteLead.objects.filter(organization=organization)
        .order_by("-created_at", "-id")
        .first()
    )
    if lead is None:
        return None
    job = QuoteEngineJob.objects.filter(lead=lead).order_by("-created_at", "-id").first()
    return {"lead": lead, "job": job}


def refresh_newest_quote(organization):
    """Keep the newest added quote as the working file the office reads."""
    found = newest_quote(organization)
    if not found:
        return None
    lead = found["lead"]
    lead.save(update_fields=["updated_at"])
    return found


def _newest_quote_sentence(organization) -> str:
    found = newest_quote(organization)
    if not found:
        return ""
    lead = found["lead"]
    line = (
        f" Newest quote on file: {lead.client_name}, stage {lead.stage}, "
        f"type {lead.insurance_type or 'unspecified'}."
    )
    job = found["job"]
    if job:
        carrier = f" on {job.carrier_key}" if job.carrier_key else ""
        line += f" Latest runner job is {job.status}{carrier}."
    return line


def _sales(organization) -> str:
    from .models import InsuranceQuoteLead

    rows = (
        InsuranceQuoteLead.objects.filter(organization=organization)
        .values("stage")
        .annotate(total=Count("id"))
        .order_by("stage")
    )
    if not rows:
        return "Quote pipeline: no leads are stored for this office."
    parts = [f"{row['stage'] or 'unset'} {row['total']}" for row in rows]
    newest = list(
        InsuranceQuoteLead.objects.filter(organization=organization)
        .order_by("-created_at", "-id")
        .values_list("client_name", "stage")[:5]
    )
    names = ", ".join(f"{name} ({stage})" for name, stage in newest if name)
    extra = f" Newest files: {names}." if names else ""
    return "Quote pipeline by stage: " + "; ".join(parts) + "." + extra + _newest_quote_sentence(organization)


def _marketing(organization) -> str:
    from .models import EmailCampaign

    total = _count(EmailCampaign.objects.filter(organization=organization))
    drafts = _count(EmailCampaign.objects.filter(organization=organization, status="draft"))
    sent = _count(EmailCampaign.objects.filter(organization=organization, status="sent"))
    return f"Email campaigns stored: {total}. Drafts {drafts}. Sent {sent}. I do not publish or spend."


def _customers(organization) -> str:
    from .models import Client, ClientIntake

    clients = _count(Client.objects.filter(organization=organization))
    intakes = _count(ClientIntake.objects.filter(organization=organization))
    return f"Clients on file: {clients}. Intake records: {intakes}. I do not tell a customer they are covered."


def _policies(organization) -> str:
    from .models import InsurancePolicy

    total = _count(InsurancePolicy.objects.filter(organization=organization))
    quotes = _count(InsurancePolicy.objects.filter(organization=organization, stage="quote"))
    bound = _count(InsurancePolicy.objects.filter(organization=organization, stage="bound"))
    return (
        f"Policies stored: {total}. Stage quote {quotes}. Stage bound {bound}. "
        "I can describe the file. I do not change the stage."
        + _newest_quote_sentence(organization)
    )


def _renewals(organization) -> str:
    from .models import InsuranceRenewal

    open_count = _count(InsuranceRenewal.objects.filter(organization=organization, stage__in=("upcoming", "contacted", "requoting")))
    renewed = _count(InsuranceRenewal.objects.filter(organization=organization, stage="renewed"))
    return f"Open renewal cards: {open_count}. Renewed cards: {renewed}. I draft reminders. I do not send them."


def _tlc(organization) -> str:
    from .models import TLCInstallment, TLCPolicy

    policies = _count(TLCPolicy.objects.filter(organization=organization))
    unpaid = _count(TLCInstallment.objects.filter(policy__organization=organization, is_paid=False))
    return f"TLC policies: {policies}. Unpaid installments: {unpaid}. I do not mark an installment paid."


def _dmv(organization) -> str:
    from .models import ServiceRecord

    pending = _count(ServiceRecord.objects.filter(organization=organization, status="pending"))
    completed = _count(ServiceRecord.objects.filter(organization=organization, status="completed"))
    return f"Service records pending: {pending}. Completed: {completed}. I do not create a new service type."


def _finance(organization) -> str:
    from .models import DailyPaymentTransaction, Expense, InsuranceCommissionStatementLine

    payments = DailyPaymentTransaction.objects.filter(organization=organization)
    expenses = _count(Expense.objects.filter(organization=organization))
    unmatched = _count(
        InsuranceCommissionStatementLine.objects.filter(statement__organization=organization, status="unmatched")
    )
    uncleared = payments.filter(is_cleared=False)
    lines = [
        f"Daily payment rows: {_count(payments)}. Uncleared payments that need a review: {_count(uncleared)}.",
        f"Expenses: {expenses}. Unmatched commission lines: {unmatched}.",
    ]
    newest = uncleared.select_related("client").order_by("-transaction_date", "-id")[:6]
    for row in newest:
        lines.append(
            f"Review row: {row.transaction_date} ${row.amount} {row.get_payment_method_display()} — {row.client.name}."
        )
    lines.append("I do not clear a payment or change a commission amount.")
    return "\n".join(lines)


def _hr(organization) -> str:
    from .models import AgentAttendanceSession

    today = timezone.localdate()
    open_shifts = _count(
        AgentAttendanceSession.objects.filter(organization=organization, work_date=today, closed_at__isnull=True)
    )
    return f"Attendance shifts still open today: {open_shifts}. I do not create a login."


def _compliance(organization) -> str:
    from .models import AgencyLicense, InsuranceCompany

    today = timezone.localdate()
    licenses = _count(AgencyLicense.objects.filter(organization=organization, expiration_date__isnull=False, expiration_date__lte=today))
    companies = _count(
        InsuranceCompany.objects.filter(organization=organization, license_expiration_date__isnull=False, license_expiration_date__lte=today)
    )
    return (
        f"Agency license rows already past their date: {licenses}. "
        f"Carrier records past their license date: {companies}. This is a date check, not a legal status."
    )


def _markets(organization) -> str:
    from .models import InsuranceCompany, InsuranceQuoteOption

    companies = _count(InsuranceCompany.objects.filter(organization=organization))
    pending = _count(InsuranceQuoteOption.objects.filter(lead__organization=organization, decision="pending"))
    return (
        f"Carriers on file: {companies}. Quote options still pending: {pending}. "
        "I do not open a carrier login."
        + _newest_quote_sentence(organization)
    )


def _technology(organization) -> str:
    from .models import AutomationLog

    logs = _count(AutomationLog.objects.filter(organization=organization))
    return f"Automation log rows: {logs}. I do not change a server or a setting."


_READERS = {
    "A": _office_counts,
    "B": _sales,
    "C": _marketing,
    "D": _customers,
    "E": _policies,
    "F": _policies,
    "G": _tlc,
    "H": _dmv,
    "I": _policies,
    "J": _renewals,
    "K": _finance,
    "L": _hr,
    "M": _compliance,
    "N": _markets,
    "O": _technology,
}
