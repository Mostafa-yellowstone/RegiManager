"""Read one Progressive login code from the Gmail browser that is already running.

Production keeps that browser open under regi-gmail-browser.service on display :99.
This module never launches a second browser against the same profile, never closes the
service, and only talks to a debugging port on this machine.
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

from core.quote_engine.otp import extract_code

GMAIL_SEARCH = "https://mail.google.com/mail/u/0/#search/from%3Aprogressive+newer_than%3A1d"


class MailboxUnavailable(Exception):
    """The running Gmail service could not be reached. The profile was not opened."""


def _loopback(url: str) -> bool:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    return parsed.scheme in ("http", "https") and host in {"127.0.0.1", "localhost", "::1"}


def read_authorized_code(cdp_url: str | None = None, connect=None, attempts: int = 4,
                         pause: float = 5.0, sleep=None) -> str | None:
    """Return a code from the already-open Gmail service, or None if the mailbox has no code yet.

    Raises MailboxUnavailable when the service cannot be attached. A public debugging address is refused.
    """
    url = (cdp_url if cdp_url is not None else os.environ.get("GMAIL_CDP_URL", "")).strip()
    if not url or not _loopback(url):
        raise MailboxUnavailable()
    opener = connect or _connect_loopback
    waiter = sleep or __import__("time").sleep
    last = ""
    for attempt in range(max(1, attempts)):
        try:
            last = opener(url) or ""
        except MailboxUnavailable:
            raise
        except Exception as exc:
            raise MailboxUnavailable() from exc
        code = extract_code(last)
        if code:
            return code
        if attempt + 1 < attempts:
            waiter(pause)
    return None


def _connect_loopback(url: str) -> str:
    """Attach to the running browser, open one tab, read it, and close only that tab."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    browser = None
    page = None
    try:
        browser = pw.chromium.connect_over_cdp(url)
        contexts = list(browser.contexts)
        if not contexts:
            raise MailboxUnavailable()
        page = contexts[0].new_page()
        page.goto(GMAIL_SEARCH, wait_until="domcontentloaded", timeout=20000)
        return (page.inner_text("body") or "")[:20000]
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        # connect_over_cdp: do not call browser.close(). That would stop the Gmail service.
        try:
            pw.stop()
        except Exception:
            pass
