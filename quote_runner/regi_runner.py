"""Office runner for Regi quote runs. Runs on the Windows PC. Calls out to Regi over HTTPS; nothing connects in.

Rules (owner's: no trouble with the carrier portals):
- One job at a time. Idle between jobs. Each step is tried once, no retry loops.
- Any challenge, captcha or lockout: stop at once and report "blocked". Nothing is done to get past it.
- The Progressive password is read from Windows Credential Manager on this PC. It is never sent to Regi.
- Screenshots stay on this PC (folder shots/, deleted after 7 days). Nothing with customer data is uploaded.
- Never creates a test quote on its own: it only runs jobs that Regi hands it.

Run:  python -m quote_runner.regi_runner         (config in %APPDATA%\\regi-runner\\config.json or env REGI_URL / REGI_TOKEN)
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

POLL_SECONDS = 15
OTP_WAIT_SECONDS = 240
CONTROL_POLL_SECONDS = 3


class RegiClient:
    def __init__(self, base_url: str, token: str, timeout: float = 30):
        self.base, self.token, self.timeout = base_url.rstrip("/"), token, timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read() or b"{}")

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
    return keyring.get_password(service, name) or ""


def result_to_payload(res) -> dict:
    indicative = bool(res.extra.get("indicative")) if getattr(res, "extra", None) else False
    return {"carrier": res.carrier, "status": "quoted" if indicative else res.status, "premium_monthly": res.premium_monthly,
            "premium_term": res.premium_term, "term_months": res.term_months, "quote_ref": res.quote_ref,
            "detail": res.detail[:300], "indicative": indicative}


def run_job(client: RegiClient, job: dict, page_factory, password: str, sleep=time.sleep, clock=time.monotonic) -> str:
    """Run one job. Returns the final state label. Never raises to the caller: a failure is reported to Regi."""
    from core.quote_engine.adapters.progressive import run_progressive
    from core.quote_engine.adapters.progressive_driver import PortalBlocked, PortalValidation, ProgressiveBrowserDriver
    from core.quote_engine.adapters.progressive_wiring import to_driver_input
    from core.quote_engine.otp import OtpNotFound

    jid = job["id"]
    steps: list[str] = []
    page = None
    try:
        if job.get("carrier") != "progressive":
            client.event(jid, "failed", "This runner only knows Progressive.")
            return "failed"
        if not password:
            client.event(jid, "failed", "The Progressive password is not saved on this PC yet.")
            return "failed"
        ctl = client.control(jid)
        if ctl.get("cancel"):
            client.event(jid, "failed", "Cancelled before it started.")
            return "failed"
        drivers, vehicles, why = to_driver_input(job["request"])
        if why:
            client.result(jid, [{"carrier": "Progressive", "status": "needs_input", "detail": why}])
            return "needs_input"
        req = {**job["request"], "drivers": drivers, "vehicles": vehicles}
        client.event(jid, "running", "Opening the Progressive portal.", steps)
        page = page_factory()
        driver = ProgressiveBrowserDriver(page, job["username"], password)

        def otp() -> str:
            client.event(jid, "waiting_otp", "Enter the login code Progressive sent.", steps)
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

        ctl = client.control(jid)
        answers = {k: v for k, v in (ctl.get("overrides") or {}).items() if k in ("marital_status", "vehicle_use", "residence", "annual_miles")}
        res = run_progressive(req, driver, otp, bool(ctl.get("spend_approved")), answers=answers)
        client.result(jid, [result_to_payload(res)])
        return res.status
    except PortalBlocked:
        client.event(jid, "blocked", "The portal showed a challenge or lockout. Stopped. A person must check the login.", steps)
        return "blocked"
    except PortalValidation as exc:
        client.result(jid, [{"carrier": "Progressive", "status": "needs_input", "detail": ("The portal rejected a field: " + "; ".join(exc.errors))[:300]}])
        return "needs_input"
    except Exception as exc:  # report the kind of failure only: messages can contain customer data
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


def main() -> int:  # pragma: no cover - needs a real PC and portal
    from core.quote_engine.adapters.playwright_page import PlaywrightPage

    cfg_path = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "regi-runner", "config.json")
    cfg = json.load(open(cfg_path)) if os.path.exists(cfg_path) else {}
    base = os.environ.get("REGI_URL") or cfg.get("url", "")
    token = get_secret("regi-runner", "token")
    if not base or not token:
        print("Set the Regi URL and the runner token first (see README).")
        return 2
    client = RegiClient(base, token)
    profile = cfg.get("profile_dir") or os.path.join(os.path.dirname(cfg_path), "chrome-profile")
    print("Runner started. Waiting for jobs.")
    while True:
        try:
            job = client.claim()
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(60)
            continue
        if job is None:
            time.sleep(POLL_SECONDS)
            continue

        def factory():
            page = PlaywrightPage(profile, headless=False)
            page.goto(job.get("portal_url") or "https://www.foragentsonly.com")
            return page

        state = run_job(client, job, factory, get_secret("regi-runner", "progressive-" + job["username"]))
        print(time.strftime("%H:%M:%S"), "job", job["id"], state)


if __name__ == "__main__":
    sys.exit(main())
