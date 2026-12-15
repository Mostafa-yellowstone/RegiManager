"""Office runner for Regi quote runs. The Windows PC attaches to a browser a person opened. The Linux quote
server (REGI_RUNNER_MODE=linux) launches its own Chromium, one job at a time, and reads the Progressive login
from $CREDENTIALS_DIRECTORY. Calls out to Regi over HTTPS; nothing connects in.

Rules (owner's: no trouble with the carrier portals):
- One plugin per carrier (quote_runner/plugins.py). Generic rules below apply to every carrier.
- One job at a time. Idle between jobs. Each step is tried once, no retry loops.
- Any challenge, captcha or lockout: stop at once and report "blocked". Nothing is done to get past it.
- On Windows the Progressive password is read from Credential Manager. On Linux it is read from the credential
  files and never sent to Regi, never logged, and never put in a screenshot.
- Screenshots stay on the office PC. The Linux server does not write them.
- Never creates a test quote on its own: it only runs jobs that Regi hands it.

Run:  python -m quote_runner.regi_runner         (config in %APPDATA%\\regi-runner\\config.json or env REGI_URL / REGI_TOKEN)

config.json keys: url (required), profile_dir, locale (default en-US), timezone (default America/New_York).
Linux also uses progressive_profile_dir (or PROGRESSIVE_PROFILE_DIR) and REGI_RUNNER_MODE=linux.
"""
from __future__ import annotations

import inspect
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
    status = "needs_approval" if indicative else res.status
    return {"carrier": res.carrier, "status": status, "premium_monthly": res.premium_monthly,
            "premium_term": res.premium_term, "term_months": res.term_months, "quote_ref": res.quote_ref,
            "detail": res.detail[:300], "indicative": indicative}


def public_detail(text: str, secret: str = "") -> str:
    """A sentence safe to store on the job. Drops the password if a portal line echoed it."""
    text = (text or "").replace("\x00", "")
    if secret and len(secret) >= 4 and secret in text:
        text = text.replace(secret, "")
    return text[:300]


def run_job(client: RegiClient, job: dict, page_factory, password: str, sleep=time.sleep, clock=time.monotonic,
            profile_dir: str = "", needs_password: bool = True, server: bool = False) -> str:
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
            tried_mailbox = False
            while clock() < deadline:
                c = client.control(jid)
                if c.get("cancel"):
                    raise OtpNotFound("Cancelled.")
                if c.get("otp_code"):
                    client.event(jid, "running", "Continuing.", steps)
                    return c["otp_code"]
                if c.get("verification_authorized") and not tried_mailbox:
                    tried_mailbox = True
                    from quote_runner.gmail_otp import read_authorized_code
                    found = read_authorized_code()
                    if found:
                        client.event(jid, "running", "Continuing.", steps)
                        return found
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

        def await_spend() -> bool:
            """Hold the signed-in quote until a person approves the paid reports. This does not approve them."""
            client.event(jid, "needs_approval", "Approve the MVR and CLUE charge to continue. The quote stays open.", steps)
            deadline = clock() + PAUSE_MAX_SECONDS
            while clock() < deadline:
                c = client.control(jid)
                if c.get("cancel"):
                    return False
                if c.get("spend_approved"):
                    client.event(jid, "running", "Continuing to the paid reports.", steps)
                    return True
                sleep(CONTROL_POLL_SECONDS)
            return False

        ctl = client.control(jid)
        answers = {k: v for k, v in (ctl.get("overrides") or {}).items() if k in plugin.answer_keys}
        run_args = (page, req, job["username"], password, otp, answers, bool(ctl.get("spend_approved")), ask)
        if "await_spend" in inspect.signature(plugin.run).parameters:
            res = plugin.run(*run_args, await_spend=await_spend)
        else:
            res = plugin.run(*run_args)
        payload = result_to_payload(res)
        payload["detail"] = public_detail(payload.get("detail") or "", password)
        client.result(jid, [payload])
        return res.status
    except ChallengeDetected as exc:
        detail = public_detail(str(exc), password)  # portal wording and our own text only, never secrets or customer data
        ours = getattr(exc, "safe", False) or detail.startswith(("Sign-in did not go through", "The login code was not accepted"))
        # A portal refusal is "blocked": the login stays off and the browser profile is left in place.
        # A stop that is not a portal refusal (Chrome not open, the wrong page) is "failed" and does not lock the login.
        state = "blocked" if getattr(exc, "locks_login", True) else "failed"
        said = detail if ours else "The portal showed a challenge or lockout. Stopped. A person must check the login."
        client.event(jid, state, public_detail(said, password), steps)
        return state
    except RunnerStop as exc:
        client.event(jid, "failed", public_detail(str(exc), password), steps)  # one plain sentence, already written for the office
        return "failed"
    except Exception as exc:  # report the kind of failure only: messages can contain customer data
        if type(exc).__name__ == "PortalValidation":
            detail = public_detail("The portal rejected a field: " + "; ".join(getattr(exc, "errors", [])), password)
            client.result(jid, [{"carrier": job.get("carrier", ""), "status": "needs_input", "detail": detail}])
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
    """Old marker path. A refusal no longer writes this file or replaces the profile."""
    return os.path.join(os.path.dirname(profile_dir), "profile-refused")


def rotate_refused_profile(profile_dir: str) -> bool:
    """A portal refusal is not cleared by replacing the profile. Always leaves the directory where it is."""
    return False


def runner_mode() -> str:
    """windows unless REGI_RUNNER_MODE=linux. A Linux box does not switch by itself."""
    raw = os.environ.get("REGI_RUNNER_MODE", "").strip().lower()
    return raw if raw in ("linux", "windows") else "windows"


def load_progressive_credentials(directory: str | None = None) -> dict:
    """username and password from systemd LoadCredential. The same sentence on every failure, with no secret in it."""
    directory = directory if directory is not None else os.environ.get("CREDENTIALS_DIRECTORY", "")
    if not directory:
        raise RunnerStop("The server login is not available.")
    try:
        from cryptography.fernet import Fernet
        with open(os.path.join(directory, "progressive_key"), "rb") as fh:
            key = fh.read().strip()
        with open(os.path.join(directory, "progressive_data"), "rb") as fh:
            token = fh.read().strip()
        parsed = json.loads(Fernet(key).decrypt(token).decode("utf-8"))
        username = str(parsed.get("username") or "").strip()
        password = str(parsed.get("password") or "")
        if not username or not password:
            raise ValueError("incomplete")
    except RunnerStop:
        raise
    except Exception:
        raise RunnerStop("The saved login could not be read.") from None
    return {"username": username, "password": password}


def usernames_match(stored: str, claimed: str) -> bool:
    return (stored or "").strip().casefold() == (claimed or "").strip().casefold()


def linux_profile_dir(cfg: dict) -> str:
    return cfg.get("progressive_profile_dir") or os.environ.get("PROGRESSIVE_PROFILE_DIR", "/var/lib/regi/progressive-profile")


def linux_headless(cfg: dict) -> bool:
    raw = os.environ.get("REGI_RUNNER_HEADLESS", "").strip().lower()
    if raw in ("0", "false", "no"):
        return False
    if raw in ("1", "true", "yes"):
        return True
    return bool(cfg.get("headless", True))


def open_linux_browser(cfg: dict, portal_url: str = ""):
    """Launch Chromium for this job only. Never attaches to the Gmail session and never rotates a refused profile."""
    from core.quote_engine.adapters.playwright_page import PlaywrightPage
    from core.quote_engine.adapters.progressive_wiring import LOGIN_URL

    profile = linux_profile_dir(cfg)
    gmail = os.environ.get("GMAIL_PROFILE_DIR", "")
    if gmail and os.path.normcase(os.path.abspath(profile)) == os.path.normcase(os.path.abspath(gmail)):
        raise RunnerStop("The Progressive browser profile must stay separate from the Gmail session.")
    page = PlaywrightPage(profile, headless=linux_headless(cfg), channel=None, shots_dir=None, server_mode=True,
                          locale=cfg.get("locale", "en-US"), timezone_id=cfg.get("timezone", "America/New_York"))
    try:
        page.goto((portal_url or "").strip() or LOGIN_URL)
    except Exception:
        try:
            page.close()
        except Exception:
            pass
        raise
    return page


def run_linux_job(client, job: dict, cfg: dict | None = None, organization_id=None, page_factory=None, creds=None,
                  sleep=time.sleep, clock=time.monotonic) -> str:
    """Check the saved login against the job, then run one Progressive quote. The portal stays closed when they differ."""
    cfg = cfg or {}
    jid = job["id"]
    try:
        saved = creds if creds is not None else load_progressive_credentials()
    except RunnerStop as exc:
        client.event(jid, "failed", public_detail(str(exc)))
        return "failed"
    if (job.get("carrier") or "") != "progressive":
        client.event(jid, "failed", "This server runner only opens Progressive. The portal was not opened.")
        return "failed"
    if not usernames_match(saved.get("username", ""), job.get("username") or ""):
        client.event(jid, "failed", "The saved login does not match the carrier login on this job. The portal was not opened.")
        return "failed"
    job_org = job.get("organization_id")
    if organization_id is not None and job_org is not None and int(job_org) != int(organization_id):
        client.event(jid, "failed", "This job is for a different organization. The portal was not opened.")
        return "failed"
    portal = (job.get("portal_url") or "").strip()

    def factory():
        if page_factory is not None:
            return page_factory()
        return open_linux_browser(cfg, portal)

    return run_job(client, job, factory, saved.get("password") or "", sleep=sleep, clock=clock,
                   profile_dir=linux_profile_dir(cfg), server=True)


def attach_page(cfg: dict, shots_dir: str, portal_url: str = "", ready_markers: tuple[str, ...] = ()):
    """Drive the Chrome window the agent opens by hand from the Progressive shortcut (debugging port open).

    That window is a browser a person started and signed in to, so the portal does not see an automated one, and the
    session is his own. Nothing is launched and no password is ever typed by the runner.
    """
    from urllib.parse import urlparse

    from core.quote_engine.adapters.playwright_page import ChromeNotListening, NoPortalTab, PlaywrightPage

    url = (cfg.get("cdp_url") or CDP_URL).strip()
    host = urlparse(portal_url).netloc.lower() if portal_url else ""
    try:
        return PlaywrightPage(cdp_url=url, portal_host=host, shots_dir=shots_dir, ready_markers=ready_markers)
    except ChromeNotListening:
        raise RunnerStop(f"Chrome is not open with the debugging port ({url}). Open the Progressive shortcut, sign in "
                         "in that window, then run the quote again.") from None
    except NoPortalTab:
        raise RunnerStop("Chrome is open but it has no Progressive tab. Open the Progressive tab in that window, then "
                         "run the quote again.") from None


def make_page(cfg: dict, shots_dir: str):
    """The launch path, kept for a PC that has no hand-opened window: the PC's own Chrome with the saved profile.

    The office runner now attaches instead (see attach_page), because the portal refuses a browser it starts itself.
    """
    from core.quote_engine.adapters.playwright_page import PlaywrightPage

    profile = profile_path(cfg)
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
    mode = runner_mode()
    if mode == "linux":
        print("Linux server mode. One Chromium per job. Refused profiles are left as they are.")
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

        if mode == "linux":
            state = run_linux_job(client, job, cfg, who.get("organization_id"))
        else:
            def factory():
                plugin = get_plugin(job["carrier"])
                return attach_page(cfg, os.path.join(os.path.dirname(cfg_path), "screenshots"),
                                   job.get("portal_url") or (plugin.portal_url if plugin else ""),
                                   ready_markers=getattr(plugin, "signed_in_markers", ()))

            state = run_job(client, job, factory, "", needs_password=False)  # the window is signed in by hand: no password
        print(time.strftime("%H:%M:%S"), "job", job["id"], state)


if __name__ == "__main__":
    sys.exit(main())
