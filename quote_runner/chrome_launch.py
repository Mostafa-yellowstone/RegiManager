"""Start the real Chrome with the debugging port, so the runner can attach to it.

The portal refuses a browser Playwright starts (its edge answers "Access Denied" before any page script runs). A Chrome
that a person starts is accepted, and so is one started here the same way a person starts it: chrome.exe with its own
profile and the DevTools port, opening the portal. Nothing about the browser is patched or disguised, and nothing here
tries to pass a challenge.

Rules:
- If something already answers on the port, use that window. Never a second Chrome, and never a second profile lock.
- Otherwise start chrome.exe detached, so the window outlives the run and stays signed in for the next one.
- Wait for the port to answer, then let the runner attach. A window that is not signed in stops the run with one
  sentence telling the person to sign in there; no password is ever typed by the program.
"""
from __future__ import annotations

import os
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


class ChromeMissing(Exception):
    """chrome.exe was not found on this PC."""


class ChromeNotStarted(Exception):
    """chrome.exe was started, but the debugging port never answered."""


def chrome_paths() -> list[str]:
    """Where Chrome usually is on Windows, plus a path the office can set itself."""
    out = []
    env = os.environ.get("REGI_CHROME")
    if env:
        out.append(env)
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
        out.append(p)
    if local:
        out.append(os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"))
    return out


def chrome_exe() -> str:
    for path in chrome_paths():
        if path and os.path.exists(path):
            return path
    raise ChromeMissing("Chrome is not installed on this PC.")


def port_of(cdp_url: str) -> str:
    return str(urlparse(cdp_url).port or 9222)


def port_answers(cdp_url: str, timeout: float = 1.5) -> bool:
    """True when a Chrome is listening on the debugging port (its own version endpoint answers)."""
    try:
        with urllib.request.urlopen(cdp_url.rstrip("/") + "/json/version", timeout=timeout) as r:
            return int(getattr(r, "status", 200)) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def start_chrome(cdp_url: str, profile_dir: str, url: str, say=print, wait_seconds: int = 25,
                 sleep=time.sleep, launch=None, answers=None) -> bool:
    """Make sure a Chrome with the debugging port is running. True when this call started it.

    Nothing is started when the port already answers: that window (his, or one an earlier run opened) is the one used.
    """
    answers = answers or port_answers
    if answers(cdp_url):
        return False
    exe = chrome_exe()
    os.makedirs(profile_dir, exist_ok=True)
    cmd = [exe, f"--remote-debugging-port={port_of(cdp_url)}", f"--user-data-dir={profile_dir}",
           "--no-first-run", "--no-default-browser-check", url]
    (launch or _spawn)(cmd)
    say("Opening Chrome on the portal. If it asks you to sign in, sign in in that window and leave it open.")
    for _ in range(max(1, int(wait_seconds))):
        if answers(cdp_url):
            return True
        sleep(1)
    raise ChromeNotStarted("Chrome was started but the debugging port did not answer.")


def _spawn(cmd: list[str]) -> None:
    """Start Chrome detached from the runner: closing the runner window must not close the browser."""
    kwargs = {"close_fds": True}
    if os.name == "nt":  # Windows: own process group, no console of ours
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)
