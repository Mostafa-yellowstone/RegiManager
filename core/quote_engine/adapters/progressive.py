"""Progressive agent portal flow (personal auto), as done by hand on Nov 24 2026.

This module is the ORCHESTRATION only: the order of steps, the defaults, the safety stops. Talking to
the real site is a `ProgressiveDriver` (browser) that must be written and verified against the live
portal; none exists yet, so nothing here has touched Progressive. Tested with a fake driver.

Safety rules baked in:
- A person types the login code. The runner waits on the open session and continues when that code is saved on the job.
- Point of Sale orders CLUE/MVR and can cost money. Without `spend_approved` the run reads the indicative premium, and if a waiter is supplied it holds the same session until a person approves. It never approves the charge itself.
- The driver interface has no bind/pay method. The flow ends at Point of Sale (rate visible).
- Any unknown question the portal asks that has no default stops the run with needs_input.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

from ..carriers import QuoteResult
from ..otp import OtpNotFound

# Customer facts the office PC may still fill. Coverage amounts are not in this list.
DEFAULT_ANSWERS = {
    "vehicle_use": "personal",
    "annual_miles": 10000,
    "marital_status": "single",
    "residence": "other",
    "known_accidents": "no",
}


COVERAGE_FIELDS = ("bi_pd", "med_pay", "obel", "snapshot")
COVERAGE_MISSING = ("Coverage selections are missing. Put them on the quote or approve an organization coverage template.")


def coverage_from_request(req: dict | None, coverage: dict | None = None) -> dict | None:
    """Limits from the quote, then from an approved organization template. Never from a hardcoded default."""
    supplied: dict = {}
    if isinstance(coverage, dict):
        supplied.update({k: v for k, v in coverage.items() if k != "vehicles"})
    req = req or {}
    req_cov = req.get("coverage") if isinstance(req.get("coverage"), dict) else {}
    for key in COVERAGE_FIELDS:
        if supplied.get(key) in (None, ""):
            if req_cov.get(key) not in (None, ""):
                supplied[key] = req_cov[key]
    if any(supplied.get(key) in (None, "") for key in COVERAGE_FIELDS):
        approved = req.get("approved_coverage")
        if isinstance(approved, dict) and approved.get("approved") is True:
            for key in COVERAGE_FIELDS:
                if supplied.get(key) in (None, "") and approved.get(key) not in (None, ""):
                    supplied[key] = approved[key]
    if any(supplied.get(key) in (None, "") for key in COVERAGE_FIELDS):
        return None
    return supplied


class PortalQuestion(Exception):
    """The portal asked something we have no default for."""

    def __init__(self, question: str):
        super().__init__(question)
        self.question = question


class ProgressiveDriver(Protocol):
    def login(self, otp: Callable[[], str]) -> None: ...
    def new_auto_quote(self, state: str) -> None: ...
    def enter_drivers(self, drivers: list[dict], answers: dict) -> None: ...
    def enter_vehicles(self, vehicles: list[dict], answers: dict) -> None: ...
    def set_coverage(self, coverage: dict) -> None: ...
    def go_to_point_of_sale(self) -> None: ...  # orders CLUE/MVR
    def read_rate(self) -> dict: ...  # {"premium_term":..,"premium_monthly":..,"term_months":..,"ref":..,"alerts":[..]}
    def screenshot(self) -> str: ...
    def close(self) -> None: ...


@dataclass
class ProgressiveRun:
    steps_done: list[str] = field(default_factory=list)


def _close(driver: ProgressiveDriver) -> None:
    try:
        driver.close()
    except Exception:
        pass


def run_progressive(req: dict, driver: ProgressiveDriver, otp: Callable[[], str], spend_approved: bool,
                    answers: dict | None = None, coverage: dict | None = None, name: str = "Progressive",
                    strict_facts: bool = False, await_spend: Callable[[], bool] | None = None) -> QuoteResult:
    if req.get("line_of_business") != "auto":
        _close(driver)
        return QuoteResult(name, "skipped", detail="Automation covers personal auto only for now.")
    nd, nv = len(req.get("drivers") or []), len(req.get("vehicles") or [])
    if nd > 1 or nv > 1:
        _close(driver)
        return QuoteResult(name, "needs_input", detail=f"This lead has {nd} driver(s) and {nv} vehicle(s). The automation enters only one driver and one vehicle, "
                           "so it will not quote part of the household. Quote this one by hand.")
    # The office PC still fills the recorded customer-fact defaults. Coverage amounts are never invented.
    ans = dict(answers or {}) if strict_facts else {**DEFAULT_ANSWERS, **(answers or {})}
    picked = coverage_from_request(req, coverage)
    if picked is None:
        _close(driver)
        return QuoteResult(name, "needs_input", detail=COVERAGE_MISSING)
    cov = dict(picked)
    # Liability only vs full coverage, owned vs financed. The vehicle record says which.
    veh_cov = []
    for i, v in enumerate(req.get("vehicles") or []):
        named = str(v.get("coverage") or "").strip().lower()
        if named not in ("liability", "full"):
            _close(driver)
            return QuoteResult(name, "needs_input", detail=f"Vehicle {i + 1} does not say liability or full coverage. "
                               "Put it on the quote or approve it on the organization coverage template.")
        full = named == "full"
        if full and (v.get("deductible_comp") in (None, "") or v.get("deductible_collision") in (None, "")):
            _close(driver)
            return QuoteResult(name, "needs_input", detail=f"Vehicle {i + 1} is full coverage and the deductibles are missing.")
        fin = (v.get("ownership") or "owned") in ("financed", "leased")
        if fin and not full:
            _close(driver)
            return QuoteResult(name, "needs_input", detail=f"Vehicle {i + 1} is financed/leased but set to liability only. The lender requires full coverage: confirm.")
        if fin and not (v.get("lienholder") or "").strip():
            _close(driver)
            return QuoteResult(name, "needs_input", detail=f"Vehicle {i + 1} is financed/leased: lienholder name is needed.")
        if fin:
            # The portal's Add / Delete Lienholder window has never been recorded, so the engine cannot put the
            # lender on the policy. Stopping beats quoting the vehicle as if nobody holds a lien on it.
            _close(driver)
            return QuoteResult(name, "needs_input", detail=f"Vehicle {i + 1} is financed/leased with a lienholder. The portal's "
                               "lienholder window has not been recorded yet, so the engine will not quote this one without it. "
                               "Quote it by hand.")
        veh_cov.append({"index": i, "comp_collision": full, "lienholder": (v.get("lienholder") or "").strip() if fin else "",
                        "deductible_comp": v.get("deductible_comp"), "deductible_collision": v.get("deductible_collision")})
    cov["vehicles"] = veh_cov
    run = ProgressiveRun()
    try:
        driver.login(otp)
        run.steps_done.append("login")
        driver.new_auto_quote((req.get("garaging_address") or {}).get("state", ""))
        run.steps_done.append("new_quote")
        driver.enter_drivers(req["drivers"], ans)
        run.steps_done.append("drivers")
        driver.enter_vehicles(req["vehicles"], ans)
        run.steps_done.append("vehicles")
        driver.set_coverage(cov)
        run.steps_done.append("coverage")
        if not spend_approved:
            # The Coverages page already shows a premium. Return it as indicative (before MVR/CLUE), never as final.
            indicative = None
            reader = getattr(driver, "read_indicative", None)
            if reader:
                try:
                    indicative = reader()
                except Exception:
                    indicative = None
            # A waiter holds this same signed-in session. Approval continues to Point of Sale. A decline does not.
            if await_spend is not None and await_spend():
                spend_approved = True
            else:
                detail = ("Indicative rate before MVR/CLUE. The paid-report charge was not approved, so this was not saved as a final quote."
                          if await_spend is not None else
                          "Indicative rate before MVR/CLUE. Approve the MVR/Point of Sale charge and run again for the final rate.")
                return QuoteResult(name, "needs_approval", premium_term=indicative, detail=detail,
                                   extra={"steps_done": run.steps_done, "indicative": indicative is not None})
        driver.go_to_point_of_sale()
        run.steps_done.append("point_of_sale")
        rate = driver.read_rate()
        run.steps_done.append("rate")
    except OtpNotFound:
        return QuoteResult(name, "needs_input", detail="The login code was not entered. Type the code from the Progressive email, or run again.",
                           extra={"steps_done": run.steps_done})
    except PortalQuestion as q:
        return QuoteResult(name, "needs_input", detail=f"Portal asked: {q.question}", extra={"steps_done": run.steps_done})
    except Exception as exc:
        if type(exc).__name__ in ("PortalBlocked", "PortalValidation"):
            raise
        order = ["login", "new_quote", "drivers", "vehicles"]
        failing = order[len(run.steps_done)] if len(run.steps_done) < len(order) else "coverage"
        more = f": {str(exc)[:300]}" if isinstance(exc, LookupError) else ""  # a LookupError names only a portal label, never customer data
        return QuoteResult(name, "error", detail=f"{type(exc).__name__} in step '{failing}' (after {run.steps_done[-1] if run.steps_done else 'start'}){more}", extra={"steps_done": run.steps_done})
    finally:
        try:
            driver.close()
        except Exception:
            pass
    if not rate or not rate.get("premium_term"):
        return QuoteResult(name, "declined", detail="; ".join(rate.get("alerts", [])) if rate else "No rate returned.",
                           extra={"steps_done": run.steps_done})
    return QuoteResult(name, "quoted", premium_monthly=rate.get("premium_monthly"), premium_term=rate["premium_term"],
                       term_months=rate.get("term_months") or 6, quote_ref=str(rate.get("ref") or ""),
                       detail="; ".join(rate.get("alerts", [])), extra={"steps_done": run.steps_done})
