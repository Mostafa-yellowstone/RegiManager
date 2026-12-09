"""Scout: look at the Progressive portal after sign-in and write down what is on the pages. Nothing is created.

  py -m quote_runner.scout progressive-<User ID> [--state "New York"]

One run, one sign-in, no retries. It signs in the same way the runner does (the passcode e-mailed by Progressive is typed
in this window), then looks at three places and saves, for each one, a screenshot and a .json list of the visible headings,
buttons, links, drop-down options and field labels (no field values; digit runs of 4 or more are masked):
  01  the login page          02  the page right after sign-in
  03  the new-quote page with the State chosen and the "Select Product(s)" list opened
It never clicks AUTO or "Add Products to Quote", never types customer data, never binds. It stops at once on any
challenge, lockout or unexpected problem. Files go to %APPDATA%\\regi-runner\\scout\\<date-time>\\ and stay on this PC.
"""
from __future__ import annotations

import os
import random
import sys
import time
import json


def run_scout(page, driver, folder: str, state: str, say=print, sleep=time.sleep) -> list[str]:
    """Returns the list of files written. `page` needs snapshot(tag); `driver` is the Progressive driver."""
    done: list[str] = []

    def snap(tag: str):
        path = page.snapshot(tag)
        done.append(path)
        say(f"  saved {os.path.basename(path)}")

    def pause():
        sleep(random.uniform(2, 4))

    say("Looking at the login page.")
    snap("01-login-page")
    say("Signing in.")
    driver.login(lambda: input("Type the passcode from the Progressive e-mail, then press Enter: ").strip())
    pause()
    say("Signed in. Looking at the page after sign-in.")
    snap("02-after-login")
    driver._guard()
    say(f"Choosing the state ({state}) on the new-quote page. Nothing is created.")
    page.select("State", state)
    pause()
    driver._guard()
    page.click("Select Product(s)")
    pause()
    snap("03-new-quote-products-open")
    say("Done. Nothing was created. Stopping here.")
    return done


def main(argv: list[str]) -> int:  # pragma: no cover - needs a real PC and portal
    from core.quote_engine.adapters.progressive_driver import PortalBlocked, ProgressiveBrowserDriver
    from core.quote_engine.adapters.progressive_wiring import LOGIN_URL

    from .regi_runner import get_secret, make_page

    args = [a for a in argv if not a.startswith("--")]
    state = "New York"
    if "--state" in argv:
        state = argv[argv.index("--state") + 1]
        args = [a for a in args if a != state]
    if not args or not args[0].startswith("progressive-"):
        print('Usage: py -m quote_runner.scout progressive-<User ID> [--state "New York"]')
        return 2
    user, password = args[0][len("progressive-"):], get_secret("regi-runner", args[0])
    if not password:
        print(f"The password {args[0]} is not saved on this PC. Run: py -m quote_runner.save_secret {args[0]}")
        return 2
    base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "regi-runner")
    folder = os.path.join(base, "scout", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(folder, exist_ok=True)
    print(f"Files will be saved in: {folder}")
    cfg_path = os.path.join(base, "config.json")
    cfg = json.load(open(cfg_path)) if os.path.exists(cfg_path) else {}
    page = make_page(cfg, folder)  # same browser and same saved profile as the runner, so a sign-in here counts there
    try:
        page.goto(LOGIN_URL)
        run_scout(page, ProgressiveBrowserDriver(page, user, password), folder, state)
        return 0
    except PortalBlocked as exc:
        print("STOPPED:", str(exc)[:500])
    except Exception as exc:
        print(f"STOPPED: {type(exc).__name__}: {str(exc)[:500]}")  # element and page names only, no customer data is typed in scout
    finally:
        page.close()
        print(f"Send me the files in: {folder}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
