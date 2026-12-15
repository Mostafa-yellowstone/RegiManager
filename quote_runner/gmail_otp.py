"""Read one Progressive login code from the Gmail browser that is already running.

Production keeps that browser open under regi-gmail-browser.service. This module never
launches a second browser against the same profile, never closes that service, and only
attaches to a debugging port on this machine. The code is returned to the caller and is
not logged. Mail that is older than this login attempt, expired, or not a verification
message is ignored.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

GMAIL_SEARCH = (
    "https://mail.google.com/mail/u/0/#search/from%3Aprogressive"
    "+newer_than%3A15m+verification"
)
_NY = ZoneInfo("America/New_York")
_VERIFICATION_CODE = re.compile(
    r"(?:verification code|one-time passcode|one time passcode)[^0-9]{0,40}(\d{6})(?!\d)",
    re.I,
)
_RECEIVED_FORMATS = (
    "%a, %b %d, %Y, %I:%M %p",
    "%b %d, %Y, %I:%M %p",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
)
_ATTEMPT_SKEW = timedelta(seconds=120)
_CODE_LIFETIME = timedelta(minutes=10)


class MailboxUnavailable(Exception):
    """The running Gmail service could not be reached. The profile was not opened."""


def _loopback(url: str) -> bool:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    return parsed.scheme in ("http", "https") and host in {"127.0.0.1", "localhost", "::1"}


def parse_received(value, now: datetime | None = None) -> datetime | None:
    """Turn a Gmail date label into an aware datetime. An unreadable label is not a time."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = (value or "").strip()
    if not text:
        return None
    for fmt in _RECEIVED_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=_NY)
    for fmt in ("%I:%M %p", "%H:%M"):
        try:
            clock = datetime.strptime(text, fmt)
        except ValueError:
            continue
        base = (now or datetime.now(_NY)).astimezone(_NY)
        return base.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
    return None


def code_for_current_attempt(text: str, received_at: datetime | None, not_before: datetime | None,
                             now: datetime | None = None) -> str | None:
    """Return a Progressive verification code only when it belongs to this login attempt."""
    match = _VERIFICATION_CODE.search(re.sub(r"\s+", " ", text or ""))
    if not match or received_at is None or not_before is None:
        return None
    received = received_at if received_at.tzinfo else received_at.replace(tzinfo=timezone.utc)
    started = not_before if not_before.tzinfo else not_before.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if received < started - _ATTEMPT_SKEW:
        return None
    if current - received > _CODE_LIFETIME:
        return None
    return match.group(1)


def read_authorized_code(cdp_url: str | None = None, connect=None, attempts: int = 2,
                         pause: float = 1.0, sleep=None, not_before: datetime | None = None) -> str | None:
    """Return a code from the already-open Gmail service, or None when this attempt has no fresh code.

    Raises MailboxUnavailable when the service cannot be attached. A public debugging address is refused.
    """
    url = (cdp_url if cdp_url is not None else os.environ.get("GMAIL_CDP_URL", "")).strip()
    if not url or not _loopback(url):
        raise MailboxUnavailable()
    opener = connect or _connect_loopback
    waiter = sleep or __import__("time").sleep
    for attempt in range(max(1, attempts)):
        try:
            payload = opener(url)
        except MailboxUnavailable:
            raise
        except Exception:
            raise MailboxUnavailable()
        if isinstance(payload, dict):
            text = payload.get("text") or ""
            received = parse_received(payload.get("received_at"))
        else:
            text, received = "", None
        code = code_for_current_attempt(text, received, not_before)
        if code:
            return code
        if attempt + 1 < attempts:
            waiter(pause)
    return None


def _connect_loopback(url: str) -> dict:
    """Attach to the running browser, read the newest matching row, and close only that tab."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    page = None
    try:
        browser = pw.chromium.connect_over_cdp(url, timeout=4000)
        contexts = list(browser.contexts)
        if not contexts:
            raise MailboxUnavailable()
        page = contexts[0].new_page()
        page.goto(GMAIL_SEARCH, wait_until="domcontentloaded", timeout=4000)
        data = page.evaluate(
            """() => {
                const row = document.querySelector('tr.zA') || document.querySelector('div[role="row"]');
                if (!row) return {text: '', received: ''};
                const dated = row.querySelector('span[title], time');
                const received = dated
                    ? (dated.getAttribute('title') || dated.getAttribute('datetime') || '')
                    : '';
                return {text: (row.innerText || '').slice(0, 2000), received: String(received).slice(0, 80)};
            }"""
        ) or {}
        return {"text": data.get("text") or "", "received_at": data.get("received") or ""}
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        try:
            pw.stop()
        except Exception:
            pass
