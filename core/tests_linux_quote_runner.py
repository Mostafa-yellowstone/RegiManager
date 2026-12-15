"""Linux quote server. Every carrier call is a fake page. Nothing here opens Progressive or Chromium."""
import json
import os
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase

from core.quote_engine.adapters import progressive_portal_spec as spec
from core.quote_engine.adapters.progressive import PortalQuestion, run_progressive
from core.quote_engine.adapters.progressive_driver import PortalBlocked, ProgressiveBrowserDriver
from core.quote_engine.carriers import QuoteResult
from core.quote_engine.otp import OtpNotFound
from core.tests_progressive_driver import DRIVER, VEH, FakePage


SECRET = "s3cret-value"


class LoginPage:
    def __init__(self, text="User ID\nUser Password", title="", counts=None):
        self._text, self._title = text, title
        self._url = "https://www.foragentsonly.com/login"
        self.counts = counts or {}
        self.fills, self.exact, self.clicks = [], [], []
        self.shots = 0
        self.closed = False
        self.server_mode = True

    def text(self):
        return self._text

    def title(self):
        return self._title

    def url(self):
        return self._url

    def count_visible(self, selector):
        return self.counts.get(selector, 1)

    def count_exact(self, name):
        return self.counts.get(name, 1)

    def fill_selector(self, selector, value):
        self.fills.append(selector)

    def click_exact(self, name):
        self.exact.append(name)

    def fill(self, *args):
        self.fills.append(args)

    def click(self, label):
        self.clicks.append(label)

    def screenshot(self):
        self.shots += 1
        return "/tmp/secret.png"

    def close(self):
        self.closed = True


def server_driver(page, password=SECRET):
    return ProgressiveBrowserDriver(page, "agent1", password, sleep=lambda s: None, server_mode=True)


class LinuxLaunchTests(SimpleTestCase):
    def test_linux_options_keep_the_sandbox_and_the_automation_flag(self):
        from core.quote_engine.adapters.playwright_page import launch_options, linux_launch_options

        linux = linux_launch_options(headless=True)
        self.assertNotIn("ignore_default_args", linux)
        self.assertNotIn("user_agent", linux)
        self.assertNotIn("channel", linux)
        self.assertNotIn("--no-sandbox", linux["args"])
        self.assertNotIn("--disable-blink-features=AutomationControlled", linux["args"])
        windows = launch_options(headless=False, channel="chrome")
        self.assertEqual(windows["ignore_default_args"], ["--enable-automation"])
        self.assertEqual(windows["channel"], "chrome")

    def test_server_mode_refuses_to_attach_and_writes_no_screenshot(self):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        with self.assertRaises(ValueError):
            PlaywrightPage(server_mode=True, cdp_url="http://127.0.0.1:9222")
        page = PlaywrightPage.__new__(PlaywrightPage)
        page.server_mode = True
        page.shots_dir = "/tmp/shots"
        self.assertEqual(page.screenshot(), "")
        self.assertEqual(page.diag_dump("AUTO", ["tile"]), "")

    def test_open_linux_browser_launches_chromium_and_does_not_rotate(self):
        from quote_runner.regi_runner import open_linux_browser

        with patch("quote_runner.regi_runner.rotate_refused_profile") as rotate, \
                patch("core.quote_engine.adapters.playwright_page.PlaywrightPage") as page_cls:
            page = page_cls.return_value
            opened = open_linux_browser(
                {"progressive_profile_dir": "/var/lib/regi/progressive-profile", "headless": True},
                "https://www.foragentsonly.com/login")
            rotate.assert_not_called()
            self.assertIs(opened, page)
            kwargs = page_cls.call_args.kwargs
            self.assertTrue(kwargs["server_mode"])
            self.assertIsNone(kwargs["shots_dir"])
            self.assertIsNone(kwargs["channel"])
            self.assertNotIn("cdp_url", kwargs)
            self.assertEqual(page_cls.call_args.args[0], "/var/lib/regi/progressive-profile")
            page.goto.assert_called_once_with("https://www.foragentsonly.com/login")

    def test_a_failed_navigation_closes_the_browser(self):
        from quote_runner.regi_runner import open_linux_browser

        with patch("core.quote_engine.adapters.playwright_page.PlaywrightPage") as page_cls:
            page = page_cls.return_value
            page.goto.side_effect = OSError("nav")
            with self.assertRaises(OSError):
                open_linux_browser({"progressive_profile_dir": "/var/lib/regi/progressive-profile"}, "https://www.foragentsonly.com/")
            page.close.assert_called_once()

    def test_gmail_profile_is_refused(self):
        from quote_runner.regi_runner import RunnerStop, open_linux_browser

        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {"GMAIL_PROFILE_DIR": folder}), \
                patch("core.quote_engine.adapters.playwright_page.PlaywrightPage") as page_cls:
            with self.assertRaises(RunnerStop):
                open_linux_browser({"progressive_profile_dir": folder}, "https://www.foragentsonly.com/")
            page_cls.assert_not_called()


class CredentialTests(SimpleTestCase):
    def _write(self, folder, username="agent1", password=SECRET, token=None):
        from cryptography.fernet import Fernet
        key = Fernet.generate_key()
        blob = token if token is not None else Fernet(key).encrypt(
            json.dumps({"username": username, "password": password}).encode())
        with open(os.path.join(folder, "progressive_key"), "wb") as fh:
            fh.write(key)
        with open(os.path.join(folder, "progressive_data"), "wb") as fh:
            fh.write(blob)

    def test_decrypts_username_and_password(self):
        from quote_runner.regi_runner import load_progressive_credentials

        with tempfile.TemporaryDirectory() as folder:
            self._write(folder, username="Agent1")
            got = load_progressive_credentials(folder)
        self.assertEqual(got["username"], "Agent1")
        self.assertEqual(got["password"], SECRET)

    def test_a_bad_file_says_nothing_about_the_secret(self):
        from quote_runner.regi_runner import RunnerStop, load_progressive_credentials

        with tempfile.TemporaryDirectory() as folder:
            self._write(folder, token=b"not-the-ciphertext")
            with self.assertRaises(RunnerStop) as cm:
                load_progressive_credentials(folder)
        self.assertEqual(str(cm.exception), "The saved login could not be read.")
        self.assertNotIn(SECRET, str(cm.exception))
        self.assertNotIn("not-the-ciphertext", str(cm.exception))

    def test_missing_directory_does_not_open_a_portal(self):
        from quote_runner.regi_runner import RunnerStop, load_progressive_credentials

        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": ""}, clear=False):
            with self.assertRaises(RunnerStop) as cm:
                load_progressive_credentials("")
        self.assertIn("not available", str(cm.exception))


class Client:
    def __init__(self, ctl=None):
        self.events, self.results = [], []
        self.ctl = ctl or {"cancel": False, "spend_approved": False, "otp_code": "", "overrides": {}}
        self.n = 0

    def control(self, jid):
        self.n += 1
        if isinstance(self.ctl, list):
            return self.ctl.pop(0)
        return dict(self.ctl)

    def event(self, jid, status, message="", steps_done=None, question=None):
        self.events.append((status, message))

    def result(self, jid, results):
        self.results.append(results)


def job(**over):
    base = {"id": 7, "carrier": "progressive", "username": "agent1", "organization_id": 4,
            "portal_url": "https://www.foragentsonly.com/login", "request": {
                "line_of_business": "auto", "drivers": [{"first_name": "Ann", "last_name": "Lee",
                "date_of_birth": "1985-04-02", "gender": "F"}],
                "vehicles": [{"vin": "1HGCM82633A004352", "ownership": "owned", "coverage": "liability"}],
            "coverage": {"bi_pd": "25/50/25", "med_pay": 5000, "obel": 25000, "snapshot": "Do Not Participate"}}}
    base.update(over)
    return base


class LinuxJobTests(SimpleTestCase):
    def test_username_mismatch_does_not_open_the_portal(self):
        from quote_runner.regi_runner import run_linux_job

        opened = []
        client = Client()
        state = run_linux_job(client, job(username="other-user"), organization_id=4,
                              page_factory=lambda: opened.append(1),
                              creds={"username": "agent1", "password": SECRET}, sleep=lambda s: None)
        self.assertEqual(state, "failed")
        self.assertEqual(opened, [])
        self.assertIn("does not match", client.events[-1][1])
        self.assertNotIn(SECRET, json.dumps(client.events))
        self.assertNotIn("agent1", client.events[-1][1])

    def test_organization_mismatch_and_wrong_carrier_stay_closed(self):
        from quote_runner.regi_runner import run_linux_job

        opened = []
        creds = {"username": "agent1", "password": SECRET}
        client = Client()
        self.assertEqual(run_linux_job(client, job(), organization_id=9, page_factory=lambda: opened.append(1),
                                       creds=creds, sleep=lambda s: None), "failed")
        self.assertIn("different organization", client.events[-1][1])
        client = Client()
        self.assertEqual(run_linux_job(client, job(carrier="other"), organization_id=4,
                                       page_factory=lambda: opened.append(1), creds=creds, sleep=lambda s: None), "failed")
        self.assertEqual(opened, [])
        self.assertNotIn(SECRET, json.dumps(client.events))

    def test_a_matching_login_opens_one_browser_and_closes_it(self):
        from quote_runner.regi_runner import run_linux_job

        page = LoginPage(text="please complete the captcha")
        client = Client()
        state = run_linux_job(client, job(), organization_id=4, page_factory=lambda: page,
                              creds={"username": "Agent1", "password": SECRET}, sleep=lambda s: None)
        self.assertEqual(state, "blocked")
        self.assertTrue(page.closed)
        self.assertEqual(page.fills, [])
        self.assertNotIn(SECRET, json.dumps(client.events))

    def test_server_mode_does_not_rotate_a_refused_profile(self):
        from quote_runner.plugins import CarrierPlugin, ChallengeDetected, register
        from quote_runner.regi_runner import refused_marker, run_job

        def run(page, req, username, password, otp, answers, spend, ask=None):
            raise ChallengeDetected("captcha", safe=True, rotate=True, locks_login=False)

        register(CarrierPlugin("linux-rotate", "Rotate", "https://x", lambda r: (r, None), run))
        page = LoginPage()
        with tempfile.TemporaryDirectory() as folder:
            profile = os.path.join(folder, "profile")
            os.makedirs(profile)
            run_job(Client(), {"id": 1, "carrier": "linux-rotate", "username": "u", "request": {}},
                    lambda: page, SECRET, sleep=lambda s: None, profile_dir=profile, server=True)
            self.assertFalse(os.path.exists(refused_marker(profile)))
            run_job(Client(), {"id": 2, "carrier": "linux-rotate", "username": "u", "request": {}},
                    lambda: page, SECRET, sleep=lambda s: None, profile_dir=profile, server=False)
            self.assertFalse(os.path.exists(refused_marker(profile)))
        self.assertTrue(page.closed)

    def test_portal_error_text_loses_the_password_before_it_is_sent(self):
        from quote_runner.plugins import CarrierPlugin, ChallengeDetected, register
        from quote_runner.regi_runner import run_job

        def run(page, req, username, password, otp, answers, spend, ask=None):
            raise ChallengeDetected(f"portal echoed {SECRET}", safe=True, locks_login=False)

        register(CarrierPlugin("linux-secret", "Secret", "https://x", lambda r: (r, None), run))
        client = Client()
        run_job(client, {"id": 3, "carrier": "linux-secret", "username": "u", "request": {}},
                lambda: LoginPage(), SECRET, sleep=lambda s: None, server=True)
        self.assertNotIn(SECRET, json.dumps(client.events))


class ServerLoginTests(SimpleTestCase):
    def test_ambiguous_username_types_nothing(self):
        page = LoginPage(counts={ProgressiveBrowserDriver.USER_BOX: 2})
        with self.assertRaises(PortalBlocked) as cm:
            server_driver(page).login(lambda: "111111")
        self.assertIn("username field", str(cm.exception))
        self.assertEqual(page.fills, [])
        self.assertEqual(page.exact, [])

    def test_otp_is_waited_for_once_and_cancel_types_nothing_more(self):
        page = LoginPage()

        def click_exact(name):
            page.exact.append(name)
            page._text = "Enter the one-time passcode"

        page.click_exact = click_exact

        def click(label):
            page.clicks.append(label)
            if label == "Continue":
                page._text = "Log out\nPortfolio"

        page.click = click
        seen = []
        server_driver(page).login(lambda: seen.append("246810") or "246810")
        self.assertEqual(seen, ["246810"])
        self.assertEqual(page.exact, ["Log In"])
        self.assertEqual(page.clicks, ["Continue"])

        page = LoginPage()
        page.click_exact = lambda name: (page.exact.append(name), setattr(page, "_text", "one-time passcode"))
        with self.assertRaises(OtpNotFound):
            server_driver(page).login(lambda: (_ for _ in ()).throw(OtpNotFound("Cancelled.")))
        self.assertEqual(page.exact, ["Log In"])
        self.assertEqual(page.clicks, [])

    def test_signed_in_requires_a_positive_marker(self):
        page = LoginPage()

        def click_exact(name):
            page.exact.append(name)
            page._text = "Portfolio\nLog out"
            page._url = "https://www.foragentsonly.com/home"

        page.click_exact = click_exact
        server_driver(page).login(lambda: "000000")
        self.assertEqual(page.exact, ["Log In"])
        self.assertEqual(page.shots, 0)

        page = LoginPage()

        def click_exact_url(name):
            page.exact.append(name)
            page._text = "Welcome"
            page._url = "https://www.foragentsonly.com/home"

        page.click_exact = click_exact_url
        with self.assertRaises(PortalBlocked) as cm:
            server_driver(page).login(lambda: "000000")
        self.assertIn("did not go through", str(cm.exception))
        self.assertEqual(page.exact, ["Log In"])
        self.assertEqual(page.shots, 0)
        self.assertNotIn("Screenshot", str(cm.exception))

    def test_portal_refusal_and_a_rejected_password_stop_once(self):
        page = LoginPage(text="please complete the captcha")
        with self.assertRaises(PortalBlocked):
            server_driver(page).login(lambda: "000000")
        self.assertEqual(page.fills, [])

        page = LoginPage(text="", title="Access Denied")
        with self.assertRaises(PortalBlocked) as cm:
            server_driver(page).login(lambda: "000000")
        self.assertFalse(cm.exception.rotate)
        self.assertEqual(page.shots, 0)
        self.assertNotIn("Screenshot", str(cm.exception))

        page = LoginPage()

        def click_exact(name):
            page.exact.append(name)
            page._text = "The user ID or password is incorrect"

        page.click_exact = click_exact
        with self.assertRaises(PortalBlocked) as cm:
            server_driver(page, password=SECRET).login(lambda: "000000")
        self.assertIn("not typed again", str(cm.exception))
        self.assertEqual(page.exact, ["Log In"])
        self.assertEqual(page.fills, [ProgressiveBrowserDriver.USER_BOX, ProgressiveBrowserDriver.PASS_BOX])
        self.assertNotIn(SECRET, str(cm.exception))


FACTS = {
    "disclosure_accepted": True,
    "vehicle_use": "personal",
    "annual_miles": 8000,
    "marital_status": "married",
    "license_status": "Suspended",
    "years_licensed": "1 year",
    "prior_insurance": "No",
    "prior_limits": "50/100",
    "prior_years": "Less than 1 year",
    "household_residents": "4",
    "previous_claims": "2",
    "additional_risks": "none",
}


class FactTests(SimpleTestCase):
    def test_missing_gender_disclosure_mileage_and_risks_do_not_invent_answers(self):
        page = FakePage()
        driver = server_driver(page)
        with self.assertRaises(PortalQuestion) as cm:
            driver.enter_drivers([{**DRIVER, "gender": ""}], {})
        self.assertIn("gender", str(cm.exception).lower())
        self.assertNotIn("Male", page.vals.values())

        page = FakePage()
        with self.assertRaises(PortalQuestion) as cm:
            server_driver(page).enter_drivers([DRIVER], {})
        self.assertIn("disclosure", str(cm.exception).lower())
        self.assertNotIn(spec.NAMED_INSURED["disclosure"], page.vals)

        page = FakePage()
        with self.assertRaises(PortalQuestion) as cm:
            server_driver(page).enter_vehicles([VEH], {"vehicle_use": "personal"})
        self.assertIn("mileage", str(cm.exception).lower())
        self.assertNotIn("10,000 - 11,999", page.vals.values())
        self.assertNotIn("Less than 1 month", page.vals.values())

        page = FakePage()
        missing = dict(FACTS)
        missing.pop("additional_risks")
        with self.assertRaises(PortalQuestion) as cm:
            server_driver(page).enter_vehicles([VEH], missing)
        self.assertIn("Additional risks", str(cm.exception))
        self.assertNotIn(spec.NO_ADDITIONAL_RISKS, page.clicks)

    def test_verified_facts_are_the_ones_typed(self):
        page = FakePage()
        server_driver(page).enter_drivers([DRIVER], FACTS)
        self.assertEqual(page.vals[spec.NAMED_INSURED["disclosure"]], "Yes")
        self.assertNotIn(spec.NAMED_INSURED["moved"], page.vals)
        page = FakePage()
        server_driver(page).enter_vehicles([VEH], FACTS)
        self.assertEqual(page.vals[spec.VEHICLE["miles"]], spec.miles_band(8000))
        self.assertEqual(page.vals[spec.HOUSEHOLD["marital"]], "Married")
        self.assertEqual(page.vals[spec.HOUSEHOLD["license_status"]], "Suspended")
        self.assertEqual(page.vals[spec.ADDITIONAL["prior"]], "No")
        self.assertEqual(page.vals[spec.ADDITIONAL["prior_bi"]], "50/100")
        self.assertEqual(page.vals[spec.ADDITIONAL["residents"]], "4")
        self.assertIn(spec.NO_ADDITIONAL_RISKS, page.clicks)
        self.assertNotIn("State Minimum Limits", page.vals.values())
        self.assertNotIn("Yes, currently insured", page.vals.values())


class QuoteResultTests(SimpleTestCase):
    def _req(self):
        return {"line_of_business": "auto", "drivers": [{}], "vehicles": [{"ownership": "owned", "coverage": "liability"}],
                "garaging_address": {"state": "NY"},
                "coverage": {"bi_pd": "50/100/50", "med_pay": 10000, "obel": 25000, "snapshot": "Do Not Participate"}}

    def _driver(self, rate=None):
        class Rec:
            def __init__(self):
                self.calls, self.answers = [], None
            def login(self, otp): self.calls.append("login")
            def new_auto_quote(self, state): self.calls.append("new")
            def enter_drivers(self, drivers, answers): self.calls.append("drivers"); self.answers = answers
            def enter_vehicles(self, vehicles, answers): self.calls.append("vehicles"); self.answers = answers
            def set_coverage(self, coverage): self.calls.append("coverage")
            def read_indicative(self): return 412.0
            def go_to_point_of_sale(self): self.calls.append("pos")
            def read_rate(self):
                return rate or {"premium_term": 480.0, "premium_monthly": 80.0, "term_months": 6, "ref": "Q1", "alerts": []}
            def screenshot(self): return ""
            def close(self): self.calls.append("close")
        return Rec()

    def test_indicative_premium_does_not_spend_and_strict_facts_are_not_invented(self):
        driver = self._driver()
        result = run_progressive(self._req(), driver, lambda: "1", False, answers={}, strict_facts=True)
        missing = self._driver()
        bare = self._req()
        bare.pop("coverage")
        stopped = run_progressive(bare, missing, lambda: "1", False, strict_facts=True)
        self.assertEqual(stopped.status, "needs_input")
        self.assertEqual(missing.calls, ["close"])
        self.assertEqual(result.status, "needs_approval")
        self.assertEqual(result.premium_term, 412.0)
        self.assertNotIn("pos", driver.calls)
        self.assertNotIn("annual_miles", driver.answers)
        self.assertNotIn("marital_status", driver.answers)

    def test_spend_approval_reads_the_final_rate_and_does_not_bind(self):
        driver = self._driver()
        result = run_progressive(self._req(), driver, lambda: "1", True, answers=FACTS, strict_facts=True)
        self.assertEqual(result.status, "quoted")
        self.assertEqual((result.premium_term, result.quote_ref), (480.0, "Q1"))
        self.assertIn("pos", driver.calls)
        self.assertFalse(hasattr(driver, "bind"))

    def test_runner_submits_the_indicative_flag_and_the_final_quote(self):
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        def indicative(page, req, username, password, otp, answers, spend, ask=None):
            self.assertFalse(spend)
            return QuoteResult("Progressive", "needs_approval", premium_term=412.0, extra={"indicative": True})

        register(CarrierPlugin("linux-indicative", "Progressive", "https://x", lambda r: (r, None), indicative))
        client = Client()
        page = LoginPage()
        state = run_job(client, {"id": 8, "carrier": "linux-indicative", "username": "u", "request": {}},
                        lambda: page, SECRET, sleep=lambda s: None, server=True)
        self.assertEqual(state, "needs_approval")
        self.assertEqual(client.results[0][0]["premium_term"], 412.0)
        self.assertTrue(client.results[0][0]["indicative"])
        self.assertEqual(client.results[0][0]["status"], "needs_approval")
        self.assertTrue(page.closed)

        def final(page, req, username, password, otp, answers, spend, ask=None):
            self.assertTrue(spend)
            return QuoteResult("Progressive", "quoted", premium_term=480.0, premium_monthly=80.0,
                               term_months=6, quote_ref="Q1")

        register(CarrierPlugin("linux-final", "Progressive", "https://x", lambda r: (r, None), final))
        client = Client({"cancel": False, "spend_approved": True, "otp_code": "", "overrides": {}})
        page = LoginPage()
        state = run_job(client, {"id": 9, "carrier": "linux-final", "username": "u", "request": {}},
                        lambda: page, SECRET, sleep=lambda s: None, server=True)
        self.assertEqual(state, "quoted")
        sent = client.results[0][0]
        self.assertEqual((sent["status"], sent["premium_term"], sent["quote_ref"]), ("quoted", 480.0, "Q1"))
        self.assertTrue(page.closed)

    def test_otp_wait_notifies_and_cancel_submits_no_code(self):
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        codes = []

        def run(page, req, username, password, otp, answers, spend, ask=None):
            try:
                codes.append(otp())
            except OtpNotFound:
                return QuoteResult("Progressive", "needs_input", detail="Cancelled.")
            return QuoteResult("Progressive", "quoted", premium_term=1)

        register(CarrierPlugin("linux-otp", "Progressive", "https://x", lambda r: (r, None), run))
        waiting = {"cancel": False, "spend_approved": False, "otp_code": "", "overrides": {}}
        ready = {"cancel": False, "spend_approved": False, "otp_code": "654321", "overrides": {}}
        client = Client([waiting, waiting, ready])
        state = run_job(client, {"id": 10, "carrier": "linux-otp", "username": "u", "request": {}},
                        lambda: LoginPage(), SECRET, sleep=lambda s: None)
        self.assertEqual(state, "quoted")
        self.assertIn("waiting_otp", [status for status, _ in client.events])
        self.assertEqual(codes, ["654321"])

        client = Client([waiting, waiting, {"cancel": True, "spend_approved": False, "otp_code": "", "overrides": {}}])
        state = run_job(client, {"id": 11, "carrier": "linux-otp", "username": "u", "request": {}},
                        lambda: LoginPage(), SECRET, sleep=lambda s: None)
        self.assertEqual(state, "needs_input")
        self.assertEqual(codes, ["654321"])
        self.assertEqual(client.results[-1][0]["detail"], "Cancelled.")

    def test_spend_approval_resumes_the_open_session(self):
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        seen = []

        def run(page, req, username, password, otp, answers, spend, ask=None, await_spend=None):
            seen.append(spend)
            self.assertTrue(await_spend())
            return QuoteResult("Progressive", "quoted", premium_term=480.0, term_months=6, quote_ref="Q1")

        register(CarrierPlugin("linux-spend", "Progressive", "https://x", lambda r: (r, None), run))
        waiting = {"cancel": False, "spend_approved": False, "otp_code": "", "overrides": {}}
        approved = {"cancel": False, "spend_approved": True, "otp_code": "", "overrides": {}}
        client = Client([dict(waiting), dict(waiting), approved])
        state = run_job(client, {"id": 12, "carrier": "linux-spend", "username": "u", "request": {}},
                        lambda: LoginPage(), SECRET, sleep=lambda s: None)
        self.assertEqual(seen, [False])
        self.assertEqual(state, "quoted")
        self.assertIn("needs_approval", [status for status, _ in client.events])
        self.assertEqual(client.results[0][0]["premium_term"], 480.0)
        self.assertEqual(client.results[0][0]["term_months"], 6)
        self.assertFalse(client.results[0][0]["indicative"])

    def test_same_session_spend_approval_reaches_the_final_rate(self):
        from core.quote_engine.adapters.progressive import run_progressive

        req = {"line_of_business": "auto", "garaging_address": {"state": "NY"},
               "drivers": [{"first_name": "Ann"}],
               "vehicles": [{"vin": "1", "ownership": "owned", "coverage": "liability"}],
               "coverage": {"bi_pd": "25/50/25", "med_pay": 5000, "obel": 25000, "snapshot": "Do Not Participate"}}

        class Fake:
            def __init__(self):
                self.calls = []

            def login(self, otp):
                self.calls.append("login")
                otp()

            def new_auto_quote(self, state):
                self.calls.append("new")

            def enter_drivers(self, d, a):
                self.calls.append("drivers")

            def enter_vehicles(self, v, a):
                self.calls.append("vehicles")

            def set_coverage(self, c):
                self.calls.append("cov")

            def read_indicative(self):
                self.calls.append("indicative")
                return {"premium_term": "100.00", "term_months": 6}

            def go_to_point_of_sale(self):
                self.calls.append("pos")

            def read_rate(self):
                self.calls.append("rate")
                return {"premium_term": 120.0, "term_months": 6, "ref": "Q9"}

            def close(self):
                self.calls.append("close")

        held = Fake()
        declined = run_progressive(req, held, lambda: "1", False, await_spend=lambda: False)
        self.assertEqual(declined.status, "needs_approval")
        self.assertTrue(declined.extra["indicative"])
        self.assertNotIn("pos", held.calls)
        self.assertEqual(held.calls[-1], "close")

        kept = Fake()
        quoted = run_progressive(req, kept, lambda: "1", False, await_spend=lambda: True)
        self.assertEqual(quoted.status, "quoted")
        self.assertEqual((quoted.premium_term, quoted.term_months, quoted.quote_ref), (120.0, 6, "Q9"))
        self.assertEqual(kept.calls.count("login"), 1)
        self.assertLess(kept.calls.index("indicative"), kept.calls.index("pos"))


class WorkflowRouteTests(SimpleTestCase):
    def test_monitor_routes_verification_results_and_stops(self):
        import json
        from pathlib import Path

        folder = Path(__file__).resolve().parents[1] / "automation" / "n8n"
        monitor = json.loads((folder / "REGI-03-quote-job-status-monitor.json").read_text(encoding="utf-8"))
        results = json.loads((folder / "REGI-05-quote-results-dispatcher.json").read_text(encoding="utf-8"))
        errors = json.loads((folder / "REGI-06-automation-error-handler.json").read_text(encoding="utf-8"))
        attention = json.loads((folder / "REGI-04-human-action-notifications.json").read_text(encoding="utf-8"))
        self.assertFalse(monitor["active"])
        self.assertFalse(results["active"])
        self.assertFalse(errors["active"])
        urls = [node["parameters"].get("url", "") for node in monitor["nodes"]]
        self.assertIn("https://automation.regimanager.com/webhook/regi/v1/quotes/attention", urls)
        self.assertIn("https://automation.regimanager.com/webhook/regi/v1/quotes/results", urls)
        self.assertIn("https://automation.regimanager.com/webhook/regi/v1/quotes/errors", urls)
        self.assertIn("https://automation.regimanager.com/webhook/regi/v1/quotes/verification", urls)
        verify = json.loads((folder / "REGI-07-progressive-otp-handler.json").read_text(encoding="utf-8"))
        self.assertFalse(verify["active"])
        self.assertEqual(verify["nodes"][0]["parameters"]["path"], "regi/v1/quotes/verification")
        self.assertNotIn("otp_code", json.dumps(verify))
        self.assertNotIn("message", verify["nodes"][1]["parameters"]["jsonBody"])
        self.assertFalse(any("/attention/" in url for url in urls))
        self.assertEqual(attention["nodes"][0]["parameters"]["path"], "regi/v1/quotes/attention")
        self.assertEqual(results["nodes"][0]["parameters"]["path"], "regi/v1/quotes/results")
        self.assertEqual(errors["nodes"][2]["parameters"]["path"], "regi/v1/quotes/errors")
        self.assertIn("saved_quote: false", results["nodes"][2]["parameters"]["responseBody"])
        self.assertIn("final: $json.action === 'final_quote'", results["nodes"][2]["parameters"]["responseBody"])


class MailboxAndNavTests(SimpleTestCase):
    def test_mailbox_text_returns_one_code_and_a_missing_profile_returns_none(self):
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from quote_runner.gmail_otp import MailboxUnavailable, code_for_current_attempt, read_authorized_code

        now = datetime.now(timezone.utc)
        started = now - timedelta(seconds=30)
        fresh = {
            "text": "Your Progressive verification code is 482913. It expires in 10 minutes.",
            "received_at": now - timedelta(seconds=20),
        }
        opened = []

        def connect(url):
            opened.append(url)
            return fresh

        self.assertEqual(
            read_authorized_code("http://127.0.0.1:9333", connect=connect, not_before=started, attempts=1, sleep=lambda s: None),
            "482913",
        )
        self.assertEqual(opened, ["http://127.0.0.1:9333"])
        with self.assertRaises(MailboxUnavailable):
            read_authorized_code("", connect=connect, not_before=started, attempts=1)
        with self.assertRaises(MailboxUnavailable):
            read_authorized_code("http://203.0.113.8:9333", connect=connect, not_before=started, attempts=1)
        self.assertEqual(opened, ["http://127.0.0.1:9333"])

        old = {**fresh, "received_at": now - timedelta(minutes=20)}
        self.assertIsNone(read_authorized_code(
            "http://127.0.0.1:9333", connect=lambda url: old, not_before=started, attempts=1, sleep=lambda s: None))
        unrelated = {**fresh, "text": "Your Progressive policy number is 482913."}
        self.assertIsNone(code_for_current_attempt(unrelated["text"], fresh["received_at"], started, now=now))
        self.assertIsNone(code_for_current_attempt(fresh["text"], None, started, now=now))

        def leak(url):
            raise RuntimeError("mailbox body 482913")

        with self.assertRaises(MailboxUnavailable) as caught:
            read_authorized_code("http://127.0.0.1:9333", connect=leak, not_before=started, attempts=1)
        self.assertNotIn("482913", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        source = (Path(__file__).resolve().parents[1] / "quote_runner" / "gmail_otp.py").read_text(encoding="utf-8")
        self.assertNotIn("launch_persistent_context", source)
        self.assertNotIn("browser.close", source)
        self.assertNotIn("logging", source)

    def test_workspace_modules_are_listed_once(self):
        from django.test import RequestFactory
        from core.portal_nav import build_portal_nav

        request = RequestFactory().get("/dashboard/")
        request.resolver_match = type("Match", (), {"url_name": "dashboard"})()
        items = build_portal_nav(request, {
            "show_agent_portal_nav": True, "nav_has_psb": True, "nav_has_insurance": True,
            "user_organizations": [1], "automation_enabled": True, "can_view_finance_bi": True,
            "can_view_partners": True, "can_view_spaces": True, "user_nav_role": "PSB Owner",
            "can_manage_email_marketing": True,
        })
        labels = [item["label"] for item in items]
        self.assertEqual(labels, list(dict.fromkeys(labels)))
        self.assertEqual(labels.count("Insurance"), 1)
        self.assertEqual(labels.count("Home"), 1)
        self.assertIn("Operations", labels)
        self.assertNotIn("Dashboard", labels)

    def test_authorized_mailbox_continues_without_putting_the_code_in_the_log(self):
        from unittest.mock import patch
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        codes = []

        def run(page, req, username, password, otp, answers, spend, ask=None):
            codes.append(otp())
            return QuoteResult("Progressive", "needs_input", detail="Stopped after the code.")

        register(CarrierPlugin("linux-mail", "Progressive", "https://x", lambda r: (r, None), run))
        blank = {"cancel": False, "spend_approved": False, "otp_code": "", "overrides": {}}
        ready = {**blank, "otp_code": "654321", "verification_authorized": True}
        client = Client([dict(blank), dict(blank), ready])
        with patch("quote_runner.gmail_otp.read_authorized_code", side_effect=AssertionError("runner opened gmail")):
            state = run_job(client, {"id": 13, "carrier": "linux-mail", "username": "u", "request": {}},
                            lambda: LoginPage(), SECRET, sleep=lambda s: None)
        self.assertEqual(codes, ["654321"])
        self.assertEqual(state, "needs_input")
        self.assertNotIn("654321", json.dumps(client.events))

    def test_login_control_waits_until_it_is_visible_and_stops_when_two_match(self):
        from core.quote_engine.adapters.playwright_page import count_until_present

        seen = iter((0, 0, 1))
        clock = iter((0, 0.2, 0.4, 5)).__next__
        self.assertEqual(count_until_present(lambda: next(seen), timeout=15, sleep=lambda s: None, clock=clock), 1)

        def fail_wait(seconds):
            raise AssertionError("an already visible control must not wait")

        self.assertEqual(count_until_present(lambda: 2, timeout=15, sleep=fail_wait, clock=lambda: 0), 2)
        late = iter((0, 20)).__next__
        self.assertEqual(count_until_present(lambda: 0, timeout=15, sleep=lambda s: None, clock=late), 0)


class WindowsCompatibilityTests(SimpleTestCase):
    def test_windows_stays_the_default_and_still_runs_without_a_typed_password(self):
        from quote_runner.regi_runner import run_job, runner_mode

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REGI_RUNNER_MODE", None)
            self.assertEqual(runner_mode(), "windows")
        with patch.dict(os.environ, {"REGI_RUNNER_MODE": "linux"}):
            self.assertEqual(runner_mode(), "linux")

        class Office:
            closed = False
            def text(self): return "Log out\nPortfolio"
            def title(self): return "Home"
            def url(self): return "https://www.foragentsonly.com/home"
            def fill(self, *a): pass
            def read(self, label): return ""
            def select(self, *a): pass
            def click(self, label): pass
            def pick_suggestion(self, text): pass
            def screenshot(self): return ""
            def close(self): self.closed = True

        page = Office()
        client = Client()
        state = run_job(client, job(), lambda: page, "", sleep=lambda s: None, needs_password=False)
        self.assertTrue(page.closed)
        self.assertNotIn("password is not saved", json.dumps(client.events))
        self.assertIn(state, ("failed", "blocked", "needs_input", "needs_approval", "quoted"))

    def test_plugin_uses_server_mode_only_when_the_page_asks_for_it(self):
        from quote_runner.plugin_progressive import run

        with patch("quote_runner.plugin_progressive.ProgressiveBrowserDriver") as driver, \
                patch("quote_runner.plugin_progressive.run_progressive") as flow:
            flow.return_value = QuoteResult("Progressive", "quoted")
            run(type("P", (), {"server_mode": True, "attached": False})(), {}, "u", "p", lambda: "", {}, False)
            self.assertTrue(driver.call_args.kwargs["server_mode"])
            self.assertTrue(flow.call_args.kwargs["strict_facts"])
            run(type("P", (), {"attached": False})(), {}, "u", "p", lambda: "", {}, False)
            self.assertFalse(driver.call_args.kwargs["server_mode"])
            self.assertFalse(flow.call_args.kwargs["strict_facts"])
