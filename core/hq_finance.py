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
from .insurance_commissions import policy_unearned_commission
from .insurance_space_metrics import filter_policies_by_quote_dates
from .models import InsurancePolicy

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def finance_audit(organization, message: str = "", role_code: str = "", context: str = "") -> str:
    today = timezone.localdate()
    asked = message or ""
    period_text = asked if _mentions_period(asked) else f"{context}\n{asked}"
    start, end, label = _period(period_text, today)
    asked_sides = _sides(asked)
    if asked_sides != ("insurance", "dmv"):
        sides = asked_sides
    elif context:
        sides = _sides(f"{context}\n{asked}")
    else:
        sides = asked_sides
    topics = _topics(asked, role_code)
    focus = _focus(asked)
    company = _named_company(organization, asked) or _named_company(organization, context or "")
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
    if focus == "inactive_premium":
        lines.extend(_inactive_premium(organization, start, end, company))
        lines.append("I do not clear a payment, change a commission amount, or save an expense.")
        return "\n".join(lines)
    if "payments" in topics:
        if "insurance" in sides:
            lines.extend(_insurance_payments(organization, start, end, names))
        if "dmv" in sides:
            lines.extend(_dmv_payments(organization, start, end, names))
    if "commission" in topics or "profit" in topics or "premium" in topics:
        if "commission" in topics or "profit" in topics:
            lines.extend(_net_profit(organization, start, end, company))
        lines.extend(_insurance_books(organization, start, end, topics, company))
    if "commission" in topics:
        lines.extend(_commission_statements(organization, start, end, company))
    if "expenses" in topics:
        lines.append(
            "Insurance Expenses + Debit Transfer: "
            f"{_dollars(_insurance_debit_expenses(organization, start, end, company))}."
        )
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
    year_match = re.search(r"\b(20\d{2})\b", text)
    if year_match:
        year = int(year_match.group(1))
        return date(year, 1, 1), date(year, 12, 31), f"calendar year {year}"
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
    if "all time" in text or "all-time" in text or re.search(r"\b(whole|entire)\b", text):
        return None, None, "all time"
    start = today.replace(day=1)
    return start, today, "this month"


def _mentions_period(text: str) -> bool:
    return bool(
        re.search(
            r"\b(20\d{2}|today|yesterday|week|month|year|all time|all-time|whole|entire|"
            r"january|february|march|april|may|june|july|august|september|october|november|december)\b",
            (text or "").lower(),
        )
        or re.search(r"\d{4}-\d{2}-\d{2}", text or "")
    )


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
    if re.search(r"\b(commission|statement|statements|unearned|returned|collected|uncollected)\b", text):
        topics.add("commission")
    if re.search(r"\b(profit|net)\b", text):
        topics.add("profit")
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


def _focus(message: str) -> str:
    """The one subject of the question. A premium question must not become a payment report."""
    text = (message or "").lower()
    inactive = bool(re.search(r"\binactive\b", text))
    premium = bool(re.search(r"\bpremiums?\b", text))
    payment = bool(re.search(r"\b(payments?|daily|uncleared|cleared|cash|zelle|checks?)\b", text))
    commission = bool(re.search(r"\b(commission|statements?|unearned|returned|collected|uncollected)\b", text))
    profit = bool(re.search(r"\b(profit|net)\b", text))
    expense = bool(re.search(r"\bexpenses?\b", text))
    if inactive and premium:
        return "inactive_premium"
    if inactive and not commission and not payment and not profit and not expense:
        return "inactive_premium"
    return ""


def _inactive_premium(organization, start, end, company):
    """Premium on policies that went inactive in the window, plus the nearest related figures."""
    inactive = InsurancePolicy.objects.filter(
        organization=organization,
        stage__in=InsurancePolicy.BOUND_STAGES,
        status="inactive",
    )
    if company is not None:
        inactive = inactive.filter(insurance_company=company)
    if start is not None:
        inactive = inactive.filter(inactive_date__gte=start)
    if end is not None:
        inactive = inactive.filter(inactive_date__lte=end)
    total = _q(inactive.aggregate(total=Sum("premium"))["total"])
    count = inactive.count()
    policy_word = "policy" if count == 1 else "policies"
    lines = [
        f"Answer: Inactive policy premium in this window is {_dollars(total)} on {count} {policy_word}.",
    ]
    rows = (
        inactive.values("insurance_company__name")
        .annotate(policies=Count("id"), premium=Sum("premium"))
        .order_by("-premium")
    )
    shown = 0
    for row in rows:
        if shown >= 8:
            break
        name = row["insurance_company__name"] or "No company"
        lines.append(
            f"{name}: inactive premium {_dollars(row['premium'])} on {row['policies']} policies."
        )
        shown += 1
    returned = Decimal("0.00")
    for policy in inactive.iterator():
        returned += policy_unearned_commission(policy)
    active = InsurancePolicy.objects.filter(
        organization=organization,
        stage__in=InsurancePolicy.BOUND_STAGES,
        status="active",
    )
    if company is not None:
        active = active.filter(insurance_company=company)
    active = filter_policies_by_quote_dates(active, start, end)
    active_premium = _q(active.aggregate(total=Sum("premium"))["total"])
    lines.append(
        "Nearby: returned commission on these inactive policies is "
        f"{_dollars(returned)}. Active policy premium in this window is {_dollars(active_premium)}. "
        "Ask for that returned commission or the active premium next. "
        "This is not a monthly payment and not a daily payment."
    )
    return lines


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
        lines.extend(_commission_by_company(scoped))
    return lines


def _net_profit(organization, start, end, company):
    """commission received + broker fee - inactive-policy return - Expenses + Debit Transfer."""
    policies = InsurancePolicy.objects.filter(
        organization=organization,
        stage__in=InsurancePolicy.BOUND_STAGES,
    )
    if company is not None:
        policies = policies.filter(insurance_company=company)
    scoped = filter_policies_by_quote_dates(policies, start, end)
    totals = scoped.aggregate(booked=Sum("commission_amount"), broker=Sum("broker_fee"))
    received = _q(scoped.filter(commission_received=True).aggregate(total=Sum("commission_amount"))["total"])
    booked = _q(totals["booked"])
    broker = _q(totals["broker"])
    inactive = policies.filter(status="inactive")
    if start is not None:
        inactive = inactive.filter(inactive_date__gte=start)
    if end is not None:
        inactive = inactive.filter(inactive_date__lte=end)
    returned = Decimal("0.00")
    for policy in inactive.iterator():
        returned += policy_unearned_commission(policy)
    insurance_expenses = _insurance_debit_expenses(organization, start, end, company)
    net = received + broker - returned - insurance_expenses
    still = max(booked - received, Decimal("0.00"))
    return [
        f"Commission booked: {_dollars(booked)}. Collected: {_dollars(received)}. Still not collected: {_dollars(still)}.",
        f"Broker fee: {_dollars(broker)}.",
        f"Returned commission on inactive policies: {_dollars(returned)}.",
        f"Expenses + Debit Transfer: {_dollars(insurance_expenses)}.",
        (
            f"Net profit = commission received {_dollars(received)} + broker fee {_dollars(broker)} "
            f"- returned commission on inactive policies {_dollars(returned)} "
            f"- Expenses + Debit Transfer {_dollars(insurance_expenses)} = {_dollars(net)}."
        ),
    ]


def _insurance_debit_expenses(organization, start, end, company) -> Decimal:
    """Insurance Finance rows labeled Expenses + Debit Transfer."""
    from .models import BankTransaction

    rows = BankTransaction.objects.filter(
        bank_account__organization=organization,
        transaction_type=BankTransaction.TransactionType.EXPENSE_DEBIT_TRANSFER,
    )
    if company is not None:
        rows = rows.filter(insurance_company=company)
    rows = _between(rows, "date", start, end)
    return _q(rows.aggregate(total=Sum("amount"))["total"])


def _commission_by_company(scoped):
    rows = (
        scoped.values("insurance_company__name")
        .annotate(
            booked=Sum("commission_amount"),
            collected=Sum("commission_amount", filter=models_q_received()),
            broker=Sum("broker_fee"),
            policies=Count("id"),
        )
        .order_by("-booked")
    )
    lines = []
    shown = 0
    for row in rows:
        if shown >= 8:
            break
        name = row["insurance_company__name"] or "No company"
        booked = _q(row["booked"])
        collected = _q(row["collected"])
        lines.append(
            f"{name}: commission booked {_dollars(booked)}, collected {_dollars(collected)}, "
            f"still not collected {_dollars(max(booked - collected, Decimal('0.00')))}, "
            f"broker fee {_dollars(row['broker'])}."
        )
        shown += 1
    return lines


def models_q_received():
    from django.db.models import Q

    return Q(commission_received=True)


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
