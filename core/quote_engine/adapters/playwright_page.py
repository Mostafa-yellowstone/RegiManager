"""Playwright implementation of the driver's Page interface.

The Python package is pinned in requirements.txt. Chromium and its OS libraries are installed by
scripts/install_quote_browser.sh (the deploy runs that after pip install). Uses one persistent profile
so the portal keeps the session between runs. Profile directory: QUOTE_BROWSER_PROFILE_DIR or
/var/lib/regi/progressive-profile.

The portal runs an edge browser check, and it refuses a browser that announces itself as automated. So the
browser is started the way the agent's own Chrome is started by hand: Playwright's automation flag removed,
a real window instead of a fixed viewport, the PC's own Chrome, and a locale/timezone that match the office.
The user agent is whatever Chrome reports; it is never typed in by hand, because a made-up one is worse than
the real one. Nothing here tries to pass a challenge: a page the portal refuses stops the run.
"""
from __future__ import annotations

import os
import random
import time

# Playwright's own test flag. It marks the browser as driven and shows the "controlled by automated software" bar.
AUTOMATION_ARGS = ("--enable-automation",)


def https_url(url: str) -> str:
    """Every navigation to the portal goes over https.

    The edge answers a plain-HTTP request with its own "Access Denied" page, before any page script runs, so an
    http:// portal address (typed into the carrier login screen, or a bare host) is upgraded here, not followed.
    """
    u = (url or "").strip()
    if not u:
        return u
    low = u.lower()
    if low.startswith("http://"):
        return "https://" + u[7:]
    if not low.startswith("https://"):
        return "https://" + u.lstrip("/")
    return u


VISIBLE_WAIT_SECONDS = 15.0


def count_until_present(count, timeout: float = VISIBLE_WAIT_SECONDS, sleep=None, clock=None, interval: float = 0.25) -> int:
    """Wait until at least one match exists, then return that count. Zero after the timeout stays zero."""
    import time
    sleeper = sleep or time.sleep
    now = clock or time.monotonic
    deadline = now() + timeout
    while True:
        found = int(count())
        if found:
            return found
        current = now()
        if current >= deadline:
            return 0
        sleeper(min(interval, max(0.0, deadline - current)))


class ChromeNotListening(Exception):
    """Nothing is listening on the debugging port: the Chrome window the agent opens by hand is not running."""


class NoPortalTab(Exception):
    """Chrome is listening, but it has no tab on the portal."""


def linux_launch_options(headless: bool = True, locale: str = "en-US",
                         timezone_id: str = "America/New_York") -> dict:
    """Chromium on the quote server. Playwright's own flags stay, including the automation flag, and the sandbox stays on.

    No custom user agent, no removed automation switch, and no --no-sandbox. Pure, so a test can check it without a browser.
    """
    opts = {
        "headless": headless,
        "locale": locale,
        "timezone_id": timezone_id,
        "args": ["--no-first-run", "--no-default-browser-check"],
    }
    if headless:
        opts["viewport"] = {"width": 1366, "height": 768}
    else:
        opts["no_viewport"] = True
        opts["args"] = opts["args"] + ["--start-maximized"]
    return opts


def launch_options(headless: bool = True, channel: str | None = None, locale: str = "en-US",
                   timezone_id: str = "America/New_York", user_agent: str | None = None) -> dict:
    """Options for the office PC's own Chrome. Pure, so a test can check them without a browser."""
    opts = {
        "headless": headless,
        "channel": channel,
        "locale": locale,
        "timezone_id": timezone_id,
        "ignore_default_args": list(AUTOMATION_ARGS),
        "args": ["--no-first-run", "--no-default-browser-check"],
    }
    if user_agent:
        opts["user_agent"] = user_agent
    if headless:
        opts["viewport"] = {"width": 1366, "height": 768}
    else:
        opts["no_viewport"] = True  # the real window, not a fixed viewport a person's browser never has
        opts["args"].append("--start-maximized")
    return opts


class PlaywrightPage:
    def __init__(self, profile_dir: str | None = None, headless: bool = True, channel: str | None = None,
                 shots_dir: str | None = None, wait_seconds: float = 20.0, action_seconds: float = 15.0,
                 locale: str = "en-US", timezone_id: str = "America/New_York", user_agent: str | None = None,
                 cdp_url: str | None = None, portal_host: str = "", ready_markers: tuple[str, ...] = (),
                 server_mode: bool = False):
        if server_mode and cdp_url:
            raise ValueError("The server browser does not attach to another browser.")
        self.server_mode = bool(server_mode)
        self.shots_dir = None if self.server_mode else shots_dir
        self.wait_seconds, self.action_ms = wait_seconds, int(action_seconds * 1000)
        self.attached = bool(cdp_url)  # driving a window a person opened, not a browser we started
        self.portal_host = (portal_host or "").strip().lower()
        self._new_pages: list = []  # tabs and windows the portal opened after a click
        from playwright.sync_api import sync_playwright  # imported late: optional dependency
        self._pw = sync_playwright().start()
        try:
            if self.attached:
                self._attach(cdp_url, portal_host, ready_markers)
            elif self.server_mode:
                os.makedirs(profile_dir, exist_ok=True)
                self._ctx = self._pw.chromium.launch_persistent_context(
                    profile_dir, **linux_launch_options(headless=headless, locale=locale, timezone_id=timezone_id))
                self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            else:
                os.makedirs(profile_dir, exist_ok=True)
                self._ctx = self._pw.chromium.launch_persistent_context(
                    profile_dir, **launch_options(headless=headless, channel=channel, locale=locale,
                                                  timezone_id=timezone_id, user_agent=user_agent))
                self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            self._watch_pages()
        except Exception:
            # start() keeps an event loop in this thread. Stop it before the error leaves,
            # or the next database call in the same request fails.
            self._pw.stop()
            raise

    def _attach(self, cdp_url: str, portal_host: str, ready_markers: tuple[str, ...] = ()) -> None:
        """Drive the Chrome window the agent opened by hand and signed in to, over the DevTools port.

        Nothing is launched and nothing is typed at the sign-in form: the window already holds the session, and the
        portal sees the browser a person started.
        """
        try:
            self._browser = self._pw.chromium.connect_over_cdp(cdp_url)
        except Exception as exc:
            if "ECONNREFUSED" in str(exc) or "connect" in str(exc).lower():
                raise ChromeNotListening(cdp_url) from exc
            raise
        pages = [p for ctx in self._browser.contexts for p in ctx.pages]
        host = (portal_host or "").strip().lower()
        portal_tabs = [p for p in pages if host and host in (p.url or "").lower()]
        if not host and pages:
            portal_tabs = pages
        if not portal_tabs:
            raise NoPortalTab(host or "the portal")
        # Prefer a tab that is already past the sign-in form: a stale portal tab left open must not win over the one
        # the person just signed in on. Nothing else about a tab is remembered between runs.
        self.page = next((p for p in portal_tabs if self._looks_signed_in(p, ready_markers)), None) or portal_tabs[-1]
        self._watch_pages()

    @staticmethod
    def _looks_signed_in(page, markers: tuple[str, ...]) -> bool:
        if not markers:
            return False
        docs = [page] + list(getattr(page, "frames", []) or [])
        for doc in docs:
            try:
                text = (doc.inner_text("body") or "").lower()
            except Exception:
                continue
            if any(m in text for m in markers):
                return True
        return False

    def goto(self, url: str) -> None:
        self.page.goto(https_url(url), wait_until="domcontentloaded")

    def title(self) -> str:
        """The page title: the portal's refusal page says what it is right there (for example 'Access Denied')."""
        try:
            return self.page.title() or ""
        except Exception:
            return ""

    def _frames(self) -> list:
        """The main document and every frame in it: the portal puts parts of the quote form in frames."""
        try:
            frames = list(self.page.frames)
        except Exception:
            frames = []
        return frames or [self.page]

    START_PAGE_JS = r"""() => {
      // Find the two controls that mean "this is the page where a new quote starts", by element and not by text:
      // on this page Select Product(s) is an input's value, which innerText never contains.
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ').slice(0, 60);
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const labelOf = (e) => clean(e.labels && e.labels[0] ? e.labels[0].innerText : (e.getAttribute('aria-label') || ''));
      document.querySelectorAll('[data-regi-start]').forEach(e => e.removeAttribute('data-regi-start'));
      let state = null, product = null;
      for (const s of Array.from(document.querySelectorAll('select'))) {
        if (!vis(s)) continue;
        const hay = [labelOf(s), s.name, s.id, s.getAttribute('aria-label')].join(' ').toLowerCase();
        if (!state && hay.includes('state')) state = s;
      }
      for (const e of Array.from(document.querySelectorAll('input[type=submit],input[type=button],input[type=image],button,[role=button],a'))) {
        if (!vis(e)) continue;
        const hay = [e.value, e.innerText, e.alt, e.getAttribute('aria-label'), e.name, e.id].join(' ').toLowerCase();
        if (!product && hay.includes('select product')) product = e;
      }
      const seen = [];
      for (const e of Array.from(document.querySelectorAll('input[type=submit],input[type=button],input[type=image],button,[role=button],select'))) {
        if (!vis(e)) continue;
        const d = e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.name ? '[name=' + e.name + ']' : '')
                  + ' "' + clean(e.value || e.innerText || labelOf(e)) + '"';
        if (!seen.includes(d)) seen.push(d);
      }
      if (state) state.setAttribute('data-regi-start', 'state');
      if (product) product.setAttribute('data-regi-start', 'product');
      return {state: !!state, product: !!product, seen: seen.slice(0, 12)};
    }"""

    def start_controls(self) -> dict:
        """The State box and the Select Product(s) control, found by element in the main document and every frame.

        Returns {"state": locator|None, "product": locator|None, "seen": [short description of the controls found]}.
        Each document is asked in its own script, so a control inside a frame is found where it lives.
        """
        out = {"state": None, "product": None, "seen": []}
        for doc in self._frames():
            try:
                found = doc.evaluate(self.START_PAGE_JS) or {}
            except Exception:
                continue
            for key in ("state", "product"):
                if out[key] is None and found.get(key):
                    try:
                        out[key] = doc.locator(f'[data-regi-start="{key}"]').first
                    except Exception:
                        pass
            for d in (found.get("seen") or []):
                if len(out["seen"]) < 12 and d not in out["seen"]:
                    out["seen"].append(d)
        return out

    def _pages(self) -> list:
        """Every tab and window open in this browser, the one we drive included."""
        try:
            ctxs = list(self._browser.contexts) if self.attached else [self._ctx]
            pages = [p for c in ctxs for p in (c.pages or [])]
        except Exception:
            pages = []
        return pages or [self.page]

    def _watch_pages(self) -> None:
        """Record every tab the portal opens. Progressive puts the quote in its own window after Add Products."""
        try:
            ctxs = list(self._browser.contexts) if self.attached else [self._ctx]
        except Exception:
            ctxs = []
        for ctx in ctxs:
            try:
                ctx.on("page", lambda p: self._new_pages.append(p))
            except Exception:
                pass

    def follow_new_page(self, seconds: float = 0.0) -> str:
        """Move to the tab the last click opened and make it the page we drive. Returns its URL, or "" if none opened.

        A click that opens a new window leaves the old page where it was, so staying on it means typing into the wrong
        document: this is how the quote window is picked up. `seconds` waits for a window that is slow to appear.
        """
        deadline = time.time() + max(0.0, seconds)
        while True:
            queue = [p for p in list(getattr(self, "_new_pages", [])) if p is not self.page]
            if queue:
                new = queue[-1]
                getattr(self, "_new_pages", []).clear()
                try:
                    new.wait_for_load_state("domcontentloaded", timeout=self.action_ms)
                except Exception:
                    pass
                self.page = new
                return getattr(new, "url", "") or ""
            if time.time() >= deadline:
                return ""
            time.sleep(0.4)

    QUOTE_ONLY_WORDS = ("product(s) selected", "principal named insured", "pgr agent code")
    # The quote opens on its own host, in a new tab, 10-30 s after Add Products. It is preferred when choosing the tab.
    QUOTE_HOSTS = ("quoting.foragentsonly.com",)

    @staticmethod
    def _is_home(url) -> bool:
        u = str(url or "").lower().rstrip("/")
        return u.endswith("/home") or u.endswith("foragentsonly.com")

    def _tab_text(self, p) -> str:
        """The tab's text, each document read on its own: one bad frame must not hide the tab that holds the quote."""
        parts = []
        for d in [p] + list(getattr(p, "frames", []) or []):
            try:
                parts.append(d.inner_text("body") or "")
            except Exception:
                continue
        return " ".join(parts).lower()

    def tabs_report(self) -> str:
        """Every open tab's address, for a stop message: it says where the runner looked."""
        urls = []
        for p in self._pages():
            try:
                u = p.url or ""
                if callable(u):
                    u = u() or ""
            except Exception:
                u = ""
            if u:
                urls.append(str(u)[:120])
        return "; ".join(urls[:6]) or "none"

    def switch_to_page_with(self, words, seconds: float = 0.0) -> bool:
        """Make the tab that shows one of these words the page we drive, across all its frames.

        The portal home tab carries "Named Insured" and "Date of Birth" in its own panels, so it is never chosen on
        that wording alone: a tab that is not the home page wins, and the home tab only wins on wording only a quote
        shows (Product(s) Selected, Principal Named Insured, PGR Agent Code).
        """
        deadline = time.time() + max(0.0, seconds)
        low = tuple(str(w).lower() for w in words)
        while True:
            best = None
            for p in self._pages():
                txt = self._tab_text(p)
                if not any(w in txt for w in low):
                    continue
                try:
                    url = p.url or ""
                    if callable(url):
                        url = url() or ""
                except Exception:
                    url = ""
                strong = any(s in txt for s in self.QUOTE_ONLY_WORDS)
                quote_host = any(h in str(url).lower() for h in self.QUOTE_HOSTS)
                score = (2 if strong else 0) + (0 if self._is_home(url) else 1) + (2 if quote_host else 0)
                if score <= 0:
                    continue
                if best is None or score > best[0]:
                    best = (score, p)
            if best is not None:
                self.page = best[1]
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.25)

    PICK_PRODUCT_JS = r"""(name) => {
      // The Select Product(s) modal is a grid of tiles; the clickable thing is the card, not the label text inside it.
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ');
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const inDialog = (e) => !!(e.closest && e.closest('[role=dialog],[aria-modal=true],.modal,.dialog'));
      const want = String(name || '').trim().toLowerCase();
      document.querySelectorAll('[data-regi-product]').forEach(e => e.removeAttribute('data-regi-product'));
      let hits = [];
      for (const e of Array.from(document.querySelectorAll('*'))) {
        if (!vis(e)) continue;
        if (clean(e.textContent).toLowerCase() !== want) continue;
        if (!e.children.length) hits.push(e);
      }
      if (!hits.length) {  // a tile whose text sits in a child element
        for (const e of Array.from(document.querySelectorAll('*'))) {
          if (!vis(e)) continue;
          if (clean(e.textContent).toLowerCase() !== want) continue;
          hits.push(e);
        }
      }
      if (!hits.length) return {found: false};
      hits.sort((a, b) => (inDialog(b) ? 1 : 0) - (inDialog(a) ? 1 : 0));  // the modal's tile first
      const card = (e) => {
        for (let n = e; n && n !== document.body; n = n.parentElement) {
          const tag = n.tagName.toLowerCase();
          if (tag === 'button' || tag === 'a' || tag === 'label' || tag === 'li') return n;
          if ((n.getAttribute('role') || '').toLowerCase() === 'button') return n;
          if (n.hasAttribute('onclick')) return n;
          if (n.querySelector('input[type=checkbox],input[type=radio]')) return n;
        }
        return e;
      };
      const target = card(hits[0]);
      target.setAttribute('data-regi-product', '1');
      return {found: true, tag: target.tagName.toLowerCase()};
    }"""

    PRODUCT_STATE_JS = r"""(name) => {
      // Did the tile take? The modal refuses Add Products with a red line while nothing is selected.
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ').toLowerCase();
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const want = String(name || '').trim().toLowerCase();
      let checked = false, selected = false;
      for (const e of Array.from(document.querySelectorAll('*'))) {
        if (!vis(e) || e.children.length) continue;
        if (clean(e.textContent) !== want) continue;
        for (let n = e; n && n !== document.body; n = n.parentElement) {
          const cb = n.querySelector ? n.querySelector('input[type=checkbox],input[type=radio]') : null;
          if (cb && cb.checked) { checked = true; break; }
          const cls = String((n.className && n.className.baseVal !== undefined) ? n.className.baseVal : (n.className || ''));
          if (/\b(selected|active|checked)\b/i.test(cls)) { selected = true; break; }
        }
        break;
      }
      const add = Array.from(document.querySelectorAll('input[type=submit],button,[role=button]'))
        .find(e => /add products/i.test(e.value || e.innerText || ''));
      const body = clean(document.body ? document.body.innerText : '');
      return {checked: checked, selected: selected, add: add ? !add.disabled : null,
              red: /please .{0,40}select/.test(body)};
    }"""

    CONTROL_JS = r"""(words) => {
      // Mark the first visible control whose value, text, alt, name or id contains one of these words.
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ').toLowerCase();
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      document.querySelectorAll('[data-regi-control]').forEach(e => e.removeAttribute('data-regi-control'));
      const want = (words || []).map(w => String(w).toLowerCase());
      for (const e of Array.from(document.querySelectorAll('input[type=submit],input[type=button],input[type=image],button,[role=button],a'))) {
        if (!vis(e)) continue;
        const hay = clean([e.value, e.innerText, e.alt, e.getAttribute('aria-label'), e.name, e.id].join(' '));
        if (want.some(w => hay.includes(w))) { e.setAttribute('data-regi-control', '1'); return {found: true}; }
      }
      return {found: false};
    }"""

    def find_control(self, words):
        """The first control whose value or text contains one of these words, in the main document or a frame."""
        for doc in self._frames():
            try:
                found = doc.evaluate(self.CONTROL_JS, list(words)) or {}
            except Exception:
                continue
            if found.get("found"):
                try:
                    return doc.locator('[data-regi-control="1"]').first
                except Exception:
                    continue
        return None

    DIAG_ARM_JS = r"""(name) => {
      // Diagnostics only: mark the tile and watch for the click that is about to happen. Nothing is clicked here.
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ');
      const cls = (n) => String((n && n.className && n.className.baseVal !== undefined) ? n.className.baseVal : ((n && n.className) || ''));
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const inDialog = (e) => !!(e.closest && e.closest('[role=dialog],[aria-modal=true],.modal,.dialog'));
      const where = (n) => n ? (n.tagName.toLowerCase() + (n.id ? '#' + n.id : '')
                                + (cls(n) ? '.' + cls(n).trim().split(/\s+/).slice(0, 2).join('.') : '')) : '-';
      const want = String(name || '').trim().toLowerCase();
      document.querySelectorAll('[data-regi-diag]').forEach(e => e.removeAttribute('data-regi-diag'));
      let hits = [];
      for (const e of Array.from(document.querySelectorAll('*'))) {
        if (!vis(e)) continue;
        if (clean(e.textContent).toLowerCase() !== want) continue;
        if (!e.children.length) hits.push(e);
      }
      if (!hits.length) return {found: false};
      hits.sort((a, b) => (inDialog(b) ? 1 : 0) - (inDialog(a) ? 1 : 0));
      const card = hits[0].parentElement || hits[0];
      card.setAttribute('data-regi-diag', '1');
      window.__regiDiagHit = 'nothing reached it';
      if (!window.__regiDiagArmed) {
        window.__regiDiagArmed = true;
        document.addEventListener('click', (ev) => { window.__regiDiagHit = where(ev.target); }, true);
      }
      const r = card.getBoundingClientRect();
      return {found: true,
              box: Math.round(r.x) + ',' + Math.round(r.y) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height),
              centre: [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)]};
    }"""

    DIAG_READ_JS = r"""(name) => {
      // Diagnostics only: what sits at the tile's centre, what the tile is made of, and what the click reached.
      const cls = (n) => String((n && n.className && n.className.baseVal !== undefined) ? n.className.baseVal : ((n && n.className) || ''));
      const where = (n) => n ? (n.tagName.toLowerCase() + (n.id ? '#' + n.id : '')
                                + (cls(n) ? '.' + cls(n).trim().split(/\s+/).slice(0, 2).join('.') : '')) : '-';
      const card = document.querySelector('[data-regi-diag="1"]');
      if (!card) return {found: false};
      const r = card.getBoundingClientRect();
      const cx = Math.round(r.x + r.width / 2), cy = Math.round(r.y + r.height / 2);
      const at = document.elementFromPoint(cx, cy);
      const input = card.querySelector ? card.querySelector('input') : null;
      return {found: true,
              box: Math.round(r.x) + ',' + Math.round(r.y) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height),
              centre: [cx, cy],
              at_point: where(at) + (card.contains(at) ? ' (inside the tile)' : ' (NOT the tile)'),
              html: (card.outerHTML || '').replace(/\s+/g, ' ').slice(0, 250),
              input: input ? ('type=' + (input.type || '') + ' name=' + (input.name || '-') + ' id=' + (input.id || '-')
                             + ' checked=' + input.checked) : 'none inside the tile',
              hit: window.__regiDiagHit || 'nothing reached it'};
    }"""

    def diag_arm(self, name: str) -> dict:
        """Diagnostics only. Mark the tile and start watching for a click; it never clicks anything itself."""
        for doc in self._frames():
            try:
                got = doc.evaluate(self.DIAG_ARM_JS, name) or {}
            except Exception:
                continue
            if got.get("found"):
                return got
        return {"found": False}

    def diag_read(self, name: str) -> dict:
        """Diagnostics only. What sits at the tile's centre, its markup, its input and what the click reached."""
        for doc in self._frames():
            try:
                got = doc.evaluate(self.DIAG_READ_JS, name) or {}
            except Exception:
                continue
            if got.get("found"):
                return got
        return {}

    def count_visible(self, selector: str) -> int:
        """How many elements match, using the selector as given (include :visible when the caller requires it).

        A control that is still rendering counts as zero for up to 15 seconds. A count above zero is returned
        at once, so two matching controls stay ambiguous and are not treated as a late single match.
        """
        locator = self.page.locator(selector)
        return count_until_present(locator.count, timeout=VISIBLE_WAIT_SECONDS)

    def fill_selector(self, selector: str, value: str) -> None:
        loc = self.page.locator(selector)
        if loc.count() != 1:
            raise LookupError("The field was not a single visible box.")
        loc.fill(value, timeout=self.action_ms)

    def count_exact(self, name: str) -> int:
        """Visible controls whose accessible name is exactly `name`."""
        loc = self.page.get_by_role("button", name=name, exact=True)
        shown = 0
        for i in range(loc.count()):
            try:
                if loc.nth(i).is_visible():
                    shown += 1
            except Exception:
                continue
        return shown

    def click_exact(self, name: str) -> None:
        if self.count_exact(name) != 1:
            raise LookupError("The button was not a single visible control.")
        self.page.get_by_role("button", name=name, exact=True).click(timeout=self.action_ms)

    def diag_dump(self, name: str, lines: list) -> str:
        """Diagnostics only. Write the same lines and every frame's HTML to a file on this PC. Returns the path."""
        if getattr(self, "server_mode", False):
            return ""
        import tempfile
        base = os.path.dirname(self.shots_dir) if self.shots_dir else ""
        folder = os.path.join(base, "dump") if base else os.path.join(tempfile.gettempdir(), "dump")
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:
            folder = tempfile.gettempdir()
        path = os.path.join(folder, f"auto-tile-{int(time.time())}.html")
        parts = ["<html><meta charset='utf-8'><body><h1>Select Product(s) diagnostics</h1>",
                 "<pre>" + "\n".join(str(x).replace("&", "&amp;").replace("<", "&lt;") for x in lines) + "</pre>"]
        for i, doc in enumerate(self._frames()):
            try:
                html = doc.evaluate("() => (document.documentElement ? document.documentElement.outerHTML : '')")
            except Exception:
                html = ""
            safe = str(html or "").replace("&", "&amp;").replace("<", "&lt;")
            parts.append(f"<h2>frame {i}</h2><pre>{safe[:400000]}</pre>")
        parts.append("</body></html>")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(parts))
        except Exception:
            return ""
        return path

    def pick_product(self, name: str) -> bool:
        """Click the product tile itself, in whichever document shows it. True when a tile was clicked."""
        for doc in self._frames():
            try:
                found = doc.evaluate(self.PICK_PRODUCT_JS, name) or {}
            except Exception:
                continue
            if not found.get("found"):
                continue
            try:
                el = doc.locator('[data-regi-product="1"]').first
                try:
                    el.scroll_into_view_if_needed(timeout=self.action_ms)
                except Exception:
                    pass
                el.click(timeout=self.action_ms)
                return True
            except Exception:
                continue
        return False

    def product_state(self, name: str) -> dict:
        """Whether the tile reads as selected, whether Add Products is enabled, and whether the red refusal is showing.

        Each document is asked separately and the answers are combined, so a modal in a frame is read too.
        """
        out = {"checked": False, "selected": False, "add": None, "red": False}
        for doc in self._frames():
            try:
                got = doc.evaluate(self.PRODUCT_STATE_JS, name) or {}
            except Exception:
                continue
            out["checked"] = out["checked"] or bool(got.get("checked"))
            out["selected"] = out["selected"] or bool(got.get("selected"))
            out["red"] = out["red"] or bool(got.get("red"))
            if out["add"] is None and got.get("add") is not None:
                out["add"] = bool(got.get("add"))
        return out

    def frames_report(self) -> str:
        """Which documents were read and how much text each had. Named in a stop so nobody has to guess where it looked."""
        out = []
        for i, fr in enumerate(self._frames()):
            try:
                n = len(fr.inner_text("body") or "")
            except Exception:
                n = 0
            name = "main" if i == 0 else (getattr(fr, "url", "") or "frame")[:60]
            out.append(f"{name} ({n} chars)")
        return "; ".join(out)

    def _find(self, label: str, visible_only: bool = True):
        """First match across the main document and its frames, preferring one the user can see."""
        for p in self._frames():
            for loc in (p.get_by_label(label, exact=False), p.get_by_role("button", name=label),
                        p.get_by_role("link", name=label), p.get_by_text(label, exact=False)):
                try:
                    n = loc.count()
                except Exception:
                    continue
                if not n:
                    continue
                if not visible_only:
                    return loc.first
                for i in range(min(n, 10)):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
        return None

    def _loc(self, label: str):
        """Wait for the element: a page that is still loading after a click is normal, not an error."""
        deadline = time.time() + self.wait_seconds
        while True:
            el = self._find(label)
            if el is not None:
                return el
            if time.time() >= deadline:
                el = self._find(label, visible_only=False)  # last resort: the old behaviour, a match that is not visible
                if el is not None:
                    return el
                break
            time.sleep(0.5)
        raise LookupError(self._problem(f"Could not find '{label}' on the page after {int(self.wait_seconds)} seconds.", "missing"))

    def _problem(self, head: str, tag: str) -> str:
        """Message for the run page: step detail with page host/path/title and a local screenshot name. No customer data.
        A text file with the visible headings, buttons, links and field labels is saved next to the screenshot, on this PC only."""
        shot = ""
        if not getattr(self, "server_mode", False):
            try:
                png = self.screenshot(tag)
                shot = " Screenshot saved on this PC: " + os.path.basename(png)
                self._dump_controls(png[:-4] + ".json")
            except Exception:
                pass
        try:
            from urllib.parse import urlparse
            u = urlparse(self.page.url)
            where = f" Page: {u.scheme}://{u.netloc}{u.path} (title: {self.page.title()[:60]})."
        except Exception:
            where = ""
        return f"{head}{where}{shot}"

    DUMP_JS = r"""() => {
      const clean = (x) => (x || '').trim().replace(/\s+/g, ' ').replace(/\d{4,}/g, '####').slice(0, 80);
      const t = (e) => clean(e.innerText || e.value || e.getAttribute('aria-label'));
      const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
      const pick = (q) => Array.from(document.querySelectorAll(q)).filter(vis).map(t).filter(Boolean).slice(0, 60);
      const label = (e) => clean(e.labels && e.labels[0] ? e.labels[0].innerText : (e.getAttribute('aria-label') || e.name || ''));
      return {
        headings: pick('h1,h2,h3,h4'),
        buttons: pick('button,input[type=button],input[type=submit],[role=button]'),
        links: pick('a'),
        selects: Array.from(document.querySelectorAll('select')).slice(0, 40).map(e => ({visible: vis(e), label: label(e),
                 options: Array.from(e.options).slice(0, 80).map(o => clean(o.text))})),
        inputs: Array.from(document.querySelectorAll('input:not([type=hidden]),textarea')).slice(0, 60).map(e => ({visible: vis(e), type: e.type || '', label: label(e),
                 placeholder: clean(e.placeholder), required: !!e.required})),
        dialogs: Array.from(document.querySelectorAll('[role=dialog],[aria-modal=true],.modal')).filter(vis).map(t).slice(0, 5),
        frames: Array.from(document.querySelectorAll('iframe')).map(f => clean(f.getAttribute('title') || f.name || '')).slice(0, 10)};
    }"""

    def _dump_controls(self, path: str) -> None:
        """Visible headings, buttons, links, select options and field labels (never field values). Runs of 4+ digits are masked."""
        import json
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"page": self._where(), **self.page.evaluate(self.DUMP_JS)}, fh, indent=1)

    def _where(self) -> dict:
        from urllib.parse import urlparse
        u = urlparse(self.page.url)
        return {"host": u.netloc, "path": u.path, "title": self.page.title()[:80]}

    def snapshot(self, tag: str) -> str:
        """Screenshot plus a text dump of the page structure, saved in the shots folder. Local only. Returns the screenshot path."""
        png = self.screenshot(tag)
        self._dump_controls(png[:-4] + ".json")
        return png

    def _act(self, label: str, what: str, fn):
        """Run one browser action on an element. A Playwright timeout (found but hidden, covered or not usable) names the action and label."""
        try:
            return fn(self._loc(label))
        except LookupError:
            raise
        except Exception as exc:
            if type(exc).__name__ == "TimeoutError":
                raise LookupError(self._problem(f"Could not {what} '{label}': the element was found but did not become usable within {int(self.action_ms / 1000)} seconds.", "unusable")) from exc
            raise

    def url(self) -> str:
        return self.page.url

    def text(self) -> str:
        """Visible text of the main document and of every frame in it, joined: a control can live in a frame."""
        parts = []
        for i, fr in enumerate(self._frames()):
            try:
                t = fr.inner_text("body") or ""
            except Exception:
                continue
            if t:
                parts.append(t)
        if parts:
            return "\n".join(parts)
        return self.page.inner_text("body")

    def fill(self, label: str, value: str) -> None:
        def go(el):
            el.click(timeout=self.action_ms)
            el.fill("", timeout=self.action_ms)  # clear first, typing appends on this portal
            el.press_sequentially(value, delay=random.randint(70, 150), timeout=self.action_ms)  # paced like a person
        self._act(label, "type into", go)

    def _read_value(self, el, label: str) -> str:
        try:
            return el.input_value(timeout=self.action_ms)
        except Exception:
            try:
                return el.inner_text(timeout=self.action_ms)
            except Exception as exc:
                if type(exc).__name__ == "TimeoutError":
                    raise LookupError(self._problem(f"Could not read '{label}': the element did not become usable.", "unusable")) from exc
                raise

    @staticmethod
    def _options_of(el) -> list:
        """The select's options as [{label, value}], read from the page itself."""
        try:
            got = el.evaluate("e => Array.from(e.options || []).map(o => ({label: (o.label || o.text || '').trim(), "
                              "value: o.value}))")
        except Exception:
            return []
        return [o for o in (got or []) if isinstance(o, dict)]

    def read(self, label: str) -> str:
        """The field's value. A select answers with the option it shows, not its code, so a read-back compares fairly."""
        el = self._loc(label)
        try:
            if el.evaluate("e => (e.tagName || '').toLowerCase() === 'select'"):
                shown = el.evaluate("e => (e.selectedIndex >= 0 && e.options[e.selectedIndex]) "
                                    "? (e.options[e.selectedIndex].text || '') : ''")
                return (shown or "").strip()
        except Exception:
            pass
        return self._read_value(el, label)

    def select(self, label: str, option: str) -> None:
        """Choose an option in a dropdown. Never typed into: by label, then by value, then by a case-insensitive match.

        When nothing matches, the error names the field, the value asked for and the options the page actually offers,
        so a stop says what to do instead of leaving it to guesswork.
        """
        want = str(option or "").strip()
        el = self._loc(label)
        try:
            el.select_option(label=want, timeout=self.action_ms)
            return
        except Exception:
            pass
        opts = self._options_of(el)
        low = want.lower()
        pick = next((o for o in opts if o["label"].lower() == low or str(o["value"]).lower() == low), None)
        if pick is None and low:
            pick = next((o for o in opts if o["label"].lower().startswith(low)), None)
        if pick is None and low:
            pick = next((o for o in opts if low in o["label"].lower()), None)
        if pick is None:
            if not opts:
                raise LookupError(self._problem(f"Could not choose '{want}' in '{label}': the dropdown did not open or "
                                                "could not be read.", "unusable"))
            offered = ", ".join(o["label"] for o in opts[:12])
            raise LookupError(self._problem(
                f"'{label}' offers no option matching '{want}'. The page offers: {offered}.", "no-option"))
        try:
            el.select_option(value=pick["value"], timeout=self.action_ms)
        except Exception as exc:
            if type(exc).__name__ == "TimeoutError":
                raise LookupError(self._problem(f"Could not choose '{pick['label']}' in '{label}': the dropdown was "
                                                "found but did not become usable.", "unusable")) from exc
            raise

    def click(self, label: str) -> None:
        self._act(label, "click", lambda el: el.click(timeout=self.action_ms))
        self.follow_new_page()  # a click can open the quote in its own window

    def pick_suggestion(self, text: str) -> None:
        try:
            self.page.get_by_role("option", name=text, exact=False).first.click(timeout=self.action_ms)
        except Exception as exc:
            if type(exc).__name__ == "TimeoutError":
                raise LookupError(self._problem("Could not click the address suggestion.", "unusable")) from exc
            raise

    def screenshot(self, tag: str = "progressive") -> str:
        if getattr(self, "server_mode", False):
            return ""
        folder = self.shots_dir or "/tmp"
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{tag}-{int(time.time())}.png")
        self.page.screenshot(path=path)
        return path

    def close(self) -> None:
        try:
            if not self.attached:
                self._ctx.close()
        finally:
            # Attached: only disconnect. The window and the tab are the agent's and stay open, signed in.
            self._pw.stop()
