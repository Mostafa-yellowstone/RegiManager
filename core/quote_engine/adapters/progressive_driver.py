"""Browser driver for the Progressive agent portal.

Talks to the site through a small `Page` interface so the logic is testable without a browser. A Playwright
implementation (`PlaywrightPage`) is at the bottom. Rules learned live on Nov 25 2026:
- Typing appends: always clear a field first, then type, then read it back.
- Changing a dependent dropdown RESETS the fields after it: after each select, read back and set again once.
- Locate fields by their visible label, never by id (ids change on each render).
- The address needs the autocomplete suggestion clicked. Modals need an explicit close.
- Pace like a person (small random delays), one session, one step at a time. Never retry in a loop.
- A challenge, lockout or captcha page stops the run (PortalBlocked). We do not try to get around it.
"""
from __future__ import annotations

import os
import random
import time
from typing import Callable

from . import progressive_portal_spec as spec
from .progressive import PortalQuestion


class PortalBlocked(Exception):
    """The portal showed a challenge or lockout, or refused the browser outright. A human must look at it.

    `safe` says the text is our own wording (a page title and a screenshot file name), so the office may be shown it
    as it is instead of a generic line.
    """

    def __init__(self, message: str = "", safe: bool = True, rotate: bool = False, locks_login: bool = True):
        super().__init__(message)
        self.safe = safe
        self.rotate = rotate  # ignored. A portal refusal never replaces the browser profile.
        # True when the portal refused the session: the login stays off until a person reviews it.
        # False for a stop that is not a portal refusal, such as Chrome not open or the wrong page.
        self.locks_login = locks_login


class PortalValidation(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Page:  # interface
    def text(self) -> str: ...
    def fill(self, label: str, value: str) -> None: ...  # clear, type
    def read(self, label: str) -> str: ...
    def select(self, label: str, option: str) -> None: ...
    def click(self, label: str) -> None: ...
    def pick_suggestion(self, text: str) -> None: ...
    def screenshot(self) -> str: ...
    def close(self) -> None: ...


def _pause(lo=0.25, hi=0.9, sleep=time.sleep):
    sleep(random.uniform(lo, hi))


class ProgressiveBrowserDriver:
    USER_BOX = 'input#user1:visible'
    PASS_BOX = 'input[type="password"]:visible'
    LOGIN_BUTTON = "Log In"

    def __init__(self, page: Page, username: str, password: str, sleep: Callable[[float], None] = time.sleep,
                 ask: Callable[[str, str, str], str | None] | None = None, attended: bool = False,
                 server_mode: bool = False):
        self.page, self._user, self._pw, self._sleep = page, username, password, sleep
        # attended: driving a Chrome window a person opened and signed in to. Never type a password there.
        self.attended = attended
        # server_mode: the Linux quote server. One visible field, one submit, no invented customer facts, no screenshots.
        self.server_mode = bool(server_mode)
        self.errors_seen: list[str] = []
        self.notes: list[str] = []  # things the run decided and should say out loud, never silently
        # ask(key, question, tried) -> a new answer for that key, or None (timeout/cancel). Only whitelisted keys are ever asked.
        self.ask = ask

    @staticmethod
    def _answer_to_portal(key: str, answer: str) -> str | None:
        a = str(answer).strip()
        if key in ("marital_status", "residence"):
            return a.capitalize() if a else None
        if key == "vehicle_use":
            return {"personal": "Pleasure/Personal", "commute": "Commute"}.get(a.lower())
        if key == "annual_miles":
            return spec.miles_band(int(a)) if a.isdigit() else None
        return None

    # --- helpers
    def _reads_title(self) -> bool:
        return callable(getattr(self.page, "title", None))

    def _title(self) -> str:
        if not self._reads_title():
            return ""
        try:
            return (self.page.title() or "").strip()
        except Exception:
            return ""

    def _refused(self, head: str, tail: str = "", rotate: bool = False) -> PortalBlocked:
        """Our own wording and the page title. A refusal is reviewed by a person. The profile is not replaced."""
        title = self._title()
        where = f" (page title '{title[:60]}')" if title else ""
        shot = ""
        if not self.server_mode:
            try:
                shot = " Screenshot: " + os.path.basename(self.page.screenshot()) + "."
            except Exception:
                pass
        review = "An authorized person must review the carrier login before it is used again."
        tail = f"{tail} {review}".strip() if tail else review
        return PortalBlocked(f"{head}{where}." + (f" {tail}" if tail else "") + shot, rotate=False, locks_login=True)

    def _guard(self, signing_in: bool = False):
        """Stop before anything is typed when the page is a challenge, a lockout or the portal's refusal page."""
        if any(w in self._title().lower() for w in spec.BLOCK_TITLE_WORDS):
            if signing_in:
                raise self._refused("The portal refused this browser before it showed the sign-in form",
                                    "Nothing was typed and the login was not tried. This is the portal's browser check, not a wrong password.")
            raise self._refused("The portal refused this browser")
        t = self.page.text().lower()
        if any(m in t for m in spec.CHALLENGE_MARKERS):
            raise PortalBlocked("The portal showed a challenge or lockout page. Stopped. An authorized person must review the carrier login before it is used again.",
                                safe=True, locks_login=True, rotate=False)

    def _set(self, label: str, value: str, kind: str = "text", ask_key: str | None = None, tried: str = ""):
        try:
            return self._set_once(label, value, kind)
        except PortalQuestion as q:
            # The run is paused on this same page: a person gives an allowed answer, we apply it and carry on. No restart.
            if not (self.ask and ask_key):
                raise
            new = self.ask(ask_key, str(q), tried)
            portal_value = self._answer_to_portal(ask_key, new) if new else None
            if not portal_value:
                raise
            self._guard()
            self._set_once(label, portal_value, kind)  # one more try only; a second failure stops the run

    def _set_once(self, label: str, value: str, kind: str = "text"):
        for attempt in (1, 2):
            if kind == "select":
                self.page.select(label, value)
            else:
                self.page.fill(label, value)
            _pause(sleep=self._sleep)
            got = self.page.read(label)
            if value.lower() in (got or "").lower() or (got or "").lower().startswith(value.lower()[:6]) \
                    or (kind == "text" and "".join(ch for ch in got if ch.isalnum()) == "".join(ch for ch in value if ch.isalnum())):
                return
        shown = ""
        try:
            shown = self.page.read(label)
        except Exception:
            shown = ""
        raise PortalQuestion(f"Could not set '{label}' to '{value}': the page shows '{shown or 'nothing'}'. "
                             "A person must choose the right option in that dropdown.")

    def _errors(self) -> list[str]:
        out, lines = [], self.page.text().splitlines()
        for i, ln in enumerate(lines):
            if ln.strip().startswith("Error:"):
                msg = ln.strip()[6:].strip() or (lines[i + 1].strip() if i + 1 < len(lines) else "")
                if msg:
                    out.append(msg)
        return out

    def _follow_page(self, seconds: float = 0.0) -> str:
        """Move to the window the last click opened. Progressive puts the quote in its own window."""
        follow = getattr(self.page, "follow_new_page", None)
        if callable(follow):
            try:
                return follow(seconds) or ""
            except Exception:
                return ""
        return ""

    def _quote_page(self, words: tuple[str, ...], seconds: float = 10.0) -> None:
        """Land on the window that shows the next step's wording, waiting for a window that is slow to open."""
        self._follow_page(seconds)
        switch = getattr(self.page, "switch_to_page_with", None)
        if callable(switch):
            try:
                switch(words, seconds)
            except Exception:
                pass

    def _product_state(self, name: str) -> dict:
        """What the Select Product(s) modal says about this tile, or {} on a page that cannot report it."""
        reader = getattr(self.page, "product_state", None)
        if not callable(reader):
            return {}
        try:
            return reader(name) or {}
        except Exception:
            return {}

    def _pick_product(self, name: str) -> bool:
        picker = getattr(self.page, "pick_product", None)
        if callable(picker):
            try:
                if picker(name):
                    return True
            except Exception:
                pass
        self.page.click(name)  # the tile was not found as an element: try the label as before
        return True

    def _diag(self, method: str, name: str) -> dict:
        """Diagnostics only: never raises, never clicks, never changes what the run does."""
        fn = getattr(self.page, method, None)
        if not callable(fn):
            return {}
        try:
            return fn(name) or {}
        except Exception:
            return {}

    def _tile_diagnosis(self, name: str) -> list:
        """Six short lines about the AUTO tile, for a stop that has to be read in one screenshot. Diagnostics only."""
        d = self._diag("diag_read", name)
        clicked = getattr(self, "_diag_clicked", None) or d.get("centre")
        point = f"{clicked[0]},{clicked[1]}" if clicked else "not recorded"
        return [
            f"{name} would not select in the Select Product(s) window.",
            f"tile box {d.get('box') or '?'}; click used {point}",
            f"at that point: {d.get('at_point') or '?'}",
            f"tile html: {(d.get('html') or '-')[:250]}",
            f"input: {d.get('input') or 'none'}",
            f"click reached: {d.get('hit') or 'nothing'}",
        ]

    def _select_product(self, name: str = "AUTO") -> None:
        """Click the tile itself and check it took: Add Products is refused while nothing is selected."""
        for _ in (1, 2):
            self._diag("diag_arm", name)   # diagnostics only: marks the tile and watches for the click
            self._pick_product(name)
            self._diag_clicked = (self._diag("diag_read", name) or {}).get("centre")
            self._sleep(1)
            self._guard()
            st = self._product_state(name)
            if not st:
                return  # this page cannot report the selection: the click is all that can be done
            if st.get("checked") or st.get("selected") or st.get("red") is False:
                return
        lines = self._tile_diagnosis(name)
        dumper = getattr(self.page, "diag_dump", None)
        if callable(dumper) and not self.server_mode:
            try:
                path = dumper(name, lines) or ""
                if path:
                    lines[-1] = f"{lines[-1]} | dump: {path}"
            except Exception:
                pass
        raise PortalBlocked("\n".join(lines), safe=True, locks_login=False)

    def _wait_quote_page(self, words: tuple[str, ...], seconds: float = 30.0) -> bool:
        """Wait for the quote to be open: its window (or the same tab, moved on) showing the next step."""
        try:
            seconds = float(getattr(self.page, "quote_wait_seconds"))  # a page may ask for a shorter wait
        except Exception:
            pass
        switch = getattr(self.page, "switch_to_page_with", None)
        if not callable(switch):
            return True  # a page that cannot tell us; carry on as before
        deadline = time.time() + seconds
        while True:
            self._follow_page(0.25)
            switch = getattr(self.page, "switch_to_page_with", None)
            if callable(switch):
                try:
                    if switch(words, 0.25):
                        return True
                except Exception:
                    pass  # a failed look is not a page that opened: keep waiting
            if time.time() >= deadline:
                return False
            self._sleep(0.25)

    def _where_message(self) -> str:
        """Where the runner is and every tab it can see, so a stop says where it looked."""
        url = ""
        url_fn = getattr(self.page, "url", None)
        if callable(url_fn):
            try:
                url = (url_fn() or "")[:120]
            except Exception:
                url = ""
        report = getattr(self.page, "tabs_report", None)
        tabs = ""
        if callable(report):
            try:
                tabs = report()
            except Exception:
                tabs = ""
        return f" The runner is on {url or 'an unknown page'}." + (f" Open tabs: {tabs}." if tabs else "")

    def _refusal_line(self) -> str:
        """The page's own short message about the selection, so the stop repeats it instead of guessing."""
        import re
        try:
            lines = [x.strip() for x in self.page.text().splitlines() if x.strip()]
        except Exception:
            return ""
        for ln in lines:
            if len(ln) <= 160 and re.search(r"please .{0,40}(select|choose)|to continue|required", ln, re.I):
                return ln
        return ""

    def _next(self, step: str):
        button = spec.NEXT_BUTTON[step]
        self.page.click(button)
        self._follow_page(2)  # a Continue can open the next step in its own window
        _pause(1.0, 2.0, sleep=self._sleep)
        self._guard()
        if self._recover():
            # The quote came back with the steps already done. Submit this one again if its button is still there;
            # if the app moved on by itself, the next step's fields are what the caller fills.
            if button.upper() in self.page.text().upper():
                self.page.click(button)
                self._follow_page(2)
                _pause(1.0, 2.0, sleep=self._sleep)
                self._guard()
        errs = self._errors()
        if errs:
            self.errors_seen += errs
            raise PortalValidation(errs)

    def _recover(self) -> bool:
        """The quote app's own error page instead of the next step (recorded Nov 24: 'An error has occurred').

        The page offers RECOVER QUOTE, and the steps already done stay done, so the run carries on instead of
        starting the quote again.
        """
        try:
            said = self.page.text().lower()
        except Exception:
            return False
        if not any(w in said for w in spec.ERROR_PAGE_MARKERS):
            return False
        try:
            self.page.click(spec.RECOVER_BUTTON)
        except Exception:
            raise PortalQuestion("The quote app showed its error page and RECOVER QUOTE could not be clicked. "
                                 "A person must recover the quote in the portal.")
        _pause(8, 12, sleep=self._sleep)
        self._guard()
        self.notes.append("The quote app showed its error page after a step; clicked RECOVER QUOTE and carried on.")
        return True

    def _set_pairs(self, pairs: list[tuple]) -> None:
        """Set every field on a page, then read it again and set any dropdown that came back blank.

        A pair is (label, value, kind) or (label, value, kind, ask_key, tried) when a person may be asked for the
        value instead. One change on this portal can blank another dropdown: the recorded session lost Years
        Licensed twice and the BI limits and titled-owner answers once. What worked there was re-reading the page and
        setting the blank one again, so that is what this does, three rounds at most, then it stops naming the fields.
        """
        for p in pairs:
            if len(p) > 3:
                self._set(p[0], p[1], p[2], p[3], p[4])
            else:
                self._set(p[0], p[1], p[2])
        blank: list[tuple] = []
        for _ in range(3):
            blank = []
            for p in pairs:
                if p[2] != "select":
                    continue
                try:
                    shown = (self.page.read(p[0]) or "").strip()
                except Exception:
                    shown = ""
                if shown.lower() in ("", "blank", "--"):
                    blank.append(p)
            if not blank:
                return
            for p in blank:
                self._set_once(p[0], p[1], p[2])
        if blank:
            names = "; ".join(f"{p[0]} should be '{p[1]}'" for p in blank)
            raise PortalQuestion(f"The portal keeps clearing these dropdowns: {names}. A person must set them.")

    @staticmethod
    def _us_date(value: str) -> str:
        """MM/DD/YYYY, the way both recorded quotes typed it into the portal's date boxes."""
        v = str(value or "").strip()
        if len(v) == 10 and v[4] == "-":
            return f"{v[5:7]}/{v[8:10]}/{v[:4]}"
        if len(v) == 8 and v.isdigit():
            return f"{v[:2]}/{v[2:4]}/{v[4:]}"
        return v

    @staticmethod
    def _deductible(value) -> str:
        """A deductible the way the dropdown prints it: $1,000."""
        v = str(value if value is not None else "").strip()
        if v.isdigit():
            return "${:,.0f}".format(float(v))
        return v or spec.DEDUCTIBLE_DEFAULT

    # --- ProgressiveDriver protocol
    def login(self, otp: Callable[[], str]) -> None:
        if self.attended:
            # The window is the agent's own: it is signed in, or a person signs it in. Nothing is typed here, ever.
            # The page is given time to finish rendering before it is judged, and the tab is named if it is not signed in.
            if self._wait_signed_in():
                return
            where = ""
            url_fn = getattr(self.page, "url", None)
            if callable(url_fn):
                try:
                    where = f" (the tab is on {(url_fn() or '')[:80]})"
                except Exception:
                    where = ""
            raise PortalBlocked(f"The Progressive tab is not signed in{where}. Sign in in that window, then run the "
                                "quote again. Nothing was typed here.", safe=True, locks_login=False)
        if self.server_mode:
            self._login_server(otp)
            return
        # A browser the portal refuses never shows a sign-in form, so say that at once instead of waiting 20 seconds for
        # a field that will never appear. A profile that still holds the session is signed in already: nothing to type,
        # no login code to ask for, and no login attempt to spend.
        if self._reads_title():
            if self._wait_sign_in_state() == "signed_in":
                return
        else:
            self._guard()
        self.page.fill("User ID", self._user)
        _pause(0.4, 1.1, sleep=self._sleep)
        self.page.fill("User Password", self._pw)
        _pause(0.4, 1.1, sleep=self._sleep)
        self.page.click("Log In")
        state = self._wait_login_outcome()
        if state == "otp":
            # Progressive asks for a one-time passcode e-mailed to the account. A person types it in Regi. Resend and Cancel are never clicked.
            code = otp()  # blocks until the code is typed in the Regi modal; raises OtpNotFound on timeout
            self.page.fill("One-time passcode", code)
            self.page.click("Continue")
            state = self._wait_login_outcome(after_code=True)
            if state == "otp":
                raise PortalBlocked(self._login_problem("The login code was not accepted. Stopped without trying again."))
        if state == "stuck":
            raise PortalBlocked(self._login_problem("Sign-in did not go through, the browser is still on the login page. Stopped without trying again, so the login does not get locked."))
        self._guard()

    def _require_one(self, counter: str, key: str, what: str) -> None:
        try:
            count = int(getattr(self.page, counter)(key))
        except Exception:
            count = -1
        if count != 1:
            raise PortalBlocked(f"The {what} was not a single visible control. Nothing was typed.",
                                safe=True, locks_login=False, rotate=False)

    def _login_server(self, otp: Callable[[], str]) -> None:
        """One submit on the Linux server. Signed-in means the portal's own signed-in wording, not a URL change."""
        self._guard(signing_in=True)
        if self._signed_in():
            return
        self._require_one("count_visible", self.USER_BOX, "username field")
        self._require_one("count_visible", self.PASS_BOX, "password field")
        self._require_one("count_exact", self.LOGIN_BUTTON, "Log In button")
        self.page.fill_selector(self.USER_BOX, self._user)
        self.page.fill_selector(self.PASS_BOX, self._pw)
        self.page.click_exact(self.LOGIN_BUTTON)
        state = self._wait_server_login()
        if state == "refused":
            raise PortalBlocked("The portal refused this browser. Stopped. Nothing was submitted again.",
                                safe=True, locks_login=True, rotate=False)
        if state == "rejected":
            raise PortalBlocked("The portal refused the login. The password was not typed again.",
                                safe=True, locks_login=True, rotate=False)
        if state == "otp":
            code = otp()
            self.page.fill("One-time passcode", code)
            self.page.click("Continue")
            state = self._wait_server_login(after_code=True)
            if state != "ok":
                raise PortalBlocked("The login code was not accepted. Stopped without trying again.",
                                    safe=True, locks_login=True, rotate=False)
            return
        if state != "ok":
            raise PortalBlocked("Sign-in did not go through. Stopped without trying again.",
                                safe=True, locks_login=False, rotate=False)

    def _wait_server_login(self, after_code: bool = False) -> str:
        """'ok' only when signed-in markers are on the page. Leaving /login is not enough."""
        for _ in range(20):
            self._guard()
            t = self.page.text().lower()
            if any(m in t for m in spec.CHALLENGE_MARKERS):
                return "refused"
            if any(w in t for w in ("incorrect", "invalid", "does not match", "not recognized", "locked", "too many")):
                return "rejected"
            if any(m in t for m in self.OTP_PAGE_MARKERS) and not after_code:
                return "otp"
            if self._signed_in():
                return "ok"
            self._sleep(1)
        if self._signed_in():
            return "ok"
        t = self.page.text().lower()
        if any(m in t for m in spec.CHALLENGE_MARKERS):
            return "refused"
        if after_code and any(m in t for m in self.OTP_PAGE_MARKERS):
            return "rejected"
        if any(w in t for w in ("incorrect", "invalid", "does not match", "locked")):
            return "rejected"
        return "stuck"

    LOGIN_ERROR_WORDS = ("invalid", "incorrect", "does not match", "not recognized", "locked", "disabled", "expired", "try again",
                         "unable", "unsuccessful", "error", "verify", "verification", "security", "reset your password", "change your password")
    OTP_PAGE_MARKERS = spec.OTP_MARKERS + ("reauthenticated",)

    def _sign_in_form_shown(self) -> bool:
        t = self.page.text().lower()
        return any(m in t for m in spec.SIGN_IN_FORM_MARKERS)

    def _signed_in(self) -> bool:
        """The saved profile still holds the portal's session: the page is the signed-in portal, not the sign-in form."""
        t = self.page.text().lower()
        return any(m in t for m in spec.SIGNED_IN_MARKERS) and not self._sign_in_form_shown()

    def _wait_signed_in(self, seconds: int = 20) -> bool:
        """True when the attached tab is past the sign-in form. A tab that is still rendering is not judged at once."""
        for _ in range(max(1, seconds)):
            self._guard(signing_in=True)
            if self._signed_in():
                return True
            self._sleep(1)
        return False

    def _wait_sign_in_state(self, seconds: int = 20) -> str:
        """'form' when the sign-in form is showing, 'signed_in' when the saved profile still holds the session.

        Anything else after the wait is the portal refusing this browser, not a slow page, and it stops the run here.
        """
        for _ in range(seconds):
            self._guard(signing_in=True)
            if self._sign_in_form_shown():
                return "form"
            if self._signed_in():
                return "signed_in"
            self._sleep(1)
        self._guard(signing_in=True)
        raise self._refused("The portal did not show its sign-in form",
                            "Nothing was typed and the login was not tried. This is the portal's browser check, not a wrong password.")

    def _on_login_page(self) -> bool:
        url_fn = getattr(self.page, "url", None)
        if callable(url_fn):
            try:
                return "/login" in (url_fn() or "").lower()
            except Exception:
                return False
        return False

    def _wait_login_outcome(self, after_code: bool = False) -> str:
        """Returns 'ok' (left the login page), 'otp' (passcode page showing) or 'stuck' (still on login after 20 s).
        The passcode page loads some seconds after Log In, so a single look right after the click is not enough."""
        for _ in range(20):
            self._guard()
            t = self.page.text().lower()
            otp_page = any(m in t for m in self.OTP_PAGE_MARKERS)
            if otp_page and not after_code:
                return "otp"
            if not otp_page and not self._on_login_page():
                return "ok"
            self._sleep(1)
        t = self.page.text().lower()
        if any(m in t for m in self.OTP_PAGE_MARKERS):
            return "otp"
        return "stuck"

    def _login_problem(self, head: str) -> str:
        """Our wording plus the portal's own short messages (never a line that holds the password) and a local screenshot name."""
        shot = ""
        if not self.server_mode:
            try:
                shot = f" Screenshot saved on this PC: {os.path.basename(self.page.screenshot())}."
            except Exception:
                pass
        seen = []
        for ln in (x.strip() for x in self.page.text().splitlines() if x.strip()):
            low = ln.lower()
            if len(ln) <= 160 and any(w in low for w in self.LOGIN_ERROR_WORDS) and ln not in seen and not (len(self._pw) >= 4 and self._pw in ln):
                seen.append(ln)
        said = (" The portal says: " + " | ".join(seen[:3])) if seen else " The portal showed no message."
        return head + said[:400] + shot

    # The dedicated New Quote page. The same clicks failed on /home/ in the recorded November session and worked
    # on the first try here, so every run starts from this page.
    START_URL = "https://www.foragentsonly.com/newbusiness/newquote/"

    def _start_controls(self) -> dict:
        """The State box and the Select Product(s) control, found by element in the tab and its frames."""
        finder = getattr(self.page, "start_controls", None)
        if callable(finder):
            try:
                found = finder() or {}
            except Exception:
                found = {}
            return {"state": found.get("state"), "product": found.get("product"),
                    "seen": list(found.get("seen") or [])}
        return {"state": None, "product": None, "seen": []}

    def _on_start_page(self) -> dict:
        """What the tab shows: the two controls (by element), else the wording as a last resort.

        {"state", "product", "seen", "ready", "by_text", "why"} - "why" names the check that failed, for the stop.
        """
        found = self._start_controls()
        found["ready"] = found["state"] is not None and found["product"] is not None
        found["by_text"] = False
        found["why"] = ""
        if found["ready"]:
            return found
        if "select product" in self.page.text().lower():
            found["ready"], found["by_text"] = True, True  # last resort: the wording is there even if the controls were not found
            return found
        missing = [n for n, k in (("the State box", "state"), ("Select Product(s)", "product")) if found[k] is None]
        found["why"] = " and ".join(missing) + (" was" if len(missing) == 1 else " were") + " not found"
        return found

    def _open_start_page(self) -> bool:
        """Put the tab on the New Quote page ourselves. The tab is signed in, so this is safe and beats a stop."""
        goto = getattr(self.page, "goto", None)
        if not callable(goto):
            return False
        try:
            goto(self.START_URL)
        except Exception:
            return False
        self._sleep(3)
        for _ in range(max(1, int(getattr(self.page, "wait_seconds", 20) or 20))):
            self._guard()
            if self._on_start_page()["ready"]:
                return True
            self._sleep(1)
        return False

    def _choose_state(self, found: dict, state: str) -> None:
        el = found.get("state")
        if el is None:
            self.page.select("State", state)
            return
        ms = int(getattr(self.page, "action_ms", 15000) or 15000)
        try:
            el.select_option(label=state, timeout=ms)
        except Exception:
            el.select_option(value=state, timeout=ms)  # the option's value can differ from what it shows

    def _click_product(self, found: dict) -> None:
        el = found.get("product")
        if el is None:
            self.page.click("Select Product(s)")
            return
        el.click(timeout=int(getattr(self.page, "action_ms", 15000) or 15000))
        self._follow_page()

    def _add_products(self) -> None:
        """Click Add Products to Quote, then wait for the quote itself to open. A refusal is reported, not walked past."""
        el = None
        finder = getattr(self.page, "find_control", None)
        if callable(finder):
            try:
                el = finder(("add products", "add to quote"))
            except Exception:
                el = None
        if el is not None:
            try:
                el.click(timeout=int(getattr(self.page, "action_ms", 15000) or 15000))
            except Exception:
                self.page.click("Add Products to Quote")
        else:
            self.page.click("Add Products to Quote")
        self._follow_page(10)  # the note beside the button says the quote opens in another application
        if self._wait_quote_page(("first name", "named insured", "date of birth"), 30):
            return
        said = self._refusal_line()
        st = self._product_state("AUTO")
        if said:
            raise PortalBlocked(f"The quote did not open. The page says: {said}", safe=True, locks_login=False)
        raise PortalBlocked("The quote did not open after Add Products to Quote. The Select Product(s) window is "
                            f"still there (AUTO selected: {bool(st.get('checked') or st.get('selected'))}).",
                            safe=True, locks_login=False)

    def new_auto_quote(self, state: str) -> None:
        self._guard()
        # Start from the New Quote page itself, then let the page settle before the state and product steps.
        self._open_start_page()
        found = self._on_start_page()
        if not found["ready"]:
            seen = ", ".join(found["seen"][:8]) or "none"
            frames = ""
            report = getattr(self.page, "frames_report", None)
            if callable(report):
                try:
                    frames = f" Read: {report()[:150]}."
                except Exception:
                    frames = ""
            raise PortalBlocked("The Progressive tab is not on the page where a new quote starts, and opening "
                                f"{self.START_URL} in it did not change that. Element check: {found['why']} in the tab, "
                                f"and the page text has no 'Select Product'. Controls seen: {seen}.{frames}",
                                safe=True, locks_login=False)
        self._choose_state(found, state)
        self._click_product(found)              # opens the Select Product(s) window
        self._select_product("AUTO")            # the tile itself, checked before going on
        self._add_products()                    # Add Products to Quote, then the quote window must open
        _pause(3, 5, sleep=self._sleep)
        self._guard()

    def enter_drivers(self, drivers: list[dict], answers: dict) -> None:  # Named insured + household
        self._quote_page(("first name", "named insured"))
        if callable(getattr(self.page, "switch_to_page_with", None)):
            # Re-resolved above: if the drivers form is still not on the page we drive, stop instead of typing nowhere.
            t = self.page.text().lower()
            if "first name" not in t and "named insured" not in t:
                raise PortalBlocked("The quote window is not open, so the driver form was not typed. The quote opens "
                                    "in its own window after Add Products to Quote." + self._where_message(),
                                    safe=True, locks_login=False)
        d, ni = drivers[0], spec.NAMED_INSURED
        a = d.get("address") or {}
        self._set(ni["first_name"], d["first_name"]); self._set(ni["last_name"], d["last_name"])
        if d.get("middle"):
            self._set(ni["middle"], d["middle"])
        if d.get("suffix"):
            self._set(ni["suffix"], d["suffix"], "select")
        # The date box is masked: both recorded quotes typed MM/DD/YYYY into it.
        self._set(ni["dob"], self._us_date(d["dob"]))
        gender = str(d.get("gender") or "").strip()
        if self.server_mode:
            if not gender:
                raise PortalQuestion("The driver's gender is missing.")
        elif not gender:
            self.notes.append("Gender was not on the customer record: used Male.")
            gender = "M"
        self._set(ni["gender"], {"M": "Male", "F": "Female"}.get(gender.upper(), gender.capitalize()), "select")
        if d.get("phone"):
            self._set(ni["phone"], "".join(c for c in d["phone"] if c.isdigit())[-10:])
        self._set(ni["zip"], a.get("zip", "")); self._set(ni["city"], a.get("city", ""))
        self.page.fill(ni["address1"], a.get("line1", "")); _pause(sleep=self._sleep); self.page.pick_suggestion(a.get("line1", ""))
        state = str(a.get("state") or "").strip()
        if state:
            self._confirm_select(ni["state"], spec.state_name(state))
        if self.server_mode:
            if answers.get("disclosure_accepted") is not True:
                raise PortalQuestion("Customer disclosure acceptance is missing.")
            self._set(ni["disclosure"], "Yes", "select")
        else:
            self._set(ni["moved"], "No", "select")
            self._set(ni["disclosure"], "Yes", "select")
        self._next("Named Insured")
        self._pending_drivers = drivers

    def _confirm_select(self, label: str, want: str) -> str:
        """Leave a dropdown alone when it already shows a value, set it only when it is blank.

        The portal prefills State from the state chosen on the start page, so a value there is the one asked for.
        """
        shown = ""
        try:
            shown = (self.page.read(label) or "").strip()
        except Exception:
            shown = ""
        if shown and shown.lower() not in ("blank", "--"):
            return shown
        self._set(label, want, "select")
        return want

    def enter_vehicles(self, vehicles: list[dict], answers: dict) -> None:
        v, vh = vehicles[0], spec.VEHICLE
        self._set(vh["effective"], v.get("effective_date", "").replace("/", ""))
        self.page.fill(vh["vin"], v["vin"]); self.page.click("Search for and verify the VIN")
        _pause(2, 3, sleep=self._sleep)
        if "VERIFIED" not in self.page.text():
            raise PortalQuestion("The portal could not verify the VIN.")
        if self.server_mode:
            self._enter_server_facts(v, answers)
            return
        self._set(vh["owned_for"], v.get("owned_for", "Less than 1 month"), "select")
        self._set(vh["use"], "Pleasure/Personal" if answers.get("vehicle_use") == "personal" else "Commute", "select", "vehicle_use", str(answers.get("vehicle_use", "")))
        self._set(vh["for_hire"], "No", "select")
        self._set(vh["miles"], spec.miles_band(int(answers.get("annual_miles", 10000))), "select", "annual_miles", str(answers.get("annual_miles", 10000)))
        self._next("Products")
        hh = spec.HOUSEHOLD
        self._set_pairs([
            (hh["marital"], answers.get("marital_status", "single").capitalize(), "select", "marital_status",
             str(answers.get("marital_status", "single"))),
            (hh["license_type"], "Personal Auto", "select"),
            (hh["license_status"], "Valid", "select"),
            (hh["years_licensed"], "3 years or more", "select"),
        ])
        self._next("Household Members")
        ad = spec.ADDITIONAL
        # No customer email is entered on this form, so paperless stays No (recorded on both quotes).
        self._set_pairs([
            (ad["prior"], "Yes, currently insured", "select"),
            (ad["term12"], "Yes", "select"),
            (ad["prior_pgr"], "No", "select"),
            (ad["prior_bi"], "State Minimum Limits", "select"),
            (ad["prior_years"], "At least 1 year but less than 3 years", "select"),
            (ad["titled"], "Yes", "select"),
            (ad["everyone"], "Yes", "select"),
            (ad["pip_claims"], "0", "select"),
            (ad["residents"], "1", "select"),
            (ad["residence"], answers.get("residence", "other").capitalize(), "select", "residence",
             str(answers.get("residence", "other"))),
            (ad["paperless"], "No", "select"),
        ])
        self.page.click(spec.NO_ADDITIONAL_RISKS)
        self._next("Additional Details")

    @staticmethod
    def _portal_label(value) -> str:
        text = str(value).strip()
        return text.capitalize() if text.islower() else text

    def _need(self, answers: dict, key: str, question: str):
        val = answers.get(key)
        if val is None or (isinstance(val, str) and not val.strip()):
            raise PortalQuestion(question)
        return val

    def _enter_server_facts(self, v: dict, answers: dict) -> None:
        """Type only facts the quote request already has. A missing one stops the run."""
        vh, hh, ad = spec.VEHICLE, spec.HOUSEHOLD, spec.ADDITIONAL
        if v.get("owned_for"):
            self._set(vh["owned_for"], v["owned_for"], "select")
        use = str(self._need(answers, "vehicle_use", "Vehicle usage is missing.")).strip().lower()
        mapped = {"personal": "Pleasure/Personal", "pleasure": "Pleasure/Personal", "commute": "Commute"}.get(use)
        if not mapped:
            raise PortalQuestion("Vehicle usage is missing.")
        self._set(vh["use"], mapped, "select", "vehicle_use", use)
        if answers.get("for_hire"):
            self._set(vh["for_hire"], self._portal_label(answers["for_hire"]), "select")
        miles = self._need(answers, "annual_miles", "Annual mileage is missing.")
        try:
            band = spec.miles_band(int(miles))
        except (TypeError, ValueError):
            raise PortalQuestion("Annual mileage is missing.")
        self._set(vh["miles"], band, "select", "annual_miles", str(miles))
        self._next("Products")
        self._set_pairs([
            (hh["marital"], self._portal_label(self._need(answers, "marital_status", "Marital status is missing.")), "select",
             "marital_status", str(answers.get("marital_status", ""))),
            (hh["license_status"], self._portal_label(self._need(answers, "license_status", "License status is missing.")), "select"),
            (hh["years_licensed"], self._portal_label(self._need(answers, "years_licensed", "Years licensed is missing.")), "select"),
        ])
        if answers.get("license_type"):
            self._set(hh["license_type"], self._portal_label(answers["license_type"]), "select")
        self._next("Household Members")
        risks = answers.get("additional_risks")
        if risks is None or str(risks).strip() == "":
            raise PortalQuestion("Additional risks are missing.")
        self._set_pairs([
            (ad["prior"], self._portal_label(self._need(answers, "prior_insurance", "Prior insurance is missing.")), "select"),
            (ad["prior_bi"], self._portal_label(self._need(answers, "prior_limits", "Prior insurance limits are missing.")), "select"),
            (ad["prior_years"], self._portal_label(self._need(answers, "prior_years", "Prior insurance duration is missing.")), "select"),
            (ad["pip_claims"], str(self._need(answers, "previous_claims", "Previous claims are missing.")).strip(), "select"),
            (ad["residents"], str(self._need(answers, "household_residents", "Household residents are missing.")).strip(), "select"),
        ])
        if answers.get("prior_term"):
            self._set(ad["term12"], self._portal_label(answers["prior_term"]), "select")
        if answers.get("residence"):
            self._set(ad["residence"], self._portal_label(answers["residence"]), "select", "residence", str(answers["residence"]))
        if str(risks).strip().lower() in ("none", "no additional risks apply"):
            self.page.click(spec.NO_ADDITIONAL_RISKS)
        else:
            raise PortalQuestion("Additional risks need a person to answer them.")
        self._next("Additional Details")

    def set_coverage(self, coverage: dict) -> None:
        """Type the coverages the quote or the approved template named. Order matters: BI/PD first (it clears UM/UIM)."""
        self._guard()
        cl = spec.COVERAGE
        missing = [label for label, key in (
            ("liability", "bi_pd"), ("medical payments", "med_pay"), ("OBEL", "obel"), ("snapshot", "snapshot"),
        ) if coverage.get(key) in (None, "")]
        if missing:
            raise PortalQuestion("Coverage selections are missing: " + ", ".join(missing) + ".")
        bi = str(coverage["bi_pd"])
        um = spec.UM_UIM_OPTIONS.get(bi)
        if um is None:
            raise PortalQuestion(f"No recorded UM/UIM option for liability {bi}.")
        try:
            obel = spec.COVERAGE_OPTIONS["obel"][int(coverage["obel"])]
            med = spec.COVERAGE_OPTIONS["med_pay"][int(coverage["med_pay"])]
        except (KeyError, TypeError, ValueError):
            raise PortalQuestion("Coverage selections are missing: medical payments or OBEL is not a recorded option.")
        veh = (coverage.get("vehicles") or [{}])[0]
        if "comp_collision" not in veh:
            raise PortalQuestion("Whether this vehicle needs comprehensive and collision is missing.")
        pairs = [(cl["bi_pd"], bi, "select"), (cl["um_uim"], um, "select"),
                 (cl["obel"], obel, "select"), (cl["med_pay"], med, "select")]
        if veh.get("comp_collision"):
            if veh.get("deductible_comp") in (None, "") or veh.get("deductible_collision") in (None, ""):
                raise PortalQuestion("Comprehensive and collision deductibles are missing.")
            pairs.append((cl["comp"], self._deductible(veh.get("deductible_comp")), "select"))
            pairs.append((cl["collision"], self._deductible(veh.get("deductible_collision")), "select"))
        pairs.append((cl["snapshot"], str(coverage["snapshot"]), "select"))
        self._set_pairs(pairs)
        self.page.click("RECALCULATE")
        _pause(4, 7, sleep=self._sleep)
        self._guard()
        errs = self._errors()
        if errs:
            self.errors_seen += errs
            raise PortalValidation(errs)
        if "$ --" in self.page.text():
            raise PortalQuestion("The portal did not return a premium after Recalculate.")

    def read_indicative(self) -> float | None:
        """Premium shown on the Coverages page after Recalculate. Read only, no click. None when not shown."""
        return self._read_total()

    def go_to_portfolio(self) -> None:
        self.page.click("PORTFOLIO (SUBMIT")
        _pause(2, 4, sleep=self._sleep)
        self._guard()
        errs = self._errors()
        if errs:
            self.errors_seen += errs
            raise PortalValidation(errs)

    def go_to_point_of_sale(self) -> None:
        """Only called after the user approved the money gate. Orders CLUE and MVR. Never binds."""
        self.go_to_portfolio()
        self.rate_before_pos = self._read_total()
        self.page.click("POINT OF SALE")
        _pause(2, 4, sleep=self._sleep)
        self._guard()
        t = self.page.text()
        if spec.POINT_OF_SALE["order_button"] not in t.upper():
            raise PortalQuestion("The Point of Sale page did not look as recorded.")
        self.page.click(spec.POINT_OF_SALE["order_button"])
        _pause(15, 25, sleep=self._sleep)
        self._guard()
        t = self.page.text()
        if t.count("Ordered") - t.count("Not Ordered") < 2:
            raise PortalQuestion("CLUE and MVR did not show as Ordered.")
        self._pos_text = t

    def _read_total(self, text: str | None = None) -> float | None:
        import re
        t = self.page.text() if text is None else text
        for pat in spec.PREMIUM_PATTERNS:
            m = re.search(pat, t, re.I)
            if m:
                return float(m.group(1).replace(",", ""))
        return None

    def read_rate(self) -> dict:
        """Post-POS rate is read from the Portfolio page, with the alerts seen on Point of Sale."""
        t = getattr(self, "_pos_text", "")
        alerts = [ln.strip() for ln in t.splitlines()
                  if any(k.lower() in ln.lower() for k in ("prior damage", "pre-binding", "no lapse", "may impact rate"))]
        self.page.click("PORTFOLIO")
        _pause(3, 5, sleep=self._sleep)
        self._guard()
        after = self._read_total()
        before = getattr(self, "rate_before_pos", None)
        if after is None and t:
            # The Point of Sale page prints the same total; say so rather than report no rate at all.
            after = self._read_total(t)
            if after is not None:
                alerts.append("The premium was read from the Point of Sale page: the Portfolio page showed no total.")
        if after is None:
            raise PortalQuestion("Could not read the premium on the Portfolio page.")
        if before and after > before * 1.10:
            alerts.append(f"Rate rose after Point of Sale: {before:,.2f} -> {after:,.2f}.")
        return {"premium_term": after, "premium_monthly": None, "term_months": 6, "ref": "", "alerts": alerts,
                "rate_before_pos": before}

    def screenshot(self) -> str:
        return self.page.screenshot()

    def close(self) -> None:
        self.page.close()
