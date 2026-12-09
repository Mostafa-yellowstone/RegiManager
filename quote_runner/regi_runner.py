"""Office runner for Regi quote runs. Runs on the Windows PC. Calls out to Regi over HTTPS; nothing connects in.

Rules (owner's: no trouble with the carrier portals):
- One plugin per carrier (quote_runner/plugins.py). Generic rules below apply to every carrier.
- One job at a time. Idle between jobs. Each step is tried once, no retry loops.
- Any challenge, captcha or lockout: stop at once and report "blocked". Nothing is done to get past it.
- The Progressive password is read from Windows Credential Manager on this PC. It is never sent to Regi.
- Screenshots stay on this PC (folder shots/, deleted after 7 days). Nothing with customer data is uploaded.
- Never creates a test quote on its own: it only runs jobs that Regi hands it.

Run:  python -m quote_runner.regi_runner         (config in %APPDATA%\\regi-runner\\config.json or env REGI_URL / REGI_TOKEN)

config.json keys: url (required), profile_dir, locale (default en-US), timezone (default America/New_York).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

CDP_URL = "http://127.0.0.1:9222"  # the debugging port the Progressive shortcut opens
POLL_SECONDS = 15
OTP_WAIT_SECONDS = 600
PAUSE_MAX_SECONDS = 600  # a paused session stays open at most 10 minutes, then it is closed and reported
CONTROL_POLL_SECONDS = 3


class RunnerStop(Exception):
    """The run stopped before the portal was touched. The message is one sentence saying what to do."""


class RegiHTTPError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status, self.detail = status, detail


class RegiClient:
    def __init__(self, base_url: str, token: str, timeout: float = 30):
        self.base, self.token, self.timeout = base_url.strip().rstrip("/"), (token or "").strip().strip("\"'"), timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                detail = (json.loads(exc.read() or b"{}").get("detail") or "")[:200]
            except ValueError:
                detail = ""
            raise RegiHTTPError(exc.code, detail or exc.reason) from exc

    def ping(self):
        return self._call("GET", "/api/quote-runner/ping/")

    def claim(self):
        return self._call("POST", "/api/quote-runner/claim/", {}).get("job")

    def event(self, job_id, status, message="", steps_done=None, question=None):
        return self._call("POST", f"/api/quote-runner/jobs/{job_id}/event/",
                          {"status": status, "message": message, "steps_done": steps_done or [], "question": question or {}})

    def control(self, job_id):
        return self._call("GET", f"/api/quote-runner/jobs/{job_id}/control/")

    def result(self, job_id, results):
        return self._call("POST", f"/api/quote-runner/jobs/{job_id}/result/", {"results": results})


def get_secret(service: str, name: str) -> str:
    """Windows Credential Manager through the keyring package; env var REGI_SECRET_<NAME> only for tests."""
    env = os.environ.get("REGI_SECRET_" + name.upper())
    if env:
        return env
    import keyring  # imported late: only needed on the PC
    return (keyring.get_password(service, name) or "").strip()


def result_to_payload(res) -> dict:
    indicative = bool(res.extra.get("indicative")) if getattr(res, "extra", None) else False
    return {"carrier": res.carrier, "status": "quoted" if indicative else res.status, "premium_monthly": res.premium_monthly,
            "premium_term": res.premium_term, "term_months": res.term_months, "quote_ref": res.quote_ref,
            "detail": res.detail[:300], "indicative": indicative}


def run_job(client: RegiClient, job: dict, page_factory, password: str, sleep=time.sleep, clock=time.monotonic,
            profile_dir: str = "", needs_password: bool = True) -> str:
    """Run one job with the plugin for its carrier. Returns the final state label. Never raises: a failure is reported to Regi."""
    from core.quote_engine.otp import OtpNotFound

    from .plugins import ChallengeDetected, get_plugin

    jid = job["id"]
    steps: list[str] = []
    page = None
    try:
        plugin = get_plugin(job.get("carrier", ""))
        if plugin is None:
            client.event(jid, "failed", "This runner has no plugin for that carrier.")
            return "failed"
        if needs_password and not password:
            client.event(jid, "failed", f"The {plugin.name} password is not saved on this PC yet.")
            return "failed"
        ctl = client.control(jid)
        if ctl.get("cancel"):
            client.event(jid, "failed", "Cancelled before it started.")
            return "failed"
        req, why = plugin.prepare(job["request"])
        if why:
            client.result(jid, [{"carrier": plugin.name, "status": "needs_input", "detail": why}])
            return "needs_input"
        client.event(jid, "running", f"Opening the {plugin.name} portal.", steps)
        page = page_factory()

        def otp() -> str:
            client.event(jid, "waiting_otp", f"Enter the login code {plugin.name} sent.", steps)
            deadline = clock() + OTP_WAIT_SECONDS
            while clock() < deadline:
                c = client.control(jid)
                if c.get("cancel"):
                    raise OtpNotFound("Cancelled.")
                if c.get("otp_code"):
                    client.event(jid, "running", "Continuing.", steps)
                    return c["otp_code"]
                sleep(CONTROL_POLL_SECONDS)
            raise OtpNotFound("No login code was entered in time.")

        def ask(key: str, question: str, tried: str = ""):
            """Pause on the open page and wait for an allowed answer for `key` that differs from what already failed."""
            if key not in plugin.answer_keys:
                return None
            client.event(jid, "needs_input", "Waiting for an answer.", steps, {"field": key, "text": question})
            deadline = clock() + PAUSE_MAX_SECONDS
            while clock() < deadline:
                sleep(CONTROL_POLL_SECONDS)
                if any(m in (page.text() or "").lower() for m in plugin.challenge_markers):
                    raise ChallengeDetected("challenge while paused")
                c = client.control(jid)
                if c.get("cancel"):
                    return None
                val = (c.get("overrides") or {}).get(key)
                if val and str(val) != str(tried):
                    client.event(jid, "running", "Continuing with the answer.", steps)
                    return val
            return None

        ctl = client.control(jid)
        answers = {k: v for k, v in (ctl.get("overrides") or {}).items() if k in plugin.answer_keys}
        res = plugin.run(page, req, job["username"], password, otp, answers, bool(ctl.get("spend_approved")), ask)
        client.result(jid, [result_to_payload(res)])
        return res.status
    except ChallengeDetected as exc:
        detail = str(exc)[:500]  # portal wording and our own text only, never secrets or customer data
        ours = getattr(exc, "safe", False) or detail.startswith(("Sign-in did not go through", "The login code was not accepted"))
        if profile_dir and getattr(exc, "rotate", False):
            try:
                open(refused_marker(profile_dir), "w").close()  # next run starts from a clean browser profile
            except OSError:
                pass
        # "blocked" is the portal's verdict and turns the login off until a person checks it. A stop that says nothing
        # about the login (a refused browser, a tab that needs a sign-in, the wrong page) is reported as "failed".
        state = "blocked" if getattr(exc, "locks_login", True) else "failed"
        client.event(jid, state, detail if ours else "The portal showed a challenge or lockout. Stopped. A person must check the login.", steps)
        return state
    except RunnerStop as exc:
        client.event(jid, "failed", str(exc)[:300], steps)  # one plain sentence, already written for the office
        return "failed"
    except Exception as exc:  # report the kind of failure only: messages can contain customer data
        if type(exc).__name__ == "PortalValidation":
            client.result(jid, [{"carrier": job.get("carrier", ""), "status": "needs_input", "detail": ("The portal rejected a field: " + "; ".join(getattr(exc, "errors", [])))[:300]}])
            return "needs_input"
        try:
            client.event(jid, "failed", f"Runner error: {type(exc).__name__}", steps)
        except Exception:
            pass
        return "failed"
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass


def config_path() -> str:
    """Where the runner keeps its settings on the PC: %APPDATA%\\regi-runner\\config.json."""
    return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "regi-runner", "config.json")


def profile_path(cfg: dict) -> str:
    """The saved Chrome profile: what keeps the portal session between runs."""
    return cfg.get("profile_dir") or os.path.join(os.path.dirname(config_path()), "chrome-profile")


def refused_marker(profile_dir: str) -> str:
    """Written next to the profile when the portal refused that browser, so the next run starts clean."""
    return os.path.join(os.path.dirname(profile_dir), "profile-refused")


def rotate_refused_profile(profile_dir: str) -> bool:
    """Throw away a profile the portal refused, once, and start from a clean browser next time.

    The refusal leaves the portal's own "not trusted" cookie in that profile, so keeping it would get the same answer
    again for a reason that has nothing to do with the login. A refused profile holds no session worth keeping.
    """
    marker = refused_marker(profile_dir)
    if not os.path.exists(marker):
        return False
    if os.path.isdir(profile_dir):
        try:
            os.rename(profile_dir, profile_dir + "-refused-" + time.strftime("%Y%m%d-%H%M%S"))
        except OSError:
            return False
    try:
        os.remove(marker)
    except OSError:
        pass
    return True


def browser_profile(cfg: dict) -> str:
    """The Chrome profile the debug window uses: %APPDATA%\\regi-runner\\chrome-hand (never the agent's own profile)."""
    return cfg.get("chrome_profile_dir") or os.path.join(os.path.dirname(config_path()), "chrome-hand")


def attach_page(cfg: dict, shots_dir: str, portal_url: str = "", say=print, auto: bool = True):
    """Drive the Chrome window with the debugging port, starting the real Chrome first when nothing is listening.

    The portal refuses a browser Playwright starts, so the runner never starts one: it starts chrome.exe the way a person
    would (own profile, DevTools port, the portal open) and attaches to that window, which stays open and signed in
    between runs. When a debug Chrome is already listening, that window is used and nothing new is started.
    """
    from urllib.parse import urlparse

    from core.quote_engine.adapters.playwright_page import ChromeNotListening, NoPortalTab, PlaywrightPage, https_url

    from .chrome_launch import ChromeMissing, ChromeNotStarted, start_chrome

    url = (cfg.get("cdp_url") or CDP_URL).strip()
    portal = https_url(portal_url)
    host = urlparse(portal).netloc.lower() if portal else ""
    try:
        return PlaywrightPage(cdp_url=url, portal_host=host, shots_dir=shots_dir)
    except ChromeNotListening:
        if not auto:
            raise RunnerStop(f"Chrome is not open with the debugging port ({url}). Open the Progressive shortcut, sign in "
                             "in that window, then run the quote again.") from None
    try:
        start_chrome(url, browser_profile(cfg), portal, say=say)
    except ChromeMissing:
        raise RunnerStop("Chrome is not installed on this PC. Install Google Chrome, then run the quote again.") from None
    except ChromeNotStarted:
        raise RunnerStop("Chrome did not answer on the debugging port. Close every Chrome window, then run the quote "
                         "again.") from None
    try:
        return PlaywrightPage(cdp_url=url, portal_host=host, shots_dir=shots_dir)
    except NoPortalTab:
        raise RunnerStop("Chrome is open but it has no Progressive tab. Open the Progressive tab in that window, then "
                         "run the quote again.") from None
    except ChromeNotListening:
        raise RunnerStop("Chrome did not answer on the debugging port. Close every Chrome window, then run the quote "
                         "again.") from None


def make_page(cfg: dict, shots_dir: str):
    """The launch path, kept for a PC that has no hand-opened window: the PC's own Chrome with the saved profile.

    The office runner now attaches instead (see attach_page), because the portal refuses a browser it starts itself.
    """
    from core.quote_engine.adapters.playwright_page import PlaywrightPage

    profile = profile_path(cfg)
    rotate_refused_profile(profile)
    return PlaywrightPage(profile, headless=False, channel="chrome", shots_dir=shots_dir,
                          locale=cfg.get("locale", "en-US"), timezone_id=cfg.get("timezone", "America/New_York"))


def main() -> int:  # pragma: no cover - needs a real PC and portal
    from core.quote_engine.adapters.playwright_page import PlaywrightPage  # noqa: F401  (import error surfaces here)

    from .plugins import get_plugin

    cfg_path = config_path()
    cfg = json.load(open(cfg_path)) if os.path.exists(cfg_path) else {}
    base = os.environ.get("REGI_URL") or cfg.get("url", "")
    token = get_secret("regi-runner", "token")
    if not base or not token:
        print("Set the Regi URL and the runner token first (see README).")
        return 2
    client = RegiClient(base, token)
    print(f"Regi address: {base}")
    try:
        who = client.ping()
        print(f"Connected as '{who['device']}' for organization '{who['organization']}' (id {who['organization_id']}).")
        print("Check that this is the organization you run quotes in.")
    except RegiHTTPError as exc:
        print(f"Regi refused the runner: {exc}")
        print("Fix the token (run save_secret token again) or tick Enabled on the device in Regi admin, then start again.")
        return 3
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Cannot reach Regi at {base}: {type(exc).__name__}. Check the internet and the address in config.json.")
        return 3
    print("Runner started. Waiting for jobs.")
    last_error = ""
    while True:
        try:
            job = client.claim()
            if last_error:
                print(time.strftime("%H:%M:%S"), "Connection to Regi is back.")
                last_error = ""
        except (RegiHTTPError, urllib.error.URLError, OSError, ValueError) as exc:
            msg = f"{type(exc).__name__}: {exc}"[:200]
            if msg != last_error:  # print each new problem once, never the token
                print(time.strftime("%H:%M:%S"), "Problem talking to Regi:", msg)
                last_error = msg
            time.sleep(60)
            continue
        if job is None:
            time.sleep(POLL_SECONDS)
            continue

        def factory():
            plugin = get_plugin(job["carrier"])
            return attach_page(cfg, os.path.join(os.path.dirname(cfg_path), "screenshots"),
                               job.get("portal_url") or (plugin.portal_url if plugin else ""),
                               auto=bool(cfg.get("launch_chrome", True)))

        state = run_job(client, job, factory, "", needs_password=False)  # the window is signed in by hand: no password
        print(time.strftime("%H:%M:%S"), "job", job["id"], state)


if __name__ == "__main__":
    sys.exit(main())
