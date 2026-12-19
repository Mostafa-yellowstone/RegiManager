"""Metric builders for the owner companion API."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from .dashboard_metrics import daily_record_q, monthly_record_q, yearly_record_q
from .insurance_space_metrics import (
    filter_policies_by_quote_period,
    period_stats,
    previous_insurance_period_bounds,
    resolve_insurance_period_bounds,
)
from .inventory_crm import inventory_dashboard_stats
from .models import (
    ClientIntake,
    InsurancePolicy,
    MotorclubMembership,
    Organization,
    OrganizationMembership,
    ServiceRecord,
    Space,
)
from .motorclub_crm import motorclub_dashboard_stats
from .space_access import filter_accessible_spaces


def _money(value) -> str:
    amount = value or Decimal("0")
    return str(amount.quantize(Decimal("0.01")))


def _period_bounds(period: str, *, today: date | None = None) -> tuple[date, date]:
    today = today or timezone.localdate()
    if period == "day":
        return today, today
    if period == "year":
        return today.replace(month=1, day=1), today
    return today.replace(day=1), today


def ensure_default_spaces(organization: Organization) -> None:
    defaults = [
        ("insurance", "Insurance", "Insurance CRM and Financial space"),
        ("knowledge_hub", "Knowledge Hub", "Training documents and educational material"),
        ("custom_inventory", "Custom Inventory", "Product inventory and sales"),
        ("ezpass", "E-ZPass", "E-ZPass tags on hand, sales, and stock"),
        ("motorclub", "Motor Club", "Motor club memberships and partners"),
        ("documents", "Documents", "Document management space"),
        ("tlc", "TLC", "TLC Policy Profitability Engine"),
        ("licenses", "Licenses", "State license folders, documents, and renewal reminders"),
    ]
    for key, label, description in defaults:
        Space.objects.get_or_create(
            organization=organization,
            key=key,
            defaults={"label": label, "description": description},
        )


def spaces_for_membership(membership: OrganizationMembership, organization: Organization):
    ensure_default_spaces(organization)
    if membership.role == OrganizationMembership.Role.OWNER:
        return Space.objects.filter(organization=organization).order_by("label")
    return filter_accessible_spaces(membership, organization).order_by("label")


def build_dmv_finance_report(
    records,
    today: date,
    *,
    custom_range: tuple[date, date] | None = None,
) -> dict:
    month_start = today.replace(day=1)
    year_start = today.replace(month=1, day=1)
    daily_qs = records.filter(daily_record_q(today))
    monthly_qs = records.filter(monthly_record_q(month_start, today))
    yearly_qs = records.filter(yearly_record_q(year_start, today))

    def _aggregate(qs):
        # Same sum as Finance Hub: every record in the range, including refunds.
        data = qs.aggregate(
            total_records=Count("id"),
            total_revenue=Sum("service_fee"),
            processing_fee=Sum("processing_fee"),
            referral_commission=Sum("referral_commission"),
            dmv_fee=Sum("dmv_fee"),
            sales_tax=Sum("sales_tax"),
            credit_card_fee=Sum("credit_card_fee"),
        )
        processing = data["processing_fee"] or Decimal("0")
        referral = data["referral_commission"] or Decimal("0")
        return {
            "total_records": data["total_records"] or 0,
            "total_revenue": _money(data["total_revenue"]),
            # Matches Finance Hub / CRM "DMV profit" = processing fee (before referral).
            "gross_profit": _money(processing),
            "net_profit_after_referral": _money(processing - referral),
            "referral_commission": _money(referral),
            "dmv_fee": _money(data["dmv_fee"]),
            "sales_tax": _money(data["sales_tax"]),
            "credit_card_fee": _money(data["credit_card_fee"]),
            "completed": qs.filter(status="completed").count(),
            "pending": qs.filter(status="pending").count(),
            "failed": qs.filter(status="failed").count(),
            "refund": 0,
        }

    payload = {
        "today": _aggregate(daily_qs),
        "month": _aggregate(monthly_qs),
        "year": _aggregate(yearly_qs),
        "as_of": today.isoformat(),
    }
    if custom_range:
        start, end = custom_range
        custom_qs = records.filter(transaction_date__gte=start, transaction_date__lte=end)
        payload["custom"] = _aggregate(custom_qs)
        payload["range"] = {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "source": "ledger",
        }
    else:
        payload["custom"] = {
            "total_records": 0,
            "total_revenue": "0.00",
            "gross_profit": "0.00",
            "net_profit_after_referral": "0.00",
            "referral_commission": "0.00",
            "dmv_fee": "0.00",
            "sales_tax": "0.00",
            "credit_card_fee": "0.00",
            "completed": 0,
            "pending": 0,
            "failed": 0,
            "refund": 0,
        }
    return payload


def build_insurance_profit_report(
    organization_id: int,
    today: date,
    *,
    custom_range: tuple[date, date] | None = None,
) -> dict:
    """Insurance metrics aligned with website Insurance Space CRM (`period_stats`)."""
    month_start, month_end = resolve_insurance_period_bounds("monthly", today=today)
    year_start = today.replace(month=1, day=1)
    day_start, day_end = today, today
    prev_start, prev_end = previous_insurance_period_bounds("monthly", 0, today=today)

    policies = InsurancePolicy.objects.filter(organization_id=organization_id)

    def _bound_profit(start, end):
        # Same window and money as website Insurance Space period_stats.
        period_qs = filter_policies_by_quote_period(policies, start, end)
        bound_qs = period_qs.filter(stage__in=InsurancePolicy.BOUND_STAGES)
        quote_qs = period_qs.filter(stage__in=InsurancePolicy.QUOTE_STAGES)
        # Inactive policies stay in the bound count and drop out of the money.
        active_qs = bound_qs.filter(status="active")
        agg = active_qs.aggregate(
            premium=Sum("premium"),
            commission=Sum("commission_amount"),
            broker_fee=Sum("broker_fee"),
        )
        commission = agg["commission"] or Decimal("0")
        broker = agg["broker_fee"] or Decimal("0")
        quotes = quote_qs.count()
        bound_count = bound_qs.count()
        total = quotes + bound_count
        conversion = "0"
        if total > 0:
            conversion = f"{(bound_count / total) * 100:.1f}"
        return {
            "bound_count": bound_count,
            "premium": _money(agg["premium"]),
            "commission": _money(commission),
            "broker_fee": _money(broker),
            "total_profit": _money(commission + broker),
            "quotes_count": quotes,
            "conversion_pct": conversion,
        }

    pipeline_start, pipeline_end = month_start, month_end
    if custom_range:
        pipeline_start, pipeline_end = custom_range
        prev_duration = (pipeline_end - pipeline_start).days
        prev_end = pipeline_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=prev_duration)

    current_stats = period_stats(policies, pipeline_start, pipeline_end)
    previous_stats = period_stats(policies, prev_start, prev_end)

    payload = {
        "today": _bound_profit(day_start, day_end),
        "month": _bound_profit(month_start, month_end),
        "year": _bound_profit(year_start, today),
        "pipeline": {
            "quotes": current_stats["quotes"],
            "bound": current_stats["bound"],
            "conversion_pct": current_stats["conversion"],
            "previous_month": {
                "quotes": previous_stats["quotes"],
                "bound": previous_stats["bound"],
                "conversion_pct": previous_stats["conversion"],
            },
        },
        "as_of": today.isoformat(),
    }
    if custom_range:
        start, end = custom_range
        payload["custom"] = _bound_profit(start, end)
        payload["range"] = {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "source": "ledger",
        }
    else:
        payload["custom"] = {
            "bound_count": 0,
            "premium": "0.00",
            "commission": "0.00",
            "broker_fee": "0.00",
            "total_profit": "0.00",
            "quotes_count": 0,
            "conversion_pct": "0",
        }
    return payload


def _motorclub_period_stats(space: Space, start: date, end: date) -> dict:
    """Memberships started (or created) within an inclusive date range."""
    qs = MotorclubMembership.objects.filter(space=space).filter(
        Q(start_date__gte=start, start_date__lte=end)
        | Q(
            start_date__isnull=True,
            created_at__date__gte=start,
            created_at__date__lte=end,
        )
    )
    agg = qs.aggregate(
        psb_total=Sum("psb_profit"),
        count=Count("id"),
    )
    return {
        "profit": _money(agg["psb_total"]),
        "revenue": _money(agg["psb_total"]),
        "transactions": agg["count"] or 0,
    }


def _inventory_period_stats(space: Space, start: date, end: date) -> dict:
    from .models import InventoryInvoice

    agg = InventoryInvoice.objects.filter(
        space=space,
        status=InventoryInvoice.Status.COMPLETED,
        invoice_date__gte=start,
        invoice_date__lte=end,
    ).aggregate(
        total=Sum("total"),
        count=Count("id"),
    )
    return {
        "profit": _money(agg["total"]),
        "revenue": _money(agg["total"]),
        "transactions": agg["count"] or 0,
    }


def build_space_period_profit(
    space: Space,
    today: date,
    *,
    custom_range: tuple[date, date] | None = None,
) -> dict:
    month_start, month_end = resolve_insurance_period_bounds("monthly", today=today)
    year_start = today.replace(month=1, day=1)
    org_id = space.organization_id

    def _with_custom(base: dict, custom_builder) -> dict:
        if custom_range:
            start, end = custom_range
            base["custom"] = custom_builder(start, end)
            base["range"] = {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "source": "ledger",
            }
        else:
            base["custom"] = {"profit": "0.00", "revenue": "0.00", "transactions": 0}
        return base

    if space.key == "insurance":
        policies = InsurancePolicy.objects.filter(organization_id=org_id)

        def _profit(start, end):
            written_qs = policies.filter(
                stage__in=InsurancePolicy.BOUND_STAGES,
                bound_date__gte=start,
                bound_date__lte=end,
            )
            active_qs = written_qs.filter(status="active")
            bound_count = written_qs.count()
            agg = active_qs.aggregate(
                commission=Sum("commission_amount"),
                broker_fee=Sum("broker_fee"),
                premium=Sum("premium"),
            )
            total = (agg["commission"] or Decimal("0")) + (agg["broker_fee"] or Decimal("0"))
            return {
                "profit": _money(total),
                "revenue": _money(agg["premium"]),
                "transactions": bound_count,
            }

        return _with_custom(
            {
                "key": space.key,
                "label": space.label,
                "today": _profit(today, today),
                # Full calendar month — matches website Insurance Space CRM.
                "month": _profit(month_start, month_end),
                "year": _profit(year_start, today),
            },
            _profit,
        )

    if space.key == "motorclub":
        stats = motorclub_dashboard_stats(space)
        # Period buckets = memberships sold/started in that window.
        # Snapshot active book stays on active_memberships only.
        return _with_custom(
            {
                "key": space.key,
                "label": space.label,
                "today": _motorclub_period_stats(space, today, today),
                "month": _motorclub_period_stats(space, month_start, month_end),
                "year": _motorclub_period_stats(space, year_start, today),
                "active_memberships": stats["active_memberships"],
            },
            lambda start, end: _motorclub_period_stats(space, start, end),
        )

    from .inventory_spaces import is_inventory_space

    if is_inventory_space(space):
        stats = inventory_dashboard_stats(space)
        return _with_custom(
            {
                "key": space.key,
                "label": space.label,
                "today": _inventory_period_stats(space, today, today),
                "month": _inventory_period_stats(space, month_start, month_end),
                "year": _inventory_period_stats(space, year_start, today),
                "inventory_value": _money(stats["total_inventory_value"]),
            },
            lambda start, end: _inventory_period_stats(space, start, end),
        )

    if space.key == "documents":
        from .models import SpaceDocumentRecord

        qs = SpaceDocumentRecord.objects.filter(space=space)

        def _docs(start, end):
            count = qs.filter(created_at__date__gte=start, created_at__date__lte=end).count()
            return {"profit": "0.00", "revenue": "0.00", "transactions": count}

        return _with_custom(
            {
                "key": space.key,
                "label": space.label,
                "today": _docs(today, today),
                "month": {
                    "profit": "0.00",
                    "revenue": "0.00",
                    "transactions": qs.filter(
                        created_at__date__gte=month_start,
                        created_at__date__lte=month_end,
                    ).count(),
                },
                "year": {
                    "profit": "0.00",
                    "revenue": "0.00",
                    "transactions": qs.filter(created_at__date__gte=year_start).count(),
                },
                "total_records": qs.count(),
            },
            _docs,
        )

    if space.key == "tlc":
        from .tlc_profitability import tlc_space_period_profit

        return tlc_space_period_profit(space, today, custom_range=custom_range)

    return _with_custom(
        {
            "key": space.key,
            "label": space.label,
            "today": {"profit": "0.00", "revenue": "0.00", "transactions": 0},
            "month": {"profit": "0.00", "revenue": "0.00", "transactions": 0},
            "year": {"profit": "0.00", "revenue": "0.00", "transactions": 0},
        },
        lambda _s, _e: {"profit": "0.00", "revenue": "0.00", "transactions": 0},
    )


def build_system_profit_summary(
    organization: Organization,
    membership: OrganizationMembership,
    records,
    today: date,
    *,
    custom_range: tuple[date, date] | None = None,
) -> dict:
    dmv = build_dmv_finance_report(records, today, custom_range=custom_range)
    insurance = build_insurance_profit_report(organization.id, today, custom_range=custom_range)
    spaces = []
    total_today = Decimal(dmv["today"]["gross_profit"])
    total_month = Decimal(dmv["month"]["gross_profit"])
    total_year = Decimal(dmv["year"]["gross_profit"])
    total_custom = Decimal(dmv["custom"]["gross_profit"]) if custom_range else Decimal("0")
    insurance_in_spaces = False

    # Count each space once. Top-level `insurance` is detail only — add it to
    # combined_profit only when the insurance space was not already included.
    for space in spaces_for_membership(membership, organization):
        space_data = build_space_period_profit(space, today, custom_range=custom_range)
        spaces.append(space_data)
        if space.key == "insurance":
            insurance_in_spaces = True
        total_today += Decimal(space_data["today"]["profit"])
        total_month += Decimal(space_data["month"]["profit"])
        total_year += Decimal(space_data["year"]["profit"])
        if custom_range:
            total_custom += Decimal(space_data["custom"]["profit"])

    if not insurance_in_spaces:
        total_today += Decimal(insurance["today"]["total_profit"])
        total_month += Decimal(insurance["month"]["total_profit"])
        total_year += Decimal(insurance["year"]["total_profit"])
        if custom_range:
            total_custom += Decimal(insurance["custom"]["total_profit"])

    combined = {
        "today": _money(total_today),
        "month": _money(total_month),
        "year": _money(total_year),
        "custom": _money(total_custom) if custom_range else "0.00",
    }
    payload = {
        "dmv_core": dmv,
        "insurance": insurance,
        "spaces": spaces,
        "combined_profit": combined,
        "desk": _desk_profit(dmv, insurance, custom=bool(custom_range)),
    }
    if custom_range:
        start, end = custom_range
        payload["range"] = {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "source": "ledger",
        }
    return payload



def _desk_bucket(dmv_bucket: dict, insurance_bucket: dict) -> dict:
    """The owner desk figure: Finance Hub DMV processing plus Insurance Space commission and broker fee."""
    dmv_profit = Decimal(dmv_bucket.get("gross_profit") or "0")
    insurance_profit = Decimal(insurance_bucket.get("total_profit") or "0")
    return {
        "dmv_profit": _money(dmv_profit),
        "insurance_profit": _money(insurance_profit),
        "desk_profit": _money(dmv_profit + insurance_profit),
        "dmv_records": int(dmv_bucket.get("total_records") or 0),
        "insurance_bound": int(insurance_bucket.get("bound_count") or 0),
    }


def _desk_profit(dmv: dict, insurance: dict, *, custom: bool) -> dict:
    desk = {
        "today": _desk_bucket(dmv["today"], insurance["today"]),
        "month": _desk_bucket(dmv["month"], insurance["month"]),
        "year": _desk_bucket(dmv["year"], insurance["year"]),
    }
    if custom:
        desk["custom"] = _desk_bucket(dmv["custom"], insurance["custom"])
    return desk


def build_month_comparison(records, compare_a: str, compare_b: str, *, mode: str = "month") -> dict | None:
    from django.utils import timezone as tz

    def _parse_month(value):
        try:
            month_start = tz.datetime.strptime(value, "%Y-%m").date().replace(day=1)
            if month_start.month == 12:
                next_month = month_start.replace(year=month_start.year + 1, month=1, day=1)
            else:
                next_month = month_start.replace(month=month_start.month + 1, day=1)
            return month_start, next_month
        except (ValueError, TypeError):
            return None, None

    def _add_months(d, months):
        y = d.year + (d.month - 1 + months) // 12
        m = (d.month - 1 + months) % 12 + 1
        return d.replace(year=y, month=m, day=1)

    a_start, a_end = _parse_month(compare_a)
    b_start, b_end = _parse_month(compare_b)
    if not a_start or not b_start:
        return None

    if mode == "quarter":
        a_end = _add_months(a_start, 3)
        b_end = _add_months(b_start, 3)

    def _stats(start, end):
        qs = records.filter(transaction_date__gte=start, transaction_date__lt=end)
        agg = qs.aggregate(
            revenue=Sum("service_fee"),
            records=Count("id"),
            gross_profit=Sum("processing_fee"),
            referral=Sum("referral_commission"),
        )
        gross = agg["gross_profit"] or Decimal("0")
        referral = agg["referral"] or Decimal("0")
        return {
            "revenue": _money(agg["revenue"]),
            "records": agg["records"] or 0,
            "gross_profit": _money(gross),
            "net_profit_after_referral": _money(gross - referral),
        }

    a_stats = _stats(a_start, a_end)
    b_stats = _stats(b_start, b_end)

    def _pct_delta(current, previous):
        cur = Decimal(current)
        prev = Decimal(previous)
        if prev == 0:
            return "0.0"
        return str(((cur - prev) / prev * Decimal("100")).quantize(Decimal("0.1")))

    return {
        "mode": mode,
        "period_a": {"label": a_start.strftime("%B %Y"), "stats": a_stats},
        "period_b": {"label": b_start.strftime("%B %Y"), "stats": b_stats},
        "deltas": {
            "revenue_pct": _pct_delta(b_stats["revenue"], a_stats["revenue"]),
            "records_pct": _pct_delta(b_stats["records"], a_stats["records"]),
            "gross_profit_pct": _pct_delta(b_stats["gross_profit"], a_stats["gross_profit"]),
            "net_profit_pct": _pct_delta(
                b_stats["net_profit_after_referral"],
                a_stats["net_profit_after_referral"],
            ),
        },
    }


def build_revenue_chart(records, today: date, months: int = 12) -> dict:
    month_start = today.replace(day=1)
    chart_end = month_start
    chart_start = (chart_end - timedelta(days=365)).replace(day=1)
    if months != 12:
        chart_start = month_start
        for _ in range(months - 1):
            if chart_start.month == 1:
                chart_start = chart_start.replace(year=chart_start.year - 1, month=12)
            else:
                chart_start = chart_start.replace(month=chart_start.month - 1)

    from django.db.models.functions import TruncMonth

    monthly_rows = (
        records.filter(transaction_date__gte=chart_start)
        .annotate(month=TruncMonth("transaction_date"))
        .values("month")
        .annotate(
            revenue=Sum("service_fee"),
            gross_profit=Sum("processing_fee"),
        )
        .order_by("month")
    )

    def _key(value):
        if hasattr(value, "date"):
            value = value.date()
        return value.strftime("%Y-%m")

    month_map = {
        _key(row["month"]): {
            "revenue": _money(row["revenue"]),
            "gross_profit": _money(row["gross_profit"]),
        }
        for row in monthly_rows
    }

    labels = []
    series_revenue = []
    series_profit = []
    cursor = chart_start
    while cursor <= chart_end:
        key = cursor.strftime("%Y-%m")
        labels.append(cursor.strftime("%b %Y"))
        point = month_map.get(key, {"revenue": "0.00", "gross_profit": "0.00"})
        series_revenue.append(point["revenue"])
        series_profit.append(point["gross_profit"])
        if cursor.month == 12:
            cursor = cursor.replace(year=cursor.year + 1, month=1)
        else:
            cursor = cursor.replace(month=cursor.month + 1)

    return {"labels": labels, "revenue": series_revenue, "gross_profit": series_profit}


def build_process_summary(organization: Organization, today: date) -> dict:
    records = ServiceRecord.objects.filter(organization=organization)
    status_rows = records.values("status").annotate(count=Count("id"))
    status_map = dict(ServiceRecord.STATUS_CHOICES)
    status_totals = [
        {"status": row["status"], "label": status_map.get(row["status"], row["status"]), "count": row["count"]}
        for row in status_rows
    ]

    intake_summary = {}
    if organization.is_public_intake_enabled:
        intake_qs = ClientIntake.objects.filter(organization=organization)
        intake_summary = {
            "pending": intake_qs.filter(status=ClientIntake.Status.PENDING).count(),
            "processing": intake_qs.filter(status=ClientIntake.Status.PROCESSING).count(),
            "approved": intake_qs.filter(status=ClientIntake.Status.APPROVED).count(),
            "rejected": intake_qs.filter(status=ClientIntake.Status.REJECTED).count(),
        }

    insurance_quote_summary = {}
    try:
        from .insurance_quote_pipeline_models import InsuranceQuoteLead

        qs = InsuranceQuoteLead.objects.filter(organization=organization)
        insurance_quote_summary = {
            "total": qs.count(),
            "unassigned": qs.filter(assigned_to__isnull=True).count(),
            "assigned": qs.filter(assigned_to__isnull=False).count(),
            "quoting": qs.filter(stage=InsuranceQuoteLead.Stage.QUOTING).count(),
        }
    except Exception:
        insurance_quote_summary = {}

    policy_qs = InsurancePolicy.objects.filter(organization=organization)
    insurance_pipeline = {
        "quotes_open": policy_qs.filter(stage__in=InsurancePolicy.QUOTE_STAGES).count(),
        "bound_active": policy_qs.filter(
            stage__in=InsurancePolicy.BOUND_STAGES,
            status="active",
        ).count(),
        "bound_inactive": policy_qs.filter(
            stage__in=InsurancePolicy.BOUND_STAGES,
            status="inactive",
        ).count(),
    }

    return {
        "service_status": status_totals,
        "dmv_intake": intake_summary,
        "insurance_intake": {},
        "insurance_quotes": insurance_quote_summary,
        "insurance_pipeline": insurance_pipeline,
        "as_of": today.isoformat(),
    }


def build_location_comparison(organizations, today: date) -> list[dict]:
    month_start = today.replace(day=1)
    org_stats_map = {
        row["organization_id"]: row
        for row in ServiceRecord.objects.filter(organization__in=organizations)
        .values("organization_id")
        .annotate(
            daily_profit=Sum("processing_fee", filter=daily_record_q(today)),
            monthly_profit=Sum("processing_fee", filter=monthly_record_q(month_start, today)),
            yearly_profit=Sum("processing_fee", filter=yearly_record_q(today.replace(month=1, day=1), today)),
            total_records=Count("id"),
        )
    }
    rows = []
    for org in organizations:
        stats = org_stats_map.get(org.id, {})
        rows.append(
            {
                "id": org.id,
                "name": org.name,
                "city": org.city,
                "state": org.state,
                "daily_profit": _money(stats.get("daily_profit")),
                "monthly_profit": _money(stats.get("monthly_profit")),
                "yearly_profit": _money(stats.get("yearly_profit")),
                "total_records": stats.get("total_records") or 0,
            }
        )
    rows.sort(key=lambda item: Decimal(item["monthly_profit"]), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def org_has_insurance_space(membership: OrganizationMembership, organization: Organization) -> bool:
    """True when this membership can see the org Insurance space."""
    return spaces_for_membership(membership, organization).filter(key="insurance").exists()


def build_owner_insurance_summary(
    organization: Organization,
    membership: OrganizationMembership,
    *,
    start: date | None = None,
    end: date | None = None,
    today: date | None = None,
) -> dict:
    """
    Pulse Insurance tab payload.

    Commissions (earned / received / unearned), premium and broker fees follow the
    optional date range by quote date, like the CRM; without a range they cover the book.
    """
    from .insurance_space_metrics import (
        build_company_summaries,
        filter_policies_by_quote_period,
        prefetch_insurance_companies,
    )

    today = today or timezone.localdate()
    available = org_has_insurance_space(membership, organization)
    empty = {
        "available": False,
        "as_of": today.isoformat(),
        "range": {
            "from": start.isoformat() if start else None,
            "to": end.isoformat() if end else None,
        },
        "totals": {
            "earned_commission": "0.00",
            "received_commission": "0.00",
            "unearned_commission": "0.00",
            "period_premium": "0.00",
            "period_commission": "0.00",
            "period_broker_fee": "0.00",
            "book_premium": "0.00",
            "period_bound_count": 0,
            "active_policy_count": 0,
        },
        "companies": [],
    }
    if not available:
        return empty

    companies_qs = prefetch_insurance_companies(organization)
    all_policies = InsurancePolicy.objects.filter(organization=organization)
    if start and end:
        scoped_policies = filter_policies_by_quote_period(all_policies, start, end)
    else:
        scoped_policies = all_policies
    book_rows = build_company_summaries(companies_qs, scoped_policies)

    bound_qs = all_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES)
    period_qs = scoped_policies.filter(stage__in=InsurancePolicy.BOUND_STAGES)

    active_period = period_qs.filter(status="active")
    period_by_company = {
        row["insurance_company_id"]: row
        for row in active_period.values("insurance_company_id").annotate(
            premium=Sum("premium"),
            commission=Sum("commission_amount"),
            broker_fee=Sum("broker_fee"),
        )
    }
    bound_count_by_company = {
        row["insurance_company_id"]: row["bound_count"]
        for row in period_qs.values("insurance_company_id").annotate(bound_count=Count("id"))
    }
    book_by_company = {
        row["insurance_company_id"]: row
        for row in bound_qs.filter(status="active")
        .values("insurance_company_id")
        .annotate(premium=Sum("premium"), active=Count("id"))
    }

    period_totals = active_period.aggregate(
        premium=Sum("premium"),
        commission=Sum("commission_amount"),
        broker_fee=Sum("broker_fee"),
    )
    active_book = bound_qs.filter(status="active").aggregate(
        premium=Sum("premium"),
        count=Count("id"),
    )

    companies_out: list[dict] = []
    earned_total = Decimal("0")
    received_total = Decimal("0")
    unearned_total = Decimal("0")

    for row in book_rows:
        cid = row["id"]
        period = period_by_company.get(cid, {})
        earned = row["earned_commission"] or Decimal("0")
        received = row["received_commission"] or Decimal("0")
        unearned = row["unearned_commission"] or Decimal("0")
        earned_total += earned
        received_total += received
        unearned_total += unearned
        companies_out.append(
            {
                "id": cid,
                "name": row["name"],
                "active_count": book_by_company.get(cid, {}).get("active", 0),
                "earned_commission": _money(earned),
                "received_commission": _money(received),
                "unearned_commission": _money(unearned),
                "period_premium": _money(period.get("premium")),
                "period_commission": _money(period.get("commission")),
                "period_broker_fee": _money(period.get("broker_fee")),
                "period_bound_count": bound_count_by_company.get(cid, 0),
                "book_premium": _money(book_by_company.get(cid, {}).get("premium")),
                "license_status": row.get("license_status") or {},
            }
        )

    companies_out.sort(
        key=lambda item: Decimal(item["period_premium"] or "0"),
        reverse=True,
    )

    return {
        "available": True,
        "as_of": today.isoformat(),
        "range": {
            "from": start.isoformat() if start else None,
            "to": end.isoformat() if end else None,
        },
        "totals": {
            "earned_commission": _money(earned_total),
            "received_commission": _money(received_total),
            "unearned_commission": _money(unearned_total),
            "period_premium": _money(period_totals.get("premium")),
            "period_commission": _money(period_totals.get("commission")),
            "period_broker_fee": _money(period_totals.get("broker_fee")),
            "book_premium": _money(active_book.get("premium")),
            "period_bound_count": period_qs.count(),
            "active_policy_count": active_book.get("count") or 0,
        },
        "companies": companies_out,
    }
