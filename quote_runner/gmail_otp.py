"""Read one Progressive login code from the already authenticated Gmail browser profile.

The profile stays separate from the Progressive quote browser. The code is returned to the caller
and is not logged. A missing profile or a locked browser is an unavailable mailbox, not a failure
of the quote.
"""
from __future__ import annotations

import os

from core.quote_engine.otp import extract_code


def read_authorized_code(profile_dir: str | None = None, fetch=None) -> str | None:
    folder = profile_dir if profile_dir is not None else os.environ.get("GMAIL_PROFILE_DIR", "")
    if not folder:
        return None
    reader = fetch or _read_profile_text
    try:
        text = reader(folder)
    except Exception:
        return None
    if not text:
        return None
    return extract_code(text)


def _read_profile_text(profile_dir: str) -> str:
    """Open the saved Gmail profile, read the newest visible mail text, and close it."""
    if not os.path.isdir(profile_dir):
        return ""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile_dir,
            headless=True,
            locale="en-US",
            timezone_id="America/New_York",
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://mail.google.com/mail/u/0/#search/from%3Aprogressive+newer_than%3A1d", wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(1500)
            return page.inner_text("body")[:20000]
        finally:
            context.close()
