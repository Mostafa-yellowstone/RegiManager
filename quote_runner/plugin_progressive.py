"""Progressive agent portal plugin. Wraps the recorded driver in core/quote_engine/adapters (shared with the Regi server tests)."""
from __future__ import annotations

from core.quote_engine.adapters import progressive_portal_spec as spec
from core.quote_engine.adapters.progressive import run_progressive
from core.quote_engine.adapters.progressive_driver import PortalBlocked, ProgressiveBrowserDriver
from core.quote_engine.adapters.progressive_wiring import LOGIN_URL, to_driver_input

from .plugins import CarrierPlugin, ChallengeDetected, register


def prepare(req: dict):
    from core.quote_engine.adapters.progressive import COVERAGE_MISSING, coverage_from_request

    drivers, vehicles, why = to_driver_input(req)
    if why:
        return {**req, "drivers": drivers, "vehicles": vehicles}, why
    if coverage_from_request(req) is None:
        return {**req, "drivers": drivers, "vehicles": vehicles}, COVERAGE_MISSING
    source = req.get("vehicles") or []
    if len(source) == 1:
        named = str(source[0].get("coverage") or "").strip().lower()
        if named not in ("liability", "full"):
            return {**req, "drivers": drivers, "vehicles": vehicles}, (
                "Vehicle 1 does not say liability or full coverage. "
                "Put it on the quote or approve it on the organization coverage template."
            )
        if named == "full" and (source[0].get("deductible_comp") in (None, "") or source[0].get("deductible_collision") in (None, "")):
            return {**req, "drivers": drivers, "vehicles": vehicles}, "Vehicle 1 is full coverage and the deductibles are missing."
    return {**req, "drivers": drivers, "vehicles": vehicles}, None


def run(page, req, username, password, otp, answers, spend_approved, ask=None, await_spend=None):
    # A page attached to the window the agent opened by hand is signed in by that person, so the driver never types.
    # server_mode is the Linux quote server: no invented customer facts, and login uses the visible boxes.
    server = bool(getattr(page, "server_mode", False))
    driver = ProgressiveBrowserDriver(page, username, password, ask=ask,
                                      attended=bool(getattr(page, "attached", False)), server_mode=server)
    try:
        return run_progressive(req, driver, otp, spend_approved, answers=answers, strict_facts=server, await_spend=await_spend)
    except PortalBlocked as exc:
        raise ChallengeDetected(str(exc), safe=getattr(exc, "safe", True), rotate=getattr(exc, "rotate", False),
                                locks_login=getattr(exc, "locks_login", True)) from exc


PLUGIN = register(CarrierPlugin(
    key="progressive", name="Progressive", portal_url=LOGIN_URL, prepare=prepare, run=run,
    answer_keys=("marital_status", "vehicle_use", "residence", "annual_miles"),
    signed_in_markers=spec.SIGNED_IN_MARKERS,
    challenge_markers=spec.CHALLENGE_MARKERS,
))
