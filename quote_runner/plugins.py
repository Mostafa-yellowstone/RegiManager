"""Carrier plugins for the runner. One module per carrier behind this interface; the job's `carrier` picks the plugin.

Generic rules live in regi_runner.run_job and apply to every plugin: one job at a time, stop on challenge, report only
exception types, close the browser, never retry. A plugin only knows how to drive its own portal.

To add a carrier:
  1. Write quote_runner/plugin_<carrier>.py with a `PLUGIN = CarrierPlugin(...)`.
  2. Add it to `_load()` below.
  3. Register the carrier on the Regi side (core/quote_engine/carriers.py) and, if the portal needs it, stricter limits in
     core/quote_engine/pacing.py CARRIER_LIMITS.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable


class ChallengeDetected(Exception):
    """The portal showed a captcha, verification, lockout or refused the browser. Generic handling stops the run and reports 'blocked'.

    `safe` says the text is our own wording (a page title, a screenshot file name), so the office can be shown it as it is
    instead of a generic line.
    """

    def __init__(self, message: str = "", safe: bool = False, rotate: bool = False, locks_login: bool = True):
        super().__init__(message)
        self.safe = safe
        self.rotate = rotate
        # False when nothing about the login was learned (a refused browser, a tab that needs a sign-in, the wrong
        # page): the login is not turned off for those.
        self.locks_login = locks_login


class NeedsInput(Exception):
    """The portal asked something we have no answer for. `question` is shown to the agent."""

    def __init__(self, question: str, field: str = ""):
        super().__init__(question)
        self.question, self.field = question, field


@dataclass
class CarrierPlugin:
    key: str
    name: str
    portal_url: str
    # prepare(request) -> (request_for_driver, missing_reason | None): conversion and stop-and-ask checks before any browser opens.
    prepare: Callable[[dict], tuple[dict, str | None]]
    # run(page, request, username, password, otp, answers, spend_approved, ask) -> QuoteResult. ask(key, question, tried) pauses on the open page for an allowed answer (None on timeout). Must raise ChallengeDetected on challenges.
    run: Callable[..., object]
    answer_keys: tuple[str, ...] = ()  # which per-run overrides this carrier may use
    # Text that shows the portal tab is past the sign-in form. Used to prefer the tab a person signed in on over a
    # stale portal tab left open in the same window.
    signed_in_markers: tuple[str, ...] = ()
    challenge_markers: tuple[str, ...] = field(default_factory=tuple)
    # Pacing is enforced by Regi (pacing.CARRIER_LIMITS); the runner only reads it to log.


_PLUGINS: dict[str, CarrierPlugin] = {}


def register(p: CarrierPlugin) -> CarrierPlugin:
    _PLUGINS[p.key] = p
    return p


def _load() -> None:
    from . import plugin_progressive  # noqa: F401  (registers itself)


_loaded = False
_load_lock = threading.Lock()


def get_plugin(key: str) -> CarrierPlugin | None:
    global _loaded
    if not _loaded:
        with _load_lock:
            if not _loaded:
                _load()
                _loaded = True
    return _PLUGINS.get(key)
