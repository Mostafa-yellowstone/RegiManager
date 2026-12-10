"""Conservative limits for portal use. Applied when a job is queued and again when the runner claims it.

One active run per carrier login. A minimum gap between runs. A daily cap. A login that was locked or turned off
is never used. Defaults: 5 minutes, 15 per day (settings QUOTE_MIN_GAP_MINUTES, QUOTE_DAILY_CAP). A carrier can be stricter
through CARRIER_LIMITS (never looser than the settings).
"""
from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

# What a person may answer for a stuck run. Anything else is refused. Values are checked against these options.
OVERRIDE_OPTIONS = {
    "marital_status": ["single", "married", "divorced", "widowed", "separated"],
    "vehicle_use": ["personal", "commute"],
    "residence": ["own", "rent", "other"],
    "annual_miles": None,  # integer 1000..50000
    "owned_for": ["Less than 1 month", "1 month to less than 1 year", "1 year or more"],
    # Gender is answered per run when the customer record does not carry one. It is never assumed.
    "gender": ["male", "female"],
}


CARRIER_LIMITS: dict[str, dict] = {}  # e.g. {"nationwide": {"min_gap_minutes": 15, "daily_cap": 5}}


def min_gap(carrier_key: str = "") -> timedelta:
    base = int(getattr(settings, "QUOTE_MIN_GAP_MINUTES", 5))
    return timedelta(minutes=max(base, int(CARRIER_LIMITS.get(carrier_key, {}).get("min_gap_minutes", 0))))


def daily_cap(carrier_key: str = "") -> int:
    base = int(getattr(settings, "QUOTE_DAILY_CAP", 15))
    own = CARRIER_LIMITS.get(carrier_key, {}).get("daily_cap")
    return min(base, int(own)) if own else base


def validate_override(key: str, value: str) -> str | None:
    """Return an error message, or None when the answer is allowed."""
    if key not in OVERRIDE_OPTIONS:
        return f"'{key}' cannot be answered here."
    opts = OVERRIDE_OPTIONS[key]
    if opts is None:
        if not str(value).isdigit() or not 1000 <= int(value) <= 50000:
            return "Annual miles must be a number between 1000 and 50000."
        return None
    if value not in opts:
        return f"'{value}' is not an allowed value for {key}."
    return None


def can_start(credential, now=None) -> str | None:
    """Return the reason a new run on this login must wait, or None when it may start."""
    from ..quote_engine_models import QuoteEngineJob

    now = now or timezone.now()
    if credential is None or not credential.enabled or not credential.has_password_or_local():
        return "The carrier login is off or missing."
    if credential.status == credential.Status.LOCKED:
        return "The portal stopped the last run. A person must check the login before it is used again."
    jobs = QuoteEngineJob.objects.filter(credential=credential)
    if jobs.filter(status__in=QuoteEngineJob.ACTIVE_RUNNER_STATUSES).exists():
        return "Another quote is already running on this login. Wait for it to finish."
    last = jobs.exclude(status__in=("queued",)).order_by("-created_at").first()
    if last and now - last.created_at < min_gap(credential.carrier_key):
        wait = int((min_gap(credential.carrier_key) - (now - last.created_at)).total_seconds() // 60) + 1
        unit = "minute" if wait == 1 else "minutes"
        return f"Wait about {wait} {unit} between quotes on the same login."
    start_of_day = now.astimezone(timezone.get_current_timezone()).replace(hour=0, minute=0, second=0, microsecond=0)
    if jobs.filter(created_at__gte=start_of_day).count() >= daily_cap(credential.carrier_key):
        return f"Daily limit of {daily_cap(credential.carrier_key)} quotes on this login reached."
    return None
