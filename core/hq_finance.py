"""Finance audit the HQ finance desks can read.

Insurance and DMV stay in separate blocks. A payment question stays on daily
payments. A premium, commission, or expense question reads that part of the
books. Nothing here clears a payment or changes a commission amount.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

from .daily_payments import payment_grand_total
from .insurance_commissions import company_commission_summary
from .insurance_space_metrics import filter_policies_by_quote_dates
from .models import InsurancePolicy

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def finance_audit(organization, message: str = "", role_code: str = "") -> str:
    today = timezone.localdate()
    start, end, label = _period(message or "", today)
    sides = _sides(message or "")
    topics = _topics(message or "", role_code)
    company = _named_company(organization, message or "")
    names = role_code != "financial_reporting_assistant"
    lines = [f"Audit window: {label}."]
    if topics == {"expenses"}:
        lines.append("Side: office expenses.")
    elif sides == ("insurance",):
        lines.append("Side: Insurance.")
    elif sides == ("dmv",):
        lines.append("Side: DMV.")
    else:
        lines.append("Side: Insurance and DMV. Each block is labeled.")
    if company is not None:
        lines.append(f"Company filter: {company.name}.")
    if "payments" in topics:
        if "insurance" in sides:
            lines.extend(_insurance_payments(organization, start, end, names))
        if "dmv" in sides:
            lines.extend(_dmv_payments(organization, start, end, names))
    if "premium" in topics or "commission" in topics:
        lines.extend(_insurance_books(organization, start, end, topics, company))
    if "commission" in topics:
        lines.extend(_commission_statements(organization, start, end, company))
    if "expenses" in topics:
        lines.extend(_expenses(organization, start, end))
        lines.append(_dmv_net_line(organization, start, end))
    lines.append("I do not clear a payment, change a commission amount, or save an expense.")
    return "\n".join(lines)


def _period(message: str, today: date):
    text = message.lower()
    found = re.findall(r"\d{4}-\d{2}-\d{2}", text)
    if len(found) >= 2:
        start = date.fromisoformat(found[0])
        end = date.fromisoformat(found[1])
        if end < start:
            start, end = end, start
        return start, end, f"{start.isoformat()} through {end.isoformat()}"
    if "all time" in text or "all-time" in text:
        return None, None, "all time"
    if "today" in text:
        return today, today, "today"
    if "yesterday" in text:
        day = today - timedelta(days=1)
        return day, day, "yesterday"
    if "last week" in text:
        this_week = today - timedelta(days=today.weekday())
        end = this_week - timedelta(days=1)
        return end - timedelta(days=6), end, "last week"
    if "this week" in text or re.search(r"\bweek\b", text):
        start = today - timedelta(days=today.weekday())
        return start, today, "this week"
    if "last month" in text:
        first = today.replace(day=1)
        end = first - timedelta(days=1)
        return end.replace(day=1), end, "last month"
    if "this year" in text or "year to date" in text or re.search(r"\byear\b", text):
        return date(today.year, 1, 1), today, "this year"
    for name, month in _MONTHS.items():
        if name in text:
            year = today.year
            if month > today.month:
                year -= 1
            start = date(year, month, 1)
            last = date(year, month, _month_last_day(year, month))
            return start, min(last, today) if year == today.year and month == today.month else last, name
    start = today.replace(day=1)
    return start, today, "this month"


def _month_last_day(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (date(year, month + 1, 1) - timedelta(days=1)).day


def _sides(message: str):
    text = message.lower()
    insurance = bool(re.search(r"\b(insurance|premium|policy|policies|commission|carrier|statement|unearned)\b", text))
    dmv = bool(re.search(r"\b(dmv|psb|registration|plate|plates|title)\b", text))
    if insurance and not dmv:
        return ("insurance",)
    if dmv and not insurance:
        return ("dmv",)
    return ("insurance", "dmv")


def _topics(message: str, role_code: str):
    text = message.lower()
    topics = set()
    if re.search(r"\b(payment|payments|daily|uncleared|cleared|cash|zelle|check|checks)\b", text):
        topics.add("payments")
    if re.search(r"\b(premium|premiums|written|company|carrier)\b", text):
        topics.add("premium")
    if re.search(r"\b(commission|statement|statements|unearned|inactive|return|returned|collected|uncollected)\b", text):
        topics.add("commission")
    if re.search(r"\b(expense|expenses)\b", text):
        topics.add("expenses")
    broad = bool(re.search(r"\b(audit|everything|overview|comprehensive|report)\b", text)) or text.strip() in {"finance", "how is finance"}
    if broad or not topics:
        if not topics and role_code == "commission_statement_matcher":
            return {"commission"}
        if not topics and role_code == "expense_categorization_assistant":
            return {"expenses"}
        if not topics and role_code == "payment_reconciliation_assistant":
            return {"payments"}
        return {"payments", "premium", "commission", "expenses"}
    return topics


def _named_company(organization, message: str):
    from .models import InsuranceCompany

    text = message.lower()
    match = None
    for company in InsuranceCompany.objects.filter(organization=organization).only("id", "name"):
        name = (company.name or "").strip().lower()
        if name and name in text and (match is None or len(name) > len(match.name)):
            match = company
    return match


def _between(qs, field: str, start, end):
    if start is not None:
        qs = qs.filter(**{f"{field}__gte": start})
    if end is not None:
        qs = qs.filter(**{f"{field}__lte": end})
    return qs


def _insurance_payments(organization, start, end, names: bool):
    from .models import DailyPaymentTransaction

    qs = _between(
        DailyPaymentTransaction.objects.filter(organization=organization),
        "transaction_date",
        start,
        end,
    )
    count = 0
    total = Decimal("0.00")
    methods: dict[str, Decimal] = {}
    for row in qs.iterator():
        count += 1
        grand = payment_grand_total(row)
        total += grand
        label = row.get_payment_method_display()
        methods[label] = methods.get(label, Decimal("0.00")) + grand
    uncleared = qs.filter(is_cleared=False)
    lines = [
        "Insurance.",
        (
            f"Insurance daily payments: {count} rows, collected {_dollars(total)}. "
            f"Uncleared in this window: {uncleared.count()}."
        ),
    ]
    if methods:
        lines.append(
            "Insurance payment methods: "
            + ", ".join(f"{name} {_dollars(amount)}" for name, amount in sorted(methods.items()))
            + "."
        )
    if names:
        newest = uncleared.select_related("client").order_by("-transaction_date", "-id")[:6]
        for row in newest:
            lines.append(
                f"Review row: {row.transaction_date} {_dollars(payment_grand_total(row))} "
                f"{row.get_payment_method_display()} — {row.client.name}. Not cleared."
            )
    if count == 0:
        lines.append("No insurance daily payments are in this window.")
    return lines


def _dmv_payments(organization, start, end, names: bool):
    from .models import ServiceRecord

    qs = _between(
        ServiceRecord.objects.filter(organization=organization),
        "transaction_date",
        start,
        end,
    )
    live = qs.exclude(status="refund")
    stats = live.aggregate(
        rows=Count("id"),
        fees=Sum("service_fee"),
        profit=Sum("processing_fee"),
    )
    refunds = qs.filter(status="refund").aggregate(rows=Count("id"), fees=Sum("service_fee"))
    lines = [
        "DMV.",
        (
            f"DMV daily payments: {stats['rows'] or 0} services, "
            f"service fees {_dollars(stats['fees'])}, office gross {_dollars(stats['profit'])}. "
            f"Refunds: {refunds['rows'] or 0} totaling {_dollars(refunds['fees'])}."
        ),
    ]
    pending = live.filter(status="pending").order_by("-transaction_date", "-id")[:6]
    for row in pending:
        who = f" — {row.client_name}" if names and row.client_name else ""
        lines.append(
            f"Review row: {row.transaction_date} {_dollars(row.service_fee)} "
            f"{row.get_payment_method_display()} {row.service_type_label}{who}. Pending."
        )
    if not stats["rows"]:
        lines.append("No DMV daily payments are in this window.")
    return lines


def _insurance_books(organization, start, end, topics, company):
    policies = InsurancePolicy.objects.filter(
        organization=organization,
        stage__in=InsurancePolicy.BOUND_STAGES,
    )
    if company is not None:
        policies = policies.filter(insurance_company=company)
    scoped = filter_policies_by_quote_dates(policies, start, end)
    lines = ["Insurance books."]
    if "premium" in topics:
        rows = (
            scoped.values("insurance_company__name")
            .annotate(policies=Count("id"), premium=Sum("premium"))
            .order_by("-premium")
        )
        total_premium = Decimal("0.00")
        total_policies = 0
        shown = 0
        for row in rows:
            name = row["insurance_company__name"] or "No company"
            premium = _q(row["premium"])
            total_premium += premium
            total_policies += row["policies"] or 0
            if shown < 12:
                lines.append(f"{name}: premium {_dollars(premium)} on {row['policies']} bound policies.")
                shown += 1
        lines.append(f"Insurance premium in this window: {_dollars(total_premium)} on {total_policies} bound policies.")
    if "commission" in topics:
        lines.extend(_commission_position(scoped, company, organization))
        lines.extend(_unearned_any_date(organization, company))
    return lines


def _commission_position(scoped, company, organization):
    from .models import InsuranceCompany

    companies = InsuranceCompany.objects.filter(organization=organization).prefetch_related("transactions")
    if company is not None:
        companies = companies.filter(id=company.id)
    by_company: dict[int, list] = {}
    for policy in scoped.iterator():
        by_company.setdefault(policy.insurance_company_id, []).append(policy)
    earned = Decimal("0.00")
    received = Decimal("0.00")
    unearned = Decimal("0.00")
    lines = []
    for item in companies:
        summary = company_commission_summary(by_company.get(item.id, []), list(item.transactions.all()))
        if summary["gross_earned"] == 0 and summary["unearned_commission"] == 0 and summary["received_commission"] == 0:
            continue
        earned += _q(summary["gross_earned"])
        received += _q(summary["received_commission"])
        unearned += _q(summary["unearned_commission"])
        still = _q(summary["earned_commission"])
        lines.append(
            f"{item.name}: commission earned {_dollars(summary['gross_earned'])}, "
            f"collected {_dollars(summary['received_commission'])}, "
            f"still not collected {_dollars(still)}, "
            f"to return on inactive policies {_dollars(summary['unearned_commission'])}."
        )
    lines.append(
        f"Insurance commission in this window: earned {_dollars(earned)}, "
        f"collected {_dollars(received)}, still not collected {_dollars(max(earned - received, Decimal('0.00')))}, "
        f"to return on inactive policies {_dollars(unearned)}."
    )
    return lines


def _unearned_any_date(organization, company):
    """Inactive-policy commission is a balance, not a this-month figure."""
    from .insurance_commissions import policy_unearned_commission
    from .models import InsuranceCompany

    policies = list(
        InsurancePolicy.objects.filter(
            organization=organization,
            stage__in=InsurancePolicy.BOUND_STAGES,
            status="inactive",
        )
    )
    if company is not None:
        policies = [policy for policy in policies if policy.insurance_company_id == company.id]
    exposure = sum((policy_unearned_commission(policy) for policy in policies), Decimal("0.00"))
    companies = InsuranceCompany.objects.filter(organization=organization).prefetch_related("transactions")
    if company is not None:
        companies = companies.filter(id=company.id)
    by_company: dict[int, list] = {}
    for policy in policies:
        by_company.setdefault(policy.insurance_company_id, []).append(policy)
    owed = Decimal("0.00")
    for item in companies:
        summary = company_commission_summary(by_company.get(item.id, []), list(item.transactions.all()))
        owed += _q(summary["unearned_commission"])
    return [
        f"Unearned commission on inactive policies, any date: {_dollars(exposure)}.",
        f"To return now, because that commission was already collected: {_dollars(owed)}.",
    ]


def _commission_statements(organization, start, end, company):
    from .insurance_desk_models import InsuranceCommissionStatement, InsuranceCommissionStatementLine

    statements = InsuranceCommissionStatement.objects.filter(organization=organization)
    if company is not None:
        statements = statements.filter(company=company)
    statements = _between(statements, "statement_date", start, end)
    lines_qs = InsuranceCommissionStatementLine.objects.filter(statement__in=statements)
    matched = lines_qs.filter(status="matched").aggregate(total=Sum("paid_amount"), rows=Count("id"))
    review = lines_qs.filter(status__in=("unmatched", "short"))
    lines = [
        "Commission statements.",
        (
            f"Statements in this window: {statements.count()}. "
            f"Matched lines: {matched['rows'] or 0} collected {_dollars(matched['total'])}. "
            f"Lines that need a review: {review.count()}."
        ),
    ]
    outside = InsuranceCommissionStatementLine.objects.filter(
        statement__organization=organization,
        status__in=("unmatched", "short"),
    )
    if company is not None:
        outside = outside.filter(statement__company=company)
    outside_count = outside.exclude(statement__in=statements).count()
    if outside_count:
        lines.append(f"Review lines outside this window: {outside_count}.")
    newest = review.select_related("statement", "statement__company").order_by("-id")[:6]
    for row in newest:
        carrier = row.statement.company.name if row.statement.company_id else "No company"
        expected = _dollars(row.expected_amount) if row.expected_amount is not None else "no expected amount"
        lines.append(
            f"Review row: {carrier} policy {row.policy_number} paid {_dollars(row.paid_amount)} "
            f"expected {expected}. {row.get_status_display()}."
        )
    return lines


def _expenses(organization, start, end):
    from .expense_models import Expense

    qs = _between(Expense.objects.filter(organization=organization), "expense_date", start, end)
    rows = qs.values("label__name").annotate(total=Sum("amount"), rows=Count("id")).order_by("-total")
    total = Decimal("0.00")
    parts = []
    for row in rows:
        amount = _q(row["total"])
        total += amount
        parts.append(f"{row['label__name'] or 'Unlabeled'} {_dollars(amount)} ({row['rows']})")
    lines = [f"Office expenses: {_dollars(total)}."]
    if parts:
        lines.append("Expense categories: " + ", ".join(parts) + ".")
    else:
        lines.append("No expenses are in this window.")
    return lines


def _dmv_net_line(organization, start, end) -> str:
    from .expense_models import Expense
    from .models import ServiceRecord

    services = _between(ServiceRecord.objects.filter(organization=organization), "transaction_date", start, end)
    profit = _q(services.exclude(status="refund").aggregate(total=Sum("processing_fee"))["total"])
    spent = _q(_between(Expense.objects.filter(organization=organization), "expense_date", start, end).aggregate(total=Sum("amount"))["total"])
    return f"DMV office gross {_dollars(profit)} minus expenses {_dollars(spent)} leaves {_dollars(profit - spent)}."


def _q(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _dollars(value) -> str:
    return f"${_q(value):,.2f}"
