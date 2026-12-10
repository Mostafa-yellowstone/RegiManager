"""Progressive agent portal plugin. Wraps the recorded driver in core/quote_engine/adapters (shared with the Regi server tests)."""
from __future__ import annotations

from core.quote_engine.adapters import progressive_portal_spec as spec
from core.quote_engine.adapters.progressive import run_progressive
from core.quote_engine.adapters.progressive_driver import PortalBlocked, ProgressiveBrowserDriver
from core.quote_engine.adapters.progressive_wiring import LOGIN_URL, to_driver_input

from .plugins import CarrierPlugin, ChallengeDetected, register


def prepare(req: dict):
    drivers, vehicles, why = to_driver_input(req)
    return {**req, "drivers": drivers, "vehicles": vehicles}, why


def run(page, req, username, password, otp, answers, spend_approved, ask=None):
    # A page attached to the window the agent opened by hand is signed in by that person, so the driver never types.
    driver = ProgressiveBrowserDriver(page, username, password, ask=ask,
                                      attended=bool(getattr(page, "attached", False)))
    try:
        return run_progressive(req, driver, otp, spend_approved, answers=answers)
    except PortalBlocked as exc:
        raise ChallengeDetected(str(exc), safe=getattr(exc, "safe", True), rotate=getattr(exc, "rotate", False),
                                locks_login=getattr(exc, "locks_login", True)) from exc


PLUGIN = register(CarrierPlugin(
    key="progressive", name="Progressive", portal_url=LOGIN_URL, prepare=prepare, run=run,
    answer_keys=("marital_status", "vehicle_use", "residence", "annual_miles", "gender"),
    signed_in_markers=spec.SIGNED_IN_MARKERS,
    challenge_markers=spec.CHALLENGE_MARKERS,
))
