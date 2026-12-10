from unittest.mock import patch

from django.test import SimpleTestCase

from core.quote_engine.adapters import progressive_portal_spec as spec
from core.quote_engine.adapters.progressive import PortalQuestion
from core.quote_engine.adapters.progressive_driver import PortalBlocked, PortalValidation, ProgressiveBrowserDriver


class FakePage:
    def __init__(self, text="", reset_once=None, errors_on=None, vin_verified=True, gender_options=None):
        self.vals, self.clicks, self._text = {}, [], text
        self.reset_once, self.errors_on, self.vin_verified = set(reset_once or []), errors_on, vin_verified
        self.suggestions = []
        self.gender_options = gender_options

    def options(self, label):
        if label == spec.NAMED_INSURED["gender"] and self.gender_options:
            return list(self.gender_options)
        return []

    def text(self):
        t = self._text
        if self.vin_verified and "VIN:" in self.vals:
            t += "\nVERIFIED"
        if self.errors_on and self.clicks and self.clicks[-1].startswith(self.errors_on):
            t += "\nError: \nFirst Name: Required to continue"
        return t

    def fill(self, label, value): self.vals[label] = value
    def read(self, label): return self.vals.get(label, "")

    def select(self, label, option):
        if label in self.reset_once:  # portal reset the field after a dependent change: first try is lost
            self.reset_once.discard(label)
            self.vals[label] = ""
        else:
            self.vals[label] = option

    def click(self, label): self.clicks.append(label)
    def pick_suggestion(self, text): self.suggestions.append(text)
    def screenshot(self): return "/tmp/x.png"
    def close(self): self.closed = True


def drv(page):
    return ProgressiveBrowserDriver(page, "u", "p", sleep=lambda s: None)


class BlankOncePage(FakePage):
    """The portal blanked one dropdown once, the way it did with Years Licensed in the recorded session."""

    def __init__(self, label, **kw):
        super().__init__(**kw)
        self.label, self.blanked = label, 0

    def read(self, label):
        if label == self.label and self.vals.get(label) and not self.blanked:
            self.blanked += 1
            return ""
        return self.vals.get(label, "")


class ErrorPagePage(FakePage):
    """The quote app answers a submitted step with its own error page, and RECOVER QUOTE brings the quote back."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.error = False

    def text(self):
        return "An error has occurred\nRECOVER QUOTE" if self.error else super().text()

    def click(self, label):
        super().click(label)
        if label.startswith("PRODUCTS"):
            self.error = True
        elif label == spec.RECOVER_BUTTON:
            self.error = False


DRIVER = {"first_name": "Test", "last_name": "Quoteqa", "dob": "01/15/1985", "gender": "M", "phone": "(718) 555-0142",
          "address": {"line1": "1 Centre Street", "city": "New York", "zip": "10007"}}
VEH = {"vin": "1HGCM82633A004352", "effective_date": "11/26/2026"}


class DriverTests(SimpleTestCase):
    def test_miles_band(self):
        self.assertEqual(spec.miles_band(10000), "10,000 - 11,999")
        self.assertEqual(spec.miles_band(500), "0 - 3,999")
        self.assertEqual(spec.miles_band(99999), "30,000 - 99,999")

    def test_named_insured_and_vehicle_flow(self):
        p = FakePage()
        d = drv(p)
        d.enter_drivers([DRIVER], {})
        self.assertEqual(p.vals[spec.NAMED_INSURED["phone"]], "7185550142")
        self.assertEqual(p.vals[spec.NAMED_INSURED["dob"]], "01/15/1985")
        self.assertEqual(p.suggestions, ["1 Centre Street"])
        d.enter_vehicles([VEH], {"vehicle_use": "personal", "annual_miles": 10000, "marital_status": "single", "residence": "other"})
        self.assertIn("No additional risks apply", p.clicks)
        self.assertEqual(p.vals[spec.VEHICLE["miles"]], "10,000 - 11,999")

    def test_dependent_reset_is_retried_once(self):
        p = FakePage(reset_once=[spec.ADDITIONAL["prior_pgr"]])
        drv(p).enter_drivers([DRIVER], {})
        drv(p).enter_vehicles([VEH], {})
        self.assertEqual(p.vals[spec.ADDITIONAL["prior_pgr"]], "No")

    def test_portal_errors_are_raised(self):
        p = FakePage(errors_on="PRODUCTS")
        with self.assertRaises(PortalValidation) as cm:
            drv(p).enter_drivers([DRIVER], {})
        self.assertIn("Required to continue", cm.exception.errors[0])

    def test_challenge_stops_run(self):
        with self.assertRaises(PortalBlocked):
            drv(FakePage(text="Please verify you are human")).new_auto_quote("New York")

    def test_unverified_vin_asks(self):
        p = FakePage(vin_verified=False)
        with self.assertRaises(PortalQuestion):
            drv(p).enter_vehicles([VEH], {})

    def test_rejected_otp_stops(self):
        p = FakePage(text="Your login needs to be reauthenticated. One-time passcode")
        with self.assertRaises(PortalBlocked):
            drv(p).login(lambda: "000000")

    def test_stops_at_coverages(self):
        with self.assertRaises(PortalQuestion):
            drv(FakePage()).go_to_point_of_sale()

    def test_paperless_is_set_to_no_because_no_customer_email_is_entered(self):
        p = FakePage()
        d = drv(p)
        d.enter_drivers([DRIVER], {})
        d.enter_vehicles([VEH], {})
        self.assertEqual(p.vals[spec.ADDITIONAL["paperless"]], "No")

    def test_a_dropdown_the_portal_blanked_is_set_again(self):
        # Recorded Nov 24: Years Licensed came back blank twice after other fields changed.
        p = BlankOncePage(spec.HOUSEHOLD["years_licensed"])
        d = drv(p)
        d.enter_drivers([DRIVER], {})
        d.enter_vehicles([VEH], {})
        self.assertEqual(p.blanked, 1)
        self.assertEqual(p.vals[spec.HOUSEHOLD["years_licensed"]], "3 years or more")

    def test_full_coverage_chooses_comprehensive_and_collision(self):
        p = FakePage(text="Total Auto Premium: $6,332.00")
        drv(p).set_coverage({"vehicles": [{"comp_collision": True}]})
        self.assertEqual(p.vals[spec.COVERAGE["comp"]], "$1,000")
        self.assertEqual(p.vals[spec.COVERAGE["collision"]], "$1,000")
        self.assertIn("RECALCULATE", p.clicks)

    def test_liability_only_leaves_the_deductibles_alone(self):
        p = FakePage(text="Total Auto Premium: $6,332.00")
        drv(p).set_coverage({"vehicles": [{"comp_collision": False}]})
        self.assertNotIn(spec.COVERAGE["comp"], p.vals)
        self.assertNotIn(spec.COVERAGE["collision"], p.vals)

    def test_the_premium_is_read_from_the_coverages_page_wording(self):
        # Recorded wording on Coverages is "Total Auto Premium:$", not "Total Premium:".
        self.assertEqual(drv(FakePage(text="Total Auto Premium: $6,332.00")).read_indicative(), 6332.0)
        self.assertEqual(drv(FakePage(text="Total Premium: $6,408.00")).read_indicative(), 6408.0)

    def test_the_error_page_is_recovered_and_the_run_carries_on(self):
        p = ErrorPagePage()
        d = drv(p)
        d.enter_drivers([DRIVER], {})
        self.assertIn(spec.RECOVER_BUTTON, p.clicks)
        self.assertTrue(any("RECOVER QUOTE" in n for n in d.notes))


class FakeCred:
    class Status:
        LOCKED = "locked"
    enabled = True
    username = "u"
    portal_url = ""
    def __init__(self): self.results = []
    def has_password(self): return True
    def get_password(self, actor="", purpose=""): return "p"
    def record_result(self, ok, status=None, error=""): self.results.append((ok, status))


REQ = {"line_of_business": "auto", "contact": {"phone": "7185550142"}, "effective_date": "2099-01-01",
       "garaging_address": {"street": "1 Centre Street", "city": "New York", "state": "NY", "zip": "10007"},
       "drivers": [{"first_name": "A", "last_name": "B", "date_of_birth": "1985-01-15", "gender": "male"}],
       "vehicles": [{"vin": "1HGCM82633A004352"}]}


class WiringTests(SimpleTestCase):
    def test_converts_request_for_driver(self):
        from core.quote_engine.adapters import progressive_wiring as w
        d, v, why = w.to_driver_input(REQ)
        self.assertIsNone(why)
        self.assertEqual(d[0]["dob"], "01/15/1985")
        self.assertEqual(d[0]["address"]["line1"], "1 Centre Street")
        self.assertEqual(v[0]["effective_date"], "01/01/2099")

    def test_a_missing_gender_is_not_invented_and_the_driver_stops_on_the_field(self):
        from core.quote_engine.adapters import progressive_wiring as w
        req = {**REQ, "drivers": [{**REQ["drivers"][0], "gender": ""}]}
        d, _v, why = w.to_driver_input(req)
        self.assertIsNone(why)                 # the run is not refused here
        self.assertEqual(d[0]["gender"], "")  # and nothing is assumed on the way
        with self.assertRaises(PortalQuestion) as cm:
            drv(FakePage(gender_options=["Male", "Female"])).enter_drivers(d, {})
        self.assertIn("Male, Female", str(cm.exception))

    def test_needs_credential_and_otp_provider(self):
        from core.quote_engine.adapters import progressive_wiring as w
        fn = w.make_quote_fn(page_factory=lambda: FakePage())
        self.assertEqual(fn(dict(REQ)).status, "needs_input")
        self.assertEqual(fn({**REQ, "_credential": FakeCred()}).status, "needs_input")

    def _quote_without_browser(self, exc):
        from core.quote_engine.adapters import progressive_wiring as w
        req = {**REQ, "_credential": FakeCred(), "otp_provider": lambda: "1"}
        with patch("core.quote_engine.adapters.playwright_page.PlaywrightPage", side_effect=exc):
            return w.make_quote_fn()(req)

    def test_missing_browser_does_not_invent_a_premium(self):
        r = self._quote_without_browser(ImportError("no playwright"))
        self.assertEqual(r.status, "needs_input")
        self.assertEqual(r.detail, "The browser (Playwright/Chromium) is not installed on the server yet.")
        self.assertIsNone(r.premium_term)
        self.assertIsNone(r.premium_monthly)

    def test_missing_chromium_binary_does_not_invent_a_premium(self):
        r = self._quote_without_browser(RuntimeError(
            "Executable doesn't exist at /ms-playwright/chromium\n"
            "Please run the following command to download new browsers:\nplaywright install"))
        self.assertEqual(r.status, "needs_input")
        self.assertIsNone(r.premium_term)
        self.assertIsNone(r.premium_monthly)

    def test_other_browser_startup_error_is_not_a_premium(self):
        from core.quote_engine.adapters import progressive_wiring as w
        req = {**REQ, "_credential": FakeCred(), "otp_provider": lambda: "1"}
        with patch("core.quote_engine.adapters.playwright_page.PlaywrightPage", side_effect=RuntimeError("connection reset")):
            with self.assertRaises(RuntimeError):
                w.make_quote_fn()(req)

    def test_challenge_locks_the_login(self):
        from core.quote_engine.adapters import progressive_wiring as w
        cred = FakeCred()
        r = w.make_quote_fn(page_factory=lambda: FakePage(text="Access Denied unusual activity"))({**REQ, "_credential": cred, "otp_provider": lambda: "1"})
        self.assertEqual(r.status, "error")
        self.assertEqual(cred.results[-1], (False, "locked"))

    def test_set_coverage_order_and_values(self):
        p = FakePage(text="Total Auto Premium: $6,332.00")
        d = drv(p)
        d.set_coverage({"bi_pd": "25/50/25", "med_pay": 5000, "obel": 25000})
        self.assertEqual(p.vals[spec.COVERAGE["um_uim"]], "25/50 Excluding Supplementary")
        self.assertEqual(p.vals[spec.COVERAGE["med_pay"]], "$5,000 Per Person")
        self.assertEqual(p.clicks[-1], "RECALCULATE")

    def test_set_coverage_stops_when_no_premium(self):
        with self.assertRaises(PortalQuestion):
            drv(FakePage(text="$ --.--")).set_coverage({})

    def test_pos_requires_ordered_state(self):
        p = FakePage(text="TOTAL PREMIUM $6,408.00 ORDER POINT OF SALE Not Ordered Not Ordered")
        with self.assertRaises(PortalQuestion):
            drv(p).go_to_point_of_sale()
        self.assertNotIn("BIND", " ".join(p.clicks).upper())


class GenderTests(SimpleTestCase):
    def test_gender_from_details_form_reaches_driver_input(self):
        from core.quote_engine.lead_bridge import flat_to_extra, FLAT_FIELDS
        from core.quote_engine.adapters import progressive_wiring as w
        self.assertIn("gender", FLAT_FIELDS)
        self.assertEqual(flat_to_extra({"gender": "female"})["_gender"], "F")
        self.assertNotIn("_gender", flat_to_extra({"gender": "other"}))
        req = {**REQ, "drivers": [{**REQ["drivers"][0], "gender": flat_to_extra({"gender": "female"})["_gender"]}]}
        self.assertEqual(w.to_driver_input(req)[0][0]["gender"], "F")


class LoginVerifyTests(SimpleTestCase):
    class LoginPage(FakePage):
        def __init__(self, text="", url="https://x/Login/", leave_on_click=False):
            super().__init__(text)
            self._url, self.leave = url, leave_on_click

        def url(self): return self._url

        def click(self, label):
            super().click(label)
            if self.leave and label == "Log In":
                self._url = "https://x/Home/"

    def test_success_leaves_login_page(self):
        p = self.LoginPage(leave_on_click=True)
        drv(p).login(lambda: "1")
        self.assertEqual(p.clicks, ["Log In"])

    def test_stuck_on_login_reports_portal_message_and_never_retries(self):
        p = self.LoginPage(text="Log In\nThe User ID or password is incorrect. Please try again.\nForgot password?")
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).login(lambda: "1")
        msg = str(cm.exception)
        self.assertIn("still on the login page", msg)
        self.assertIn("incorrect", msg)
        self.assertEqual(p.clicks, ["Log In"])  # one attempt only
        self.assertEqual(list(p.vals.values()), ["u", "p"])

    def test_stuck_without_message(self):
        p = self.LoginPage(text="Log In\nUser ID\nUser Password")
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).login(lambda: "1")
        self.assertIn("no message", str(cm.exception))

    def test_page_without_url_keeps_old_behaviour(self):
        drv(FakePage()).login(lambda: "1")


class LoginOtpTests(SimpleTestCase):
    OTP_TEXT = "Your login needs to be reauthenticated. A one-time passcode was sent to you via email.\nOne-time passcode\nContinue\nCancel\nResend one-time passcode"

    class OtpPage(FakePage):
        def __init__(self, accept=True, late=3):
            super().__init__("Log In\nUser ID")
            self._url, self.accept, self.late, self.looks, self.clicked_login = "https://x/Login/", accept, late, 0, False

        def url(self): return self._url

        def text(self):
            if self.clicked_login and "Continue" not in self.clicks:
                self.looks += 1
                if self.looks > self.late:  # the passcode page appears a few seconds after Log In
                    return LoginOtpTests.OTP_TEXT
            if "Continue" in self.clicks:
                return "Home" if self.accept else LoginOtpTests.OTP_TEXT + "\nThe passcode is incorrect."
            return self._text

        def click(self, label):
            super().click(label)
            if label == "Log In":
                self.clicked_login = True
            if label == "Continue" and self.accept:
                self._url = "https://x/Home/"

    def test_late_passcode_page_is_the_otp_step(self):
        p, asked = self.OtpPage(), []
        drv(p).login(lambda: asked.append(1) or "123456")
        self.assertEqual(asked, [1])
        self.assertEqual(p.vals["One-time passcode"], "123456")
        self.assertEqual(p.clicks, ["Log In", "Continue"])  # never Resend or Cancel
        self.assertNotIn("Resend one-time passcode", p.clicks)

    def test_rejected_code_stops_once_as_blocked(self):
        p = self.OtpPage(accept=False)
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).login(lambda: "000000")
        self.assertIn("login code was not accepted", str(cm.exception))
        self.assertIn("incorrect", str(cm.exception))
        self.assertEqual(p.clicks.count("Continue"), 1)

    def test_no_code_in_time_propagates(self):
        class NoCode(Exception): ...
        def otp(): raise NoCode()
        with self.assertRaises(NoCode):
            drv(self.OtpPage()).login(otp)


class LaunchOptionsTests(SimpleTestCase):
    """The browser must look like the agent's own Chrome: no automation flag, a real window, no made-up user agent."""

    def test_no_automation_flag_and_a_real_window(self):
        from core.quote_engine.adapters.playwright_page import launch_options

        headful = launch_options(headless=False, channel="chrome")
        self.assertEqual(headful["ignore_default_args"], ["--enable-automation"])
        self.assertTrue(headful["no_viewport"])          # the real window size, not a fixed viewport
        self.assertNotIn("viewport", headful)
        self.assertIn("--start-maximized", headful["args"])
        self.assertNotIn("user_agent", headful)          # Chrome's own user agent, never a typed-in one
        self.assertNotIn("--disable-blink-features=AutomationControlled", headful["args"])
        self.assertEqual(headful["locale"], "en-US")
        self.assertEqual(headful["timezone_id"], "America/New_York")

    def test_headless_keeps_a_viewport_for_the_server(self):
        from core.quote_engine.adapters.playwright_page import launch_options

        headless = launch_options(headless=True)
        self.assertEqual(headless["viewport"], {"width": 1366, "height": 768})
        self.assertNotIn("no_viewport", headless)

    def test_page_exposes_the_title(self):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        class Pg:
            def title(self): return "Access Denied"
        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page = Pg()
        self.assertEqual(pp.title(), "Access Denied")


class BrowserRefusalTests(SimpleTestCase):
    """The portal's edge check refuses the browser before the sign-in form. Nothing may be typed, and the reason must
    be the refusal itself, not a 20-second wait for a field that never appears."""

    class Portal(FakePage):
        def __init__(self, text="", title="", url="https://www.foragentsonly.com/", leave_on_login=False):
            super().__init__(text)
            self._title, self._url, self.leave = title, url, leave_on_login

        def title(self): return self._title

        def url(self): return self._url

        def click(self, label):
            super().click(label)
            if self.leave and label == "Log In":
                self._url = "https://www.foragentsonly.com/Home/"

    def test_refused_browser_stops_before_typing_anything(self):
        p = self.Portal(text="Access Denied\nYou don't have permission to access this server.\nReference #18.abc",
                        title="Access Denied")
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).login(lambda: "1")
        msg = str(cm.exception)
        self.assertIn("refused this browser", msg)
        self.assertIn("Access Denied", msg)
        self.assertIn("not a wrong password", msg)
        self.assertIn("Screenshot", msg)
        self.assertEqual(p.vals, {})    # nothing typed
        self.assertEqual(p.clicks, [])  # Log In never clicked, so the login was not spent

    def test_page_without_a_sign_in_form_stops_with_the_refusal(self):
        p = self.Portal(text="Loading", title="Progressive Agent Portal")
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).login(lambda: "1")
        self.assertIn("did not show its sign-in form", str(cm.exception))
        self.assertEqual(p.vals, {})

    def test_saved_session_skips_the_login_and_never_asks_for_a_code(self):
        p = self.Portal(text="Agent Home\nQuote\nPortfolio\nLog Out", title="Agent Home",
                        url="https://www.foragentsonly.com/Home/")
        asked = []
        drv(p).login(lambda: asked.append(1) or "1")
        self.assertEqual(asked, [])     # no code asked for
        self.assertEqual(p.vals, {})    # no password typed
        self.assertEqual(p.clicks, [])

    def test_sign_in_form_is_still_used_when_it_is_there(self):
        p = self.Portal(text="Sign In\nUser ID\nUser Password\nLog In", title="Sign In",
                        url="https://www.foragentsonly.com/Login/", leave_on_login=True)
        drv(p).login(lambda: "1")
        self.assertEqual(p.vals, {"User ID": "u", "User Password": "p"})
        self.assertEqual(p.clicks, ["Log In"])

    def test_a_challenge_page_mid_run_is_still_blocked(self):
        p = self.Portal(text="Please verify you are human", title="Verification")
        with self.assertRaises(PortalBlocked):
            drv(p).new_auto_quote("New York")


class AttachModeTests(SimpleTestCase):
    """The runner drives the Chrome window a person opened and signed in to. It never types a password there, and a
    tab on the wrong page stops with one plain sentence that does not turn the login off."""

    class Tab(FakePage):
        def __init__(self, text="", title="Agent Home", url="https://www.foragentsonly.com/Home/"):
            super().__init__(text)
            self._title, self._url = title, url

        def title(self): return self._title

        def url(self): return self._url

    def drv(self, page):
        return ProgressiveBrowserDriver(page, "u", "p", sleep=lambda s: None, attended=True)

    def test_signed_in_window_is_used_as_it_is(self):
        p = self.Tab(text="Agent Home\nStart a quote\nPortfolio\nLog Out")
        asked = []
        self.drv(p).login(lambda: asked.append(1) or "1")
        self.assertEqual(asked, [])
        self.assertEqual(p.vals, {})
        self.assertEqual(p.clicks, [])

    def test_a_tab_on_the_sign_in_page_asks_the_person_to_sign_in(self):
        p = self.Tab(text="Sign In\nUser ID\nUser Password\nLog In", title="Sign In",
                     url="https://www.foragentsonly.com/Login/")
        with self.assertRaises(PortalBlocked) as cm:
            self.drv(p).login(lambda: "1")
        msg = str(cm.exception)
        self.assertIn("not signed in", msg)
        self.assertIn("foragentsonly.com/Login", msg)   # the tab is named, so nobody has to guess which one it read
        self.assertIn("Nothing was typed here", msg)
        self.assertFalse(cm.exception.locks_login)   # the login is not turned off for this
        self.assertEqual(p.vals, {})
        self.assertEqual(p.clicks, [])

    def test_a_tab_that_is_not_on_the_quote_start_page_says_so(self):
        p = self.Tab(text="Portfolio\nTotal Premium: $1,234.00\nLog Out")
        with self.assertRaises(PortalBlocked) as cm:
            self.drv(p).new_auto_quote("New York")
        self.assertIn("not on the page where a new quote starts", str(cm.exception))
        self.assertFalse(cm.exception.locks_login)

    def test_the_quote_start_page_is_used(self):
        p = self.Tab(text="State\nSelect Product(s)\nLog Out")
        self.drv(p).new_auto_quote("New York")
        self.assertIn("Select Product(s)", p.clicks)
        self.assertIn("AUTO", p.clicks)


class HttpsOnlyTests(SimpleTestCase):
    """The portal's edge refuses a plain-HTTP request outright, so every navigation is https and a failure message
    names the scheme, which is what made the first diagnosis slow."""

    def test_an_http_address_is_upgraded_not_followed(self):
        from core.quote_engine.adapters.playwright_page import https_url

        self.assertEqual(https_url("http://www.foragentsonly.com/"), "https://www.foragentsonly.com/")
        self.assertEqual(https_url("HTTP://www.foragentsonly.com/"), "https://www.foragentsonly.com/")
        self.assertEqual(https_url("https://www.foragentsonly.com/"), "https://www.foragentsonly.com/")
        self.assertEqual(https_url("www.foragentsonly.com/"), "https://www.foragentsonly.com/")
        self.assertEqual(https_url(""), "")

    def test_goto_never_sends_a_plain_http_request(self):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        seen = []

        class Pg:
            def goto(self, url, wait_until=None): seen.append(url)

        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page = Pg()
        pp.goto("http://www.foragentsonly.com/")
        self.assertEqual(seen, ["https://www.foragentsonly.com/"])

    def test_a_failure_message_names_the_scheme_and_the_title(self):
        import tempfile
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        class Pg:
            url = "http://www.foragentsonly.com/"

            def title(self): return "Access Denied"

            def screenshot(self, path): open(path, "wb").write(b"x")

            def evaluate(self, js): return {}

        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.shots_dir, pp.wait_seconds, pp.action_ms = Pg(), tempfile.mkdtemp(), 1, 1000
        msg = pp._problem("Could not find 'User ID' on the page", "missing")
        self.assertIn("http://www.foragentsonly.com/", msg)
        self.assertIn("Access Denied", msg)


class SlowPageTests(SimpleTestCase):
    """A tab that is still rendering is not judged at once: the sign-in check waits for the page to settle."""

    class Slow(FakePage):
        def __init__(self):
            super().__init__("")
            self.looks = 0

        def title(self): return "Agent Home"

        def url(self): return "https://www.foragentsonly.com/Home/"

        def text(self):
            self.looks += 1
            return "Loading" if self.looks <= 3 else "Portfolio\nSelect Product(s)"

    def test_a_page_that_finishes_rendering_is_not_reported_as_signed_out(self):
        p = self.Slow()
        ProgressiveBrowserDriver(p, "u", "p", sleep=lambda s: None, attended=True).login(lambda: "1")
        self.assertEqual(p.vals, {})
        self.assertEqual(p.clicks, [])


class FrameTests(SimpleTestCase):
    """The portal puts the quote form in frames. Text, labels and clicks must work there, not only in the main document."""

    class Loc:
        def __init__(self, label, owner):
            self.label, self.owner = label, owner

        def count(self):
            # A document only "has" a control whose label is in its own text: that is how a real page behaves.
            return 1 if str(self.label).lower()[:12] in (self.owner._text or "").lower() else 0

        @property
        def first(self): return self

        def nth(self, i): return self

        def is_visible(self): return True

        def click(self, **kw): self.owner.clicks.append(self.label)

        def select_option(self, label=None, **kw): self.owner.selected.append((self.label, label))

        def input_value(self, **kw): return ""

        def inner_text(self, **kw): return ""

    class Doc:
        def __init__(self, text="", url=""):
            self._text, self.url, self.clicks, self.selected = text, url, [], []

        def inner_text(self, sel): return self._text

        def get_by_label(self, label, exact=False): return FrameTests.Loc(label, self)

        def get_by_role(self, *a, **k): return FrameTests.Loc(k.get("name", ""), self)

        def get_by_text(self, *a, **k): return FrameTests.Loc(str(a[0]), self)

    class Page:
        def __init__(self, main_text="", frame_text=""):
            self.main = FrameTests.Doc(main_text, "https://www.foragentsonly.com/Home/")
            self.frame = FrameTests.Doc(frame_text, "https://www.foragentsonly.com/Quote/Start")
            self.frames = [self.main, self.frame]

        def inner_text(self, sel): return self.main._text

        def get_by_label(self, label, exact=False): return FrameTests.Loc(label, self.main)

        def get_by_role(self, *a, **k): return FrameTests.Loc(k.get("name", ""), self.main)

        def get_by_text(self, *a, **k): return FrameTests.Loc(str(a[0]), self.main)

        def title(self): return "ForAgentsOnly"

        def url(self): return self.main.url

        def screenshot(self): return "/tmp/x.png"

    def page(self, main="", frame=""):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.shots_dir, pp.wait_seconds, pp.action_ms = self.Page(main, frame), None, 1, 1000
        return pp

    def test_text_covers_the_frames(self):
        pp = self.page(main="Hello, Ashraf A. Hanno", frame="State\nSelect Product(s)")
        self.assertIn("Select Product(s)", pp.text())
        self.assertIn("Hello, Ashraf", pp.text())

    def test_the_state_box_and_the_button_are_found_in_the_frame(self):
        pp = self.page(main="Hello, Ashraf A. Hanno", frame="State\nSelect Product(s)\nAUTO\nAdd Products to Quote\nPRODUCT(S) SELECTED: Auto\nFirst Name:")
        drv(pp).new_auto_quote("New York")           # no stop: the frame is read
        self.assertEqual(pp.page.frame.selected, [("State", "New York")])
        self.assertIn("Select Product(s)", pp.page.frame.clicks)
        self.assertIn("AUTO", pp.page.frame.clicks)
        self.assertEqual(pp.page.main.clicks, [])    # nothing was clicked in the wrong document

    def test_the_stop_names_what_was_read(self):
        pp = self.page(main="Hello, Ashraf A. Hanno", frame="SmartView Alerts")
        with self.assertRaises(PortalBlocked) as cm:
            drv(pp).new_auto_quote("New York")
        msg = str(cm.exception)
        self.assertIn("not on the page where a new quote starts", msg)
        self.assertIn("Read:", msg)
        self.assertIn("main (", msg)


class El:
    def __init__(self, name, page):
        self.name, self.page = name, page

    def select_option(self, label=None, value=None, timeout=None):
        self.page.selected.append((self.name, label or value))

    def click(self, timeout=None):
        self.page.clicked.append(self.name)


class ElementPage:
    """A page that reports the quote-start controls the way PlaywrightPage does: by element, not by text."""
    action_ms, wait_seconds = 1000, 1

    def __init__(self, start=False, navigate_works=True, seen=(), text=""):
        self.start, self.navigate_works, self.seen, self._text = start, navigate_works, list(seen), text
        self.gotos, self.selected, self.clicked = [], [], []

    def start_controls(self):
        on = self.start
        return {"state": El("state", self) if on else None, "product": El("product", self) if on else None,
                "seen": self.seen}

    def goto(self, url):
        self.gotos.append(url)
        if self.navigate_works:
            self.start = True

    def text(self): return self._text
    def select(self, label, option): self.selected.append((label, option))
    def click(self, label): self.clicked.append(label)
    def screenshot(self): return "/tmp/x.png"


class StartPageElementTests(SimpleTestCase):
    """The start page is recognised by its controls, and a tab elsewhere is navigated there instead of stopping."""

    def test_the_button_is_found_by_its_value_not_its_text(self):
        p = ElementPage(start=True)
        drv(p).new_auto_quote("New York")
        self.assertEqual(p.selected, [("state", "New York")])   # the State box itself, not a label lookup
        self.assertEqual(p.clicked, ["product", "AUTO", "Add Products to Quote"])
        self.assertEqual(p.gotos, ["https://www.foragentsonly.com/newbusiness/newquote/"])  # always from New Quote

    def test_a_tab_elsewhere_is_navigated_to_the_portal_and_the_run_continues(self):
        p = ElementPage(start=False, navigate_works=True)
        drv(p).new_auto_quote("New York")
        self.assertEqual(p.gotos, ["https://www.foragentsonly.com/newbusiness/newquote/"])
        self.assertIn("AUTO", p.clicked)
        self.assertEqual(p.selected, [("state", "New York")])

    def test_the_stop_names_the_check_that_failed_and_what_it_saw(self):
        p = ElementPage(start=False, navigate_works=False,
                        seen=['select#state "State"', 'input#btnAdd[type=submit] "Add to Quote"'])
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).new_auto_quote("New York")
        msg = str(cm.exception)
        self.assertIn("Element check:", msg)
        self.assertIn("State box", msg)
        self.assertIn("Controls seen:", msg)
        self.assertIn("select#state", msg)
        self.assertIn("https://www.foragentsonly.com/", msg)
        self.assertFalse(cm.exception.locks_login)


class ElementLookupTests(SimpleTestCase):
    """PlaywrightPage.start_controls asks each document separately, so a control inside a frame is found where it lives."""

    class Doc:
        def __init__(self, answer, url=""):
            self.answer, self.url = answer, url

        def evaluate(self, js):
            return self.answer

        def locator(self, sel):
            url = self.url

            class L:
                @property
                def first(self):
                    return ("loc", url, sel)
            return L()

        def inner_text(self, sel):
            return ""

    class Page:
        def __init__(self, docs): self.frames = docs

        def inner_text(self, sel): return ""

    def page(self, docs):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage
        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.shots_dir, pp.wait_seconds, pp.action_ms = self.Page(docs), None, 1, 1000
        return pp

    def test_the_controls_in_a_frame_are_reported_with_that_frame(self):
        main = self.Doc({"state": False, "product": False, "seen": ['button#go "Go"']}, "https://www.foragentsonly.com/Home/")
        frame = self.Doc({"state": True, "product": True, "seen": ['input#btnSel[type=submit] "Select Product(s)"']},
                         "https://www.foragentsonly.com/Quote/Start")
        found = self.page([main, frame]).start_controls()
        self.assertEqual(found["state"], ("loc", "https://www.foragentsonly.com/Quote/Start", '[data-regi-start="state"]'))
        self.assertEqual(found["product"][1], "https://www.foragentsonly.com/Quote/Start")
        self.assertEqual(found["seen"], ['button#go "Go"', 'input#btnSel[type=submit] "Select Product(s)"'])

    def test_a_document_that_cannot_be_read_is_skipped(self):
        class Broken:
            url = "about:blank"

            def evaluate(self, js): raise RuntimeError("frame is gone")
        ok = self.Doc({"state": True, "product": True, "seen": []}, "https://www.foragentsonly.com/Home/")
        found = self.page([Broken(), ok]).start_controls()
        self.assertIsNotNone(found["state"])
        self.assertIsNotNone(found["product"])


class WindowPage:
    """The portal home tab, plus the quote window a click opens. Only one of them is driven at a time."""
    action_ms, wait_seconds = 1000, 1

    def __init__(self, pages):
        self.pages, self.active, self.opened = pages, pages[0], 0

    def follow_new_page(self, seconds=0.0):
        if len(self.pages) > 1:
            self.active, self.opened = self.pages[-1], self.opened + 1
            return "https://www.foragentsonly.com/quote/"
        return ""

    def switch_to_page_with(self, words, seconds=0.0):
        for p in self.pages:
            if any(w in p.text().lower() for w in words):
                self.active = p
                return True
        return False

    def text(self): return self.active.text()
    def fill(self, label, value): self.active.fill(label, value)
    def read(self, label): return self.active.read(label)
    def select(self, label, option): self.active.select(label, option)
    def click(self, label): self.active.click(label)
    def pick_suggestion(self, text): self.active.suggestions.append(text)
    def screenshot(self): return "/tmp/x.png"
    def close(self): self.active.close()


class NewWindowTests(SimpleTestCase):
    """Progressive opens the quote in its own window: the runner must move to it before typing anything."""

    def test_the_driver_form_is_typed_in_the_quote_window_not_the_home_tab(self):
        home = FakePage(text="Hello, Ashraf A. Hanno\nNew Quote\nState")
        quote = FakePage(text="First Name:\nLast Name:\nDate of Birth:")
        w = WindowPage([home, quote])
        drv(w).enter_drivers([DRIVER], {})
        self.assertEqual(quote.vals[spec.NAMED_INSURED["first_name"]], "Test")
        self.assertEqual(home.vals, {})           # nothing typed into the home tab
        self.assertGreaterEqual(w.opened, 1)      # the quote window was followed

    def test_a_single_tab_keeps_working(self):
        only = FakePage(text="First Name:\nLast Name:")
        w = WindowPage([only])
        drv(w).enter_drivers([DRIVER], {})
        self.assertEqual(only.vals[spec.NAMED_INSURED["last_name"]], "Quoteqa")


class FollowWindowAdapterTests(SimpleTestCase):
    """The adapter records the tabs the portal opens and can pick the tab that shows the next step."""

    class Tab:
        def __init__(self, url, text):
            self.url, self._text, self.frames = url, text, []

        def inner_text(self, sel): return self._text
        def wait_for_load_state(self, *a, **k): return None

    class Ctx:
        def __init__(self, pages): self.pages, self.handler = pages, None
        def on(self, event, fn): self.handler = fn

    def page(self, tabs):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage
        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.attached, pp.action_ms, pp.wait_seconds = tabs[0], False, 1000, 1
        pp.portal_host, pp._new_pages = "foragentsonly.com", []
        pp._ctx = self.Ctx(tabs)
        return pp

    def test_a_new_tab_is_recorded_and_followed(self):
        home = self.Tab("https://www.foragentsonly.com/home/", "Home")
        pp = self.page([home])
        pp._watch_pages()
        quote = self.Tab("https://www.foragentsonly.com/quote/", "First Name:")
        pp._ctx.handler(quote)                    # the browser reports the new window
        self.assertEqual(pp.follow_new_page(), "https://www.foragentsonly.com/quote/")
        self.assertIs(pp.page, quote)

    def test_the_tab_showing_the_next_step_is_chosen(self):
        home = self.Tab("https://www.foragentsonly.com/home/", "Hello, Ashraf A. Hanno")
        quote = self.Tab("https://www.foragentsonly.com/quote/", "First Name:\nLast Name:")
        pp = self.page([home, quote])
        self.assertTrue(pp.switch_to_page_with(("first name",)))
        self.assertIs(pp.page, quote)
        self.assertFalse(pp.switch_to_page_with(("Point of Sale",)))

    def test_a_click_follows_the_window_it_opens(self):
        home = self.Tab("https://www.foragentsonly.com/home/", "Home")
        pp = self.page([home])
        quote = self.Tab("https://www.foragentsonly.com/quote/", "First Name:")
        pp._new_pages.append(quote)
        pp._act = lambda label, what, fn: None   # the click itself needs a browser; the follow does not
        pp.click("Add Products to Quote")
        self.assertIs(pp.page, quote)


class ProductTiles:
    """The Select Product(s) window: tiles to click, a red refusal line, and Add Products that may be refused."""
    action_ms, wait_seconds, quote_wait_seconds = 1000, 1, 0.2

    def __init__(self, takes_after=1, quote_opens=False, refusal="Please select a product(s) to continue"):
        self.picks, self.takes_after, self.quote_opens = 0, takes_after, quote_opens
        self._refusal, self.clicks, self.selected = refusal, [], []

    def start_controls(self):
        return {"state": El("state", self), "product": El("product", self), "seen": []}

    def pick_product(self, name):
        self.picks += 1
        return self.picks >= self.takes_after

    def product_state(self, name):
        took = self.picks >= self.takes_after
        return {"checked": took, "selected": False, "red": not took, "add": took}

    def find_control(self, words): return None
    def follow_new_page(self, seconds=0.0): return ""
    def switch_to_page_with(self, words, seconds=0.0): return self.quote_opens

    def text(self):
        return "First Name:" if self.quote_opens else self._refusal

    def click(self, label): self.clicks.append(label)
    def select(self, label, option): self.selected.append((label, option))
    def screenshot(self): return "/tmp/x.png"


class ProductModalTests(SimpleTestCase):
    """AUTO is picked on the tile itself, checked before Add Products, and a refusal stops the run with the page's line."""

    def test_the_tile_is_clicked_again_when_the_first_click_does_not_take(self):
        p = ProductTiles(takes_after=2)
        drv(p)._select_product("AUTO")
        self.assertEqual(p.picks, 2)              # the first click missed, the second registered

    def test_a_tile_that_never_registers_stops_the_run(self):
        p = ProductTiles(takes_after=99)
        with self.assertRaises(PortalBlocked) as cm:
            drv(p)._select_product("AUTO")
        self.assertIn("would not select in the Select Product(s) window", str(cm.exception))
        self.assertFalse(cm.exception.locks_login)

    def test_a_refused_add_products_stops_with_the_pages_own_line(self):
        p = ProductTiles(takes_after=1, quote_opens=False)
        with self.assertRaises(PortalBlocked) as cm:
            drv(p)._add_products()
        self.assertIn("Please select a product(s) to continue", str(cm.exception))

    def test_the_quote_opening_ends_the_step(self):
        p = ProductTiles(takes_after=1, quote_opens=True)
        drv(p)._add_products()                    # no stop: the quote page is there
        self.assertIn("First Name:", p.text())


class QuoteTabTests(SimpleTestCase):
    """After Add Products the quote opens in its own window. The home tab must never be mistaken for it."""

    class Tab:
        def __init__(self, url, text):
            self.url, self._text, self.frames = url, text, []

        def inner_text(self, sel): return self._text

    class Ctx:
        def __init__(self, pages): self.pages, self.handler = pages, None

        def on(self, event, fn): self.handler = fn

    def page(self, tabs):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage
        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.attached, pp.action_ms, pp.wait_seconds = tabs[0], False, 1000, 1
        pp.portal_host, pp._new_pages = "foragentsonly.com", []
        pp._ctx = self.Ctx(tabs)
        return pp

    def test_the_home_tab_never_wins_over_the_quote_tab(self):
        home = self.Tab("https://www.foragentsonly.com/Home/", "Named Insured\nDate of Birth\nStart a quote")
        quote = self.Tab("https://www.foragentsonly.com/Quote/Start", "First Name:\nLast Name:")
        pp = self.page([home, quote])
        self.assertTrue(pp.switch_to_page_with(("first name", "named insured"), 0.2))
        self.assertIs(pp.page, quote)

    def test_the_home_tab_alone_is_not_taken_for_the_quote(self):
        home = self.Tab("https://www.foragentsonly.com/Home/", "Named Insured\nDate of Birth")
        pp = self.page([home])
        self.assertFalse(pp.switch_to_page_with(("first name", "named insured"), 0.2))
        self.assertIs(pp.page, home)
        self.assertIn("foragentsonly.com/Home", pp.tabs_report())

    def test_the_quote_host_wins_over_another_tab(self):
        home = self.Tab("https://www.foragentsonly.com/newbusiness/newquote/", "PRODUCT(S) SELECTED: Auto")
        quote = self.Tab("https://quoting.foragentsonly.com/Quote/Index/?SessionIndex=2", "First Name:")
        pp = self.page([home, quote])
        self.assertTrue(pp.switch_to_page_with(("first name",), 0.2))
        self.assertIs(pp.page, quote)

    def test_a_wording_only_a_quote_shows_is_accepted(self):
        home = self.Tab("https://www.foragentsonly.com/Home/", "PRODUCT(S) SELECTED: Auto")
        pp = self.page([home])
        self.assertTrue(pp.switch_to_page_with(("first name", "product(s) selected"), 0.2))

    def test_a_tab_that_cannot_be_read_does_not_hide_the_one_that_can(self):
        class Broken:
            url = "about:blank"

            def inner_text(self, sel): raise RuntimeError("frame is gone")
        quote = self.Tab("https://www.foragentsonly.com/Quote/Start", "First Name:")
        pp = self.page([Broken(), quote])
        self.assertTrue(pp.switch_to_page_with(("first name",), 0.2))
        self.assertIs(pp.page, quote)


class DriversPageGuardTests(SimpleTestCase):
    """enter_drivers re-resolves the quote window and refuses to type into anything else."""

    class Home:
        action_ms, wait_seconds = 1000, 1

        def __init__(self): self.clicks = []

        def text(self): return "Hello, Ashraf A. Hanno\nNew Quote"
        def url(self): return "https://www.foragentsonly.com/home/"
        def tabs_report(self): return "https://www.foragentsonly.com/home/"
        def switch_to_page_with(self, words, seconds=0.0): return False
        def follow_new_page(self, seconds=0.0): return ""
        def fill(self, label, value): self.clicks.append(label)
        def select(self, label, option): self.clicks.append(label)
        def read(self, label): return ""
        def click(self, label): self.clicks.append(label)
        def screenshot(self): return "/tmp/x.png"

    def test_it_stops_instead_of_typing_into_the_home_tab(self):
        p = self.Home()
        with self.assertRaises(PortalBlocked) as cm:
            drv(p).enter_drivers([DRIVER], {})
        self.assertIn("quote window is not open", str(cm.exception))
        self.assertIn("Open tabs:", str(cm.exception))
        self.assertEqual(p.clicks, [])            # nothing was typed anywhere


class TileDiagnosticsTests(SimpleTestCase):
    """A failed AUTO selection stops with six short lines about the tile. Diagnostics only: the click path is the same."""

    class Page:
        action_ms, wait_seconds = 1000, 1

        def __init__(self):
            self.picks, self.arms = 0, 0

        def pick_product(self, name):
            self.picks += 1
            return True

        def product_state(self, name):
            return {"checked": False, "selected": False, "red": True, "add": False, "info": "div [product-tile]"}

        def diag_arm(self, name):
            self.arms += 1
            return {"found": True}

        def diag_read(self, name):
            return {"found": True, "box": "412,533 120x60", "centre": [472, 563],
                    "at_point": "div#modalOverlay.modal-backdrop (NOT the tile)",
                    "html": '<div class="product-tile" id="tile-auto"><span>AUTO</span></div>',
                    "input": "type=checkbox name=products id=autoTile checked=false",
                    "hit": "div#modalOverlay"}

        def diag_dump(self, name, lines):
            return "C:\\Users\\ashraf\\AppData\\Roaming\\regi-runner\\dump\\auto-tile-1790000000.html"

        def text(self): return ""
        def screenshot(self): return "/tmp/x.png"

    def test_the_stop_is_six_lines_about_the_tile(self):
        p = self.Page()
        with self.assertRaises(PortalBlocked) as cm:
            drv(p)._select_product("AUTO")
        msg = str(cm.exception)
        lines = msg.splitlines()
        self.assertLessEqual(len(lines), 6)
        self.assertEqual(p.picks, 2)                     # the click path is unchanged: two tries
        self.assertEqual(p.arms, 2)                      # armed before each try, and it clicked nothing itself
        self.assertIn("tile box 412,533 120x60; click used 472,563", lines[1])
        self.assertIn("at that point: div#modalOverlay.modal-backdrop (NOT the tile)", lines[2])
        self.assertIn('tile html: <div class="product-tile"', lines[3])
        self.assertIn("input: type=checkbox name=products id=autoTile checked=false", lines[4])
        self.assertIn("click reached: div#modalOverlay", lines[5])
        self.assertIn("auto-tile-1790000000.html", lines[5])


class SelectOptionTests(SimpleTestCase):
    """A dropdown is chosen, never typed into: by label, then by value, then a case-insensitive match."""

    class El:
        def __init__(self, opts, fail_label=True):
            self.opts, self.fail_label, self.chosen = opts, fail_label, None

        def select_option(self, label=None, value=None, timeout=None):
            if label is not None and self.fail_label:
                raise Exception("no option with that label")
            self.chosen = label if label is not None else value

        def evaluate(self, js):
            if "selectedIndex" in js:
                return "Male"
            if "tagName" in js:
                return True
            return self.opts

        def input_value(self, timeout=None): return ""

    def page(self, el):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage
        pp = PlaywrightPage.__new__(PlaywrightPage)
        pp.page, pp.shots_dir, pp.wait_seconds, pp.action_ms = None, None, 1, 1000
        pp._loc = lambda label: el
        return pp

    def test_a_dropdown_is_chosen_by_a_case_insensitive_match(self):
        el = self.El([{"label": "Male", "value": "M"}, {"label": "Female", "value": "F"}])
        self.page(el).select("Gender:", "male")
        self.assertEqual(el.chosen, "M")          # matched "Male", then chose it by its own value

    def test_a_dropdown_answers_with_the_option_it_shows(self):
        el = self.El([{"label": "Male", "value": "M"}])
        self.assertEqual(self.page(el).read("Gender:"), "Male")   # not the code "M"

    def test_a_value_with_no_option_stops_with_the_options_listed(self):
        el = self.El([{"label": "Male", "value": "M"}, {"label": "Female", "value": "F"}])
        with self.assertRaises(LookupError) as cm:
            self.page(el).select("Gender:", "Unknown")
        msg = str(cm.exception)
        self.assertIn("offers no option matching 'Unknown'", msg)
        self.assertIn("Male, Female", msg)


class GenderFallbackTests(SimpleTestCase):
    """Gender comes from the customer record; when it is missing, Male is used and the run says so."""

    def test_a_missing_gender_stops_and_names_the_field_and_the_options(self):
        d = dict(DRIVER)
        d.pop("gender", None)
        p = FakePage(gender_options=["Male", "Female"])
        driver = drv(p)
        with self.assertRaises(PortalQuestion) as cm:
            driver.enter_drivers([d], {})
        msg = str(cm.exception)
        self.assertIn("Gender", msg)
        self.assertIn("Male, Female", msg)          # the options the page itself offers
        self.assertNotIn(spec.NAMED_INSURED["gender"], p.vals)  # nothing was chosen for him
        self.assertFalse(any("used Male" in n for n in driver.notes))

    def test_a_gender_given_for_one_run_is_used_and_noted_as_his(self):
        d = dict(DRIVER)
        d.pop("gender", None)
        p = FakePage(gender_options=["Male", "Female"])
        driver = drv(p)
        driver.enter_drivers([d], {"gender": "female"})
        self.assertEqual(p.vals[spec.NAMED_INSURED["gender"]], "Female")
        self.assertTrue(any("given" in n and "Female" in n for n in driver.notes))

    def test_the_records_gender_is_used_when_it_has_one(self):
        d = dict(DRIVER, gender="F")
        p = FakePage()
        driver = drv(p)
        driver.enter_drivers([d], {})
        self.assertEqual(p.vals[spec.NAMED_INSURED["gender"]], "Female")
        self.assertEqual(driver.notes, [])
