import json
import os
import sys
from datetime import date, timedelta

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .carrier_credentials_models import CarrierCredential
from .models import InsuranceQuoteLead, Organization
from .quote_engine import pacing, runner_queue
from .quote_engine.adapters.progressive import run_progressive
from .quote_engine_models import QuoteEngineJob, QuoteRunNote, RunnerDevice


def setUpModule():
    os.environ["CARRIER_CRED_KEY"] = Fernet.generate_key().decode()


def tearDownModule():
    os.environ.pop("CARRIER_CRED_KEY", None)


class Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Org")
        self.cred = CarrierCredential.objects.create(organization=self.org, carrier_key="progressive", line="auto", label="m",
                                                     username="agent1", password_on_runner=True, enabled=True)
        self.lead = InsuranceQuoteLead.objects.create(
            organization=self.org, client_name="Ann Lee", phone="(718) 623-0134", email="a@b.com",
            street_address="12 Main St", city="Brooklyn", state="NY", zip_code="11201",
            insurance_type="auto_personal", vin="1HGCM82633A004352", vehicle_year="2003",
            vehicle_make="Honda", vehicle_model="Accord", dl_number="123456789",
            date_of_birth=date(1985, 4, 2), vehicle_ownership="owned", has_prior=False)
        self.dev, self.token = RunnerDevice.issue(self.org, "office pc")
        RunnerDevice.objects.filter(id=self.dev.id).update(last_seen_at=timezone.now())
        self.user = get_user_model().objects.create_user("u1", password="x")

    def hdr(self, token=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {token or self.token}"}

    def post(self, name, body=None, token=None, **kw):
        return self.client.post(reverse(name, kwargs=kw), data=json.dumps(body or {}), content_type="application/json", **self.hdr(token))

    def queue(self):
        job, why = runner_queue.enqueue(self.lead, {}, self.user, self.org)
        self.assertIsNone(why)
        return job


class AuthTests(Base):
    def test_token_hashed_and_required(self):
        self.assertNotIn(self.token, self.dev.token_hash)
        self.assertEqual(self.client.post(reverse("quote-runner-claim")).status_code, 401)
        self.assertEqual(self.post("quote-runner-claim", token="rgr_wrong").status_code, 401)
        self.assertEqual(self.post("quote-runner-claim").status_code, 200)

    def test_disabled_device_refused(self):
        RunnerDevice.objects.filter(id=self.dev.id).update(enabled=False)
        self.assertEqual(self.post("quote-runner-claim").status_code, 401)

    def test_other_orgs_runner_cannot_touch_job(self):
        job = self.queue()
        other = Organization.objects.create(name="Other")
        _, tok = RunnerDevice.issue(other, "x")
        self.assertIsNone(self.post("quote-runner-claim", token=tok).json()["job"])
        self.assertEqual(self.post("quote-runner-event", {"status": "running"}, token=tok, job_id=job.id).status_code, 404)


class QueueTests(Base):
    def test_offline_runner_refuses_enqueue(self):
        RunnerDevice.objects.filter(id=self.dev.id).update(last_seen_at=timezone.now() - timedelta(minutes=10))
        job, why = runner_queue.enqueue(self.lead, {}, self.user, self.org)
        self.assertIsNone(job)
        self.assertIn("offline", why)

    def test_claim_gives_payload_without_password_and_payload_encrypted_at_rest(self):
        job = self.queue()
        self.assertNotIn("123456789", job.payload_enc)
        got = self.post("quote-runner-claim").json()["job"]
        self.assertEqual(got["id"], job.id)
        self.assertEqual(got["username"], "agent1")
        self.assertNotIn("password", json.dumps(got).lower().replace("password_on_runner", ""))
        self.assertEqual(got["request"]["drivers"][0]["license_number"], "123456789")
        self.assertEqual(self.post("quote-runner-claim").json()["job"], None)

    def test_one_active_job_per_login_and_min_gap(self):
        self.queue()
        job, why = runner_queue.enqueue(self.lead, {}, self.user, self.org)
        self.assertIsNone(job)
        self.assertIn("already running", why)
        QuoteEngineJob.objects.update(status="done")
        job, why = runner_queue.enqueue(self.lead, {}, self.user, self.org)
        self.assertIn("minute", why)
        QuoteEngineJob.objects.update(created_at=timezone.now() - timedelta(minutes=6))
        job, why = runner_queue.enqueue(self.lead, {}, self.user, self.org)
        self.assertIsNone(why)

    def test_default_gap_is_five_minutes_and_carrier_can_be_stricter(self):
        self.assertEqual(pacing.min_gap().total_seconds(), 300)
        pacing.CARRIER_LIMITS["x"] = {"min_gap_minutes": 20, "daily_cap": 3}
        try:
            self.assertEqual((pacing.min_gap("x").total_seconds(), pacing.daily_cap("x")), (1200, 3))
            pacing.CARRIER_LIMITS["x"] = {"min_gap_minutes": 1, "daily_cap": 99}
            self.assertEqual((pacing.min_gap("x").total_seconds(), pacing.daily_cap("x")), (300, 15))  # never looser than the settings
        finally:
            pacing.CARRIER_LIMITS.pop("x")

    def test_daily_cap(self):
        for _ in range(pacing.daily_cap()):
            QuoteEngineJob.objects.create(lead=self.lead, credential=self.cred, status="done", carrier_key="progressive")
        QuoteEngineJob.objects.update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertIn("Daily limit", pacing.can_start(self.cred))

    def test_disabled_or_locked_login_never_starts(self):
        CarrierCredential.objects.filter(id=self.cred.id).update(enabled=False)
        self.cred.refresh_from_db()
        self.assertIsNotNone(pacing.can_start(self.cred))
        CarrierCredential.objects.filter(id=self.cred.id).update(enabled=True, status="locked")
        self.cred.refresh_from_db()
        self.assertIn("stopped", pacing.can_start(self.cred))

    def test_stale_claim_is_failed_not_retried(self):
        job = self.queue()
        self.post("quote-runner-claim")
        QuoteEngineJob.objects.filter(id=job.id).update(lease_expires_at=timezone.now() - timedelta(minutes=1))
        runner_queue.expire_stale(self.org)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.payload_enc, "")


class EventTests(Base):
    def claimed(self):
        job = self.queue()
        self.post("quote-runner-claim")
        return job

    def test_blocked_locks_login_and_wipes_payload(self):
        job = self.claimed()
        r = self.post("quote-runner-event", {"status": "blocked", "message": "challenge"}, job_id=job.id)
        self.assertEqual(r.status_code, 200)
        job.refresh_from_db()
        self.cred.refresh_from_db()
        self.assertEqual((job.status, job.payload_enc), ("blocked", ""))
        self.assertFalse(self.cred.enabled)
        self.assertEqual(self.cred.status, "locked")

    def test_needs_input_stores_question_and_unknown_status_refused(self):
        job = self.claimed()
        self.post("quote-runner-event", {"status": "needs_input", "message": "m", "question": {"field": "marital_status", "text": "Marital?", "x": "y"}}, job_id=job.id)
        job.refresh_from_db()
        self.assertEqual(job.pending_question, {"field": "marital_status", "text": "Marital?"})
        self.assertEqual(self.post("quote-runner-event", {"status": "done"}, job_id=job.id).status_code, 400)

    def test_otp_returned_once(self):
        from .carrier_credentials_models import encrypt_secret
        job = self.claimed()
        QuoteEngineJob.objects.filter(id=job.id).update(otp_code_enc=encrypt_secret("123456"))
        c = self.client.get(reverse("quote-runner-control", args=[job.id]), **self.hdr()).json()
        self.assertEqual(c["otp_code"], "123456")
        c = self.client.get(reverse("quote-runner-control", args=[job.id]), **self.hdr()).json()
        self.assertEqual(c["otp_code"], "")

    def test_result_files_final_rate_only_and_indicative_stays_on_run(self):
        job = self.claimed()
        r = self.post("quote-runner-result", {"results": [{"carrier": "Progressive", "status": "quoted", "premium_term": 1234.5, "term_months": 6, "indicative": True}]}, job_id=job.id)
        self.assertEqual(r.json()["options_added"], 0)
        job.refresh_from_db()
        self.assertEqual((job.status, job.payload_enc), ("done", ""))
        self.assertIn("Indicative", job.message)
        self.assertEqual(job.run.results[0]["indicative"], True)

    def test_final_rate_filed_to_pipeline(self):
        job = self.claimed()
        r = self.post("quote-runner-result", {"results": [{"carrier": "Progressive", "status": "quoted", "premium_term": 1500, "term_months": 6}]}, job_id=job.id)
        self.assertEqual(r.json()["options_added"], 1)

    def test_finished_job_cannot_be_updated(self):
        job = self.claimed()
        self.post("quote-runner-result", {"results": []}, job_id=job.id)
        self.assertEqual(self.post("quote-runner-event", {"status": "running"}, job_id=job.id).status_code, 404)


class AnswerTests(Base):
    def setUp(self):
        super().setUp()
        self.job = self.queue()

    def test_overrides_whitelisted_and_validated_and_reach_runner(self):
        self.post("quote-runner-claim")
        self.assertEqual(pacing.validate_override("favorite_color", "x") is not None, True)
        self.assertIsNotNone(pacing.validate_override("marital_status", "complicated"))
        self.assertIsNotNone(pacing.validate_override("annual_miles", "99"))
        self.assertIsNone(pacing.validate_override("annual_miles", "12000"))
        QuoteRunNote.objects.create(job=self.job, kind="override", key="marital_status", value="married")
        QuoteRunNote.objects.create(job=self.job, kind="note", text="customer says he moved")
        c = self.client.get(reverse("quote-runner-control", args=[self.job.id]), **self.hdr()).json()
        self.assertEqual(c["overrides"], {"marital_status": "married"})
        self.assertNotIn("moved", json.dumps(c))  # notes are for people, never sent to the automation


class StopAndAskTests(TestCase):
    class D:
        def __getattr__(self, n):
            raise AssertionError("driver must not be used")
        def close(self):
            pass

    def req(self, nd, nv):
        return {"line_of_business": "auto", "drivers": [{}] * nd, "vehicles": [{}] * nv}

    def test_multi_driver_or_vehicle_stops(self):
        for nd, nv in ((2, 1), (1, 2)):
            r = run_progressive(self.req(nd, nv), self.D(), lambda: "1", False)
            self.assertEqual(r.status, "needs_input")
            self.assertIn("by hand", r.detail)


class FakeClient:
    def __init__(self, ctl=None):
        self.events, self.results, self.ctl = [], [], ctl or {}

    def control(self, jid):
        c = {"cancel": False, "spend_approved": False, "otp_code": "", "overrides": {}}
        c.update(self.ctl.pop(0) if isinstance(self.ctl, list) and self.ctl else (self.ctl if isinstance(self.ctl, dict) else {}))
        return c

    def event(self, jid, status, message="", steps_done=None, question=None):
        self.events.append((status, message))
        if question:
            self.questions = getattr(self, 'questions', []) + [question]

    def result(self, jid, results):
        self.results.append(results)


class RunnerProgramTests(TestCase):
    JOB = {"id": 7, "carrier": "progressive", "username": "agent1", "request": {
        "line_of_business": "auto", "effective_date": "2026-12-05", "contact": {"phone": "7186230134"},
        "garaging_address": {"street": "12 Main St", "city": "Brooklyn", "state": "NY", "zip": "11201"},
        "drivers": [{"first_name": "Ann", "last_name": "Lee", "date_of_birth": "1985-04-02", "gender": "F"}],
        "vehicles": [{"vin": "1HGCM82633A004352", "ownership": "owned", "coverage": "liability"}]}}

    class Page:
        def __init__(self, text):
            self._t, self.closed, self.clicks = text, False, []
        def text(self): return self._t
        def fill(self, *a): pass
        def read(self, l): return ""
        def select(self, *a): pass
        def click(self, l): self.clicks.append(l)
        def pick_suggestion(self, t): pass
        def screenshot(self): return ""
        def close(self): self.closed = True

    def test_challenge_page_stops_and_reports_blocked_without_going_on(self):
        from quote_runner.regi_runner import run_job
        page = self.Page("Please verify you are human")
        c = FakeClient()
        state = run_job(c, self.JOB, lambda: page, "pw", sleep=lambda s: None)
        self.assertEqual(state, "blocked")
        self.assertEqual(c.events[-1][0], "blocked")
        self.assertTrue(page.closed)
        self.assertEqual(c.results, [])
        self.assertNotIn("AUTO", page.clicks)  # never went on to start a quote

    def test_missing_password_fails_without_opening_browser(self):
        from quote_runner.regi_runner import run_job
        c = FakeClient()
        opened = []
        state = run_job(c, self.JOB, lambda: opened.append(1), "", sleep=lambda s: None)
        self.assertEqual((state, opened), ("failed", []))

    def test_cancel_before_start_never_opens_browser(self):
        from quote_runner.regi_runner import run_job
        c = FakeClient({"cancel": True})
        opened = []
        self.assertEqual(run_job(c, self.JOB, lambda: opened.append(1), "pw"), "failed")
        self.assertEqual(opened, [])

    def test_missing_gender_stops_before_portal(self):
        from quote_runner.regi_runner import run_job
        job = json.loads(json.dumps(self.JOB))
        del job["request"]["drivers"][0]["gender"]
        c, opened = FakeClient(), []
        self.assertEqual(run_job(c, job, lambda: opened.append(1), "pw"), "needs_input")
        self.assertEqual(opened, [])
        self.assertEqual(c.results[0][0]["status"], "needs_input")

    def test_runner_error_reports_type_only_not_message(self):
        from quote_runner.regi_runner import run_job
        def boom():
            raise RuntimeError("license 123456789 leaked")
        c = FakeClient()
        run_job(c, self.JOB, boom, "pw")
        self.assertNotIn("123456789", json.dumps(c.events))
        self.assertEqual(c.events[-1][0], "failed")


class PluginTests(TestCase):
    def test_unknown_carrier_fails_without_browser(self):
        from quote_runner.regi_runner import run_job
        c, opened = FakeClient(), []
        job = {"id": 1, "carrier": "nope", "username": "u", "request": {}}
        self.assertEqual(run_job(c, job, lambda: opened.append(1), "pw"), "failed")
        self.assertEqual(opened, [])

    def test_progressive_plugin_registered_with_challenge_markers_and_limited_answers(self):
        from quote_runner.plugins import get_plugin
        p = get_plugin("progressive")
        self.assertIn("captcha", p.challenge_markers)
        self.assertNotIn("vin", p.answer_keys)

    def test_second_carrier_can_be_added_and_generic_challenge_stop_applies(self):
        from quote_runner.plugins import CarrierPlugin, ChallengeDetected, register
        from quote_runner.regi_runner import run_job

        def run(page, req, u, p, otp, answers, spend, ask=None):
            raise ChallengeDetected("captcha")
        register(CarrierPlugin("demo", "Demo", "https://x", lambda r: (r, None), run))
        c = FakeClient()
        page = RunnerProgramTests.Page("")
        self.assertEqual(run_job(c, {"id": 2, "carrier": "demo", "username": "u", "request": {}}, lambda: page, "pw"), "blocked")
        self.assertTrue(page.closed)


class RunPageRunnerTests(Base):
    def setUp(self):
        super().setUp()
        self.su = get_user_model().objects.create_superuser("root9", "r9@x.com", "pw")
        self.client.force_login(self.su)
        s = self.client.session
        s["active_org_id"] = self.org.id
        s.save()
        self.url = reverse("quote-engine-lead", args=[self.lead.id])

    def test_page_has_answer_panel_with_only_allowed_options(self):
        r = self.client.get(self.url)
        self.assertContains(r, 'id="qe-answer"')
        self.assertContains(r, "marital_status")
        self.assertNotContains(r, "license_number\":")

    def test_run_button_queues_job_when_runner_online_and_nothing_runs_in_server(self):
        flat = {"effective_date": "2027-01-05", "gender": "female", "license_state": "NY"}
        r = self.client.post(self.url, {"action": "run", "spend_approved": "1", **flat}, HTTP_X_REQUESTED_WITH="quote-engine")
        self.assertEqual(r.status_code, 200, r.content)
        job = QuoteEngineJob.objects.get()
        self.assertEqual((job.status, job.carrier_key), ("queued", "progressive"))

    def test_run_refused_when_runner_offline(self):
        RunnerDevice.objects.filter(id=self.dev.id).update(last_seen_at=timezone.now() - timedelta(hours=1))
        flat = {"effective_date": "2027-01-05", "gender": "female", "license_state": "NY"}
        r = self.client.post(self.url, {"action": "run", "spend_approved": "1", **flat}, HTTP_X_REQUESTED_WITH="quote-engine")
        self.assertEqual(r.status_code, 409)
        self.assertIn("offline", r.json()["error"])
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_answer_endpoint_validates_and_works_after_run_finished(self):
        job = QuoteEngineJob.objects.create(lead=self.lead, status="done", credential=self.cred, carrier_key="progressive")
        url = reverse("quote-engine-job-answer", args=[self.lead.id, job.id])
        bad = self.client.post(url, {"action": "answer", "key": "marital_status", "value": "x"})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(url, {"action": "answer", "key": "marital_status", "value": "married"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(QuoteRunNote.objects.get(job=job).value, "married")
        self.assertEqual(self.client.post(url, {"action": "cancel"}).status_code, 409)


class PauseResumeTests(TestCase):
    def mk_plugin(self, key, seen):
        from core.quote_engine.carriers import QuoteResult
        from quote_runner.plugins import CarrierPlugin, register

        def run(page, req, u, p, otp, answers, spend, ask=None):
            seen.append(ask("marital_status", "Portal kept a different value", "single"))
            return QuoteResult("Demo", "quoted", premium_term=100.0, term_months=6)
        return register(CarrierPlugin(key, "Demo", "https://x", lambda r: (r, None), run,
                                      answer_keys=("marital_status",), challenge_markers=("captcha",)))

    def go(self, key, ctl, page_text="", clock=None):
        from quote_runner.regi_runner import run_job
        c = FakeClient(ctl)
        page = RunnerProgramTests.Page(page_text)
        state = run_job(c, {"id": 3, "carrier": key, "username": "u", "request": {}}, lambda: page, "pw",
                        sleep=lambda s: None, **({"clock": clock} if clock else {}))
        return state, c, page

    def test_question_asked_once_answer_resumes_same_session(self):
        seen = []
        self.mk_plugin("pr1", seen)
        ctl = [{}, {}, {}, {"overrides": {"marital_status": "single"}}, {"overrides": {"marital_status": "married"}}]
        state, c, page = self.go("pr1", ctl)
        self.assertEqual(seen, ["married"])  # the old failed value 'single' is not accepted as the answer
        self.assertEqual(state, "quoted")
        self.assertEqual(c.questions, [{"field": "marital_status", "text": "Portal kept a different value"}])
        self.assertEqual([e[0] for e in c.events].count("needs_input"), 1)
        self.assertTrue(page.closed)

    def test_timeout_after_ten_minutes_gives_none_and_closes(self):
        seen = []
        self.mk_plugin("pr2", seen)
        t = iter(range(0, 100000, 400))
        state, c, page = self.go("pr2", {}, clock=lambda: next(t))
        self.assertEqual(seen, [None])
        self.assertTrue(page.closed)

    def test_challenge_while_paused_stops_the_run(self):
        seen = []
        self.mk_plugin("pr3", seen)
        state, c, page = self.go("pr3", {}, page_text="Please solve the CAPTCHA")
        self.assertEqual(state, "blocked")
        self.assertEqual(c.events[-1][0], "blocked")

    def test_key_outside_whitelist_is_never_asked(self):
        from quote_runner.plugins import CarrierPlugin, register
        from core.quote_engine.carriers import QuoteResult
        got = []

        def run(page, req, u, p, otp, answers, spend, ask=None):
            got.append(ask("vin", "q", ""))
            return QuoteResult("Demo", "needs_input")
        register(CarrierPlugin("pr4", "Demo", "https://x", lambda r: (r, None), run, answer_keys=("marital_status",)))
        state, c, page = self.go("pr4", {})
        self.assertEqual(got, [None])
        self.assertFalse(hasattr(c, "questions"))


class DriverAskTests(TestCase):
    class P:
        """Select works only for 'Married'. Anything else keeps the old value."""
        def __init__(self):
            self.v, self.closed = "", False
        def text(self): return "page"
        def fill(self, *a): pass
        def read(self, l): return self.v
        def select(self, l, o):
            if o == "Married":
                self.v = "Married"
        def click(self, l): pass
        def pick_suggestion(self, t): pass
        def screenshot(self): return ""
        def close(self): self.closed = True

    def driver(self, ask):
        from core.quote_engine.adapters.progressive_driver import ProgressiveBrowserDriver
        return ProgressiveBrowserDriver(self.P(), "u", "p", sleep=lambda s: None, ask=ask)

    def test_failed_field_asks_then_continues_without_restart(self):
        calls = []
        d = self.driver(lambda k, q, t: calls.append((k, t)) or "married")
        d._set("Marital Status", "Single", "select", "marital_status", "single")
        self.assertEqual(calls, [("marital_status", "single")])
        self.assertEqual(d.page.v, "Married")

    def test_no_answer_still_stops_with_portal_question(self):
        from core.quote_engine.adapters.progressive import PortalQuestion
        d = self.driver(lambda k, q, t: None)
        with self.assertRaises(PortalQuestion):
            d._set("Marital Status", "Single", "select", "marital_status", "single")

    def test_bad_or_unmappable_answer_stops_and_no_ask_without_key(self):
        from core.quote_engine.adapters.progressive import PortalQuestion
        asked = []
        d = self.driver(lambda k, q, t: asked.append(k) or "x" * 3)
        d.ask = lambda k, q, t: asked.append(k) or ("abc" if k == "annual_miles" else "married")
        with self.assertRaises(PortalQuestion):
            d._set("Annual Miles", "10,000 - 11,999", "select", "annual_miles", "10000")  # 'abc' cannot be a number
        with self.assertRaises(PortalQuestion):
            d._set("Other", "x", "select")  # no ask_key: never asks
        self.assertEqual(asked, ["annual_miles"])


class ProgressivePageRunnerCheckboxTests(Base):
    def setUp(self):
        super().setUp()
        self.su = get_user_model().objects.create_superuser("root8", "r8@x.com", "pw")
        self.client.force_login(self.su)
        s = self.client.session
        s["active_org_id"] = self.org.id
        s.save()
        CarrierCredential.objects.all().delete()
        self.url = reverse("insurance-progressive")

    def test_can_enable_login_with_password_only_on_runner_and_old_copy_is_removed(self):
        c = CarrierCredential(organization=self.org, carrier_key="progressive", line="auto", label="", username="agent1")
        c.set_password("old-secret")
        c.save()
        r = self.client.post(self.url, {"username": "agent1", "new_password": "typed-now", "password_on_runner": "1", "enabled": "1"})
        self.assertEqual(r.status_code, 302)
        c.refresh_from_db()
        self.assertTrue(c.enabled and c.password_on_runner)
        self.assertEqual(c.password_enc, "")  # neither the old nor the newly typed password is kept
        self.assertContains(self.client.get(self.url), "Password is on the office computer")

    def test_without_checkbox_still_needs_a_saved_password(self):
        r = self.client.post(self.url, {"username": "agent1", "enabled": "1"})
        c = CarrierCredential.objects.get()
        self.assertFalse(c.enabled)

    def test_unticking_goes_back_to_stored_password_rules(self):
        self.client.post(self.url, {"username": "agent1", "password_on_runner": "1", "enabled": "1"})
        self.client.post(self.url, {"username": "agent1", "enabled": "1"})
        c = CarrierCredential.objects.get()
        self.assertFalse(c.password_on_runner)
        self.assertFalse(c.enabled)


class PingTests(Base):
    def test_ping_names_device_and_organization(self):
        r = self.client.get(reverse("quote-runner-ping"), **self.hdr())
        self.assertEqual(r.json(), {"ok": True, "device": "office pc", "organization": "Org", "organization_id": self.org.id})

    def test_ping_says_why_it_is_refused(self):
        r = self.client.get(reverse("quote-runner-ping"), **self.hdr("rgr_wrong"))
        self.assertEqual(r.status_code, 401)
        self.assertIn("not known", r.json()["detail"])
        RunnerDevice.objects.filter(id=self.dev.id).update(enabled=False)
        r = self.client.get(reverse("quote-runner-ping"), **self.hdr())
        self.assertIn("switched off", r.json()["detail"])
        self.assertIn("no token", self.client.get(reverse("quote-runner-ping")).json()["detail"])

    def test_client_surfaces_http_status_instead_of_swallowing(self):
        import io, urllib.error
        from unittest import mock
        from quote_runner.regi_runner import RegiClient, RegiHTTPError
        err = urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(b'{"detail": "this token is not known"}'))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(RegiHTTPError) as cm:
                RegiClient("https://x", "t").ping()
        self.assertEqual(cm.exception.status, 401)
        self.assertNotIn("t", cm.exception.detail.replace("this token is not known", ""))


class TokenHandlingTests(Base):
    def test_clean_token_finds_full_token_in_messy_paste(self):
        from quote_runner.secret_clean import clean_token
        t = self.token
        self.assertEqual(len(t), 47)
        for raw in (t, f" {t}\r\n", f'"{t}"', f"Runner token (shown once, copy it now): {t}", t[:20] + "\n" + t[20:]):
            self.assertEqual(clean_token(raw), t)
        self.assertIsNone(clean_token(t[:30]))  # truncated by a double click: refused, not saved
        self.assertIsNone(clean_token(""))

    def test_clean_plain_password_only_strips_line_end_and_outer_quotes(self):
        from quote_runner.secret_clean import clean_plain
        self.assertEqual(clean_plain("pa ss'wd\r\n"), "pa ss'wd")
        self.assertEqual(clean_plain('"abc"'), "abc")

    def test_reset_token_invalidates_old_and_new_one_works(self):
        new = self.dev.reset_token()
        self.assertEqual(self.client.get(reverse("quote-runner-ping"), **self.hdr()).status_code, 401)
        self.assertEqual(self.client.get(reverse("quote-runner-ping"), **self.hdr(new)).status_code, 200)

    def test_token_with_spaces_around_it_is_accepted_by_server(self):
        self.assertEqual(self.client.get(reverse("quote-runner-ping"), HTTP_AUTHORIZATION=f"Bearer  {self.token} ").status_code, 200)

    def test_admin_add_then_second_save_keeps_same_token(self):
        su = get_user_model().objects.create_superuser("root7", "r7@x.com", "pw")
        self.client.force_login(su)
        url = reverse("admin:core_runnerdevice_add")
        r = self.client.post(url, {"organization": self.org.id, "name": "PC2", "enabled": "on"}, follow=True)
        self.assertEqual(r.status_code, 200)
        msgs = " ".join(str(m) for m in r.context["messages"])
        import re
        tok = re.search(r"rgr_[A-Za-z0-9_-]{43}", msgs).group(0)
        dev = RunnerDevice.objects.get(name="PC2")
        self.assertEqual(dev.token_hash, RunnerDevice.hash_token(tok))
        self.client.post(reverse("admin:core_runnerdevice_change", args=[dev.id]), {"organization": self.org.id, "name": "PC2 renamed", "enabled": "on"})
        dev.refresh_from_db()
        self.assertEqual(dev.token_hash, RunnerDevice.hash_token(tok))


class LookupErrorDetailTests(TestCase):
    def test_lookup_error_names_step_and_label_only(self):
        from .tests_carrier_credentials import base_auto

        class Fake:
            def login(self, otp): pass
            def new_auto_quote(self, state): raise LookupError("Could not find 'State' on the page after 20 seconds.")
            def screenshot(self): return ""
            def close(self): pass
        r = run_progressive(base_auto(), Fake(), lambda: "1", spend_approved=False)
        self.assertEqual(r.status, "error")
        self.assertIn("step 'new_quote'", r.detail)
        self.assertIn("'State'", r.detail)

    def test_other_errors_still_hide_message(self):
        from .tests_carrier_credentials import base_auto

        class Fake:
            def login(self, otp): pass
            def new_auto_quote(self, state): raise ValueError("John Smith 1980-01-01")
            def screenshot(self): return ""
            def close(self): pass
        r = run_progressive(base_auto(), Fake(), lambda: "1", spend_approved=False)
        self.assertNotIn("John", r.detail)
        self.assertIn("ValueError", r.detail)


class PlaywrightPageErrorTests(TestCase):
    """PlaywrightPage with fake Playwright objects: a timeout on an action must name the action, the label and the page."""

    def _page(self, el_error):
        from .quote_engine.adapters.playwright_page import PlaywrightPage

        class TimeoutError(Exception): ...  # same class name as Playwright's
        err = TimeoutError("Timeout 15000ms exceeded. secret customer text")

        class El:
            def click(self, **kw): raise err
            def select_option(self, **kw): raise err
        class Loc:
            def __init__(self, el): self.el = el
            def count(self): return 1
            @property
            def first(self): return self.el
            def nth(self, i): return self.el
        El.is_visible = lambda self: True
        class Pg:
            url = "https://www.foragentsonly.com/Home/Start?id=SECRET"
            def get_by_label(self, label, exact=False): return Loc(El())
            def get_by_role(self, *a, **k): return Loc(El())
            def get_by_text(self, *a, **k): return Loc(El())
            def title(self): return "Agent Home"
            def screenshot(self, path): open(path, "wb").write(b"x")
            def evaluate(self, js): return {"buttons": ["Start"]}
        pp = PlaywrightPage.__new__(PlaywrightPage)
        import tempfile
        pp.page, pp.shots_dir, pp.wait_seconds, pp.action_ms = Pg(), tempfile.mkdtemp(), 1, 15000
        return pp

    def test_select_timeout_is_named(self):
        pp = self._page(None)
        with self.assertRaises(LookupError) as cm:
            pp.select("State", "New York")
        m = str(cm.exception)
        self.assertIn("choose an option in 'State'", m)
        self.assertIn("www.foragentsonly.com/Home/Start", m)
        self.assertIn("Agent Home", m)
        self.assertIn("Screenshot saved on this PC", m)
        self.assertNotIn("SECRET", m)
        self.assertNotIn("customer", m)
        self.assertTrue(any(f.endswith(".json") for f in os.listdir(pp.shots_dir)))

    def test_click_timeout_is_named(self):
        pp = self._page(None)
        with self.assertRaises(LookupError) as cm:
            pp.click("AUTO")
        self.assertIn("click 'AUTO'", str(cm.exception))


class ScoutTests(TestCase):
    def test_scout_never_creates_a_quote(self):
        from quote_runner.scout import run_scout

        class P:
            def __init__(self): self.log = []
            def snapshot(self, tag): self.log.append(("snap", tag)); return f"/tmp/{tag}.png"
            def select(self, label, option): self.log.append(("select", label, option))
            def click(self, label): self.log.append(("click", label))
        class D:
            def login(self, otp): self.otp = otp
            def _guard(self): pass
        p = P()
        out = run_scout(p, D(), "/tmp", "New York", say=lambda *a: None, sleep=lambda s: None)
        self.assertEqual([x[1] for x in p.log if x[0] == "snap"], ["01-login-page", "02-after-login", "03-new-quote-products-open"])
        clicks = [x[1] for x in p.log if x[0] == "click"]
        self.assertEqual(clicks, ["Select Product(s)"])  # never AUTO, never Add Products to Quote
        self.assertEqual(len(out), 3)

    def test_scout_stops_when_login_is_blocked(self):
        from core.quote_engine.adapters.progressive_driver import PortalBlocked
        from quote_runner.scout import run_scout

        class P:
            def snapshot(self, tag): return f"/tmp/{tag}.png"
            def select(self, *a): raise AssertionError("must not continue")
            def click(self, *a): raise AssertionError("must not continue")
        class D:
            def login(self, otp): raise PortalBlocked("locked")
            def _guard(self): pass
        with self.assertRaises(PortalBlocked):
            run_scout(P(), D(), "/tmp", "NY", say=lambda *a: None, sleep=lambda s: None)


class BlockedMessageTests(TestCase):
    """A blocked run must say what actually happened. Our own wording (a page title, a screenshot name) is shown as it
    is; a carrier's page text we do not own stays behind the generic line."""

    def _run(self, exc):
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        key = "demo-" + exc.__class__.__name__.lower() + str(id(exc))[-6:]

        def run(page, req, u, p, otp, answers, spend, ask=None):
            raise exc
        register(CarrierPlugin(key, "Demo", "https://x", lambda r: (r, None), run))
        c = FakeClient()
        page = RunnerProgramTests.Page("")
        self.assertEqual(run_job(c, {"id": 9, "carrier": key, "username": "u", "request": {}}, lambda: page, "pw"), "blocked")
        return c.events[-1][1]

    def test_the_portal_refusing_the_browser_is_reported_as_that(self):
        from quote_runner.plugins import ChallengeDetected

        said = self._run(ChallengeDetected("The portal refused this browser before it showed the sign-in form "
                                          "(page title 'Access Denied'). Nothing was typed and the login was not tried.",
                                          safe=True))
        self.assertIn("refused this browser", said)
        self.assertIn("Access Denied", said)

    def test_unknown_page_text_stays_generic(self):
        from quote_runner.plugins import ChallengeDetected

        said = self._run(ChallengeDetected("Ann Lee 1985-04-02 captcha"))
        self.assertEqual(said, "The portal showed a challenge or lockout. Stopped. A person must check the login.")
        self.assertNotIn("Ann", said)

    def test_the_progressive_plugin_marks_its_own_wording_safe(self):
        from core.quote_engine.adapters.progressive_driver import PortalBlocked
        from quote_runner.plugins import ChallengeDetected, get_plugin

        class Page(RunnerProgramTests.Page):
            def title(self): return "Access Denied"

            def url(self): return "https://www.foragentsonly.com/"

        plugin = get_plugin("progressive")
        job = {"id": 11, "carrier": "progressive", "username": "agent1", "request": RunnerProgramTests.JOB["request"]}
        with self.assertRaises(ChallengeDetected) as cm:
            plugin.run(Page("Access Denied"), job["request"], "agent1", "pw", lambda: "1", {}, False)
        self.assertIsInstance(cm.exception.__cause__, PortalBlocked)
        self.assertTrue(cm.exception.safe)
        self.assertIn("refused this browser", str(cm.exception))


class RefusedProfileTests(TestCase):
    """A profile the portal refused is set aside once, so the next run starts from a clean browser instead of being
    refused again for the same cookie. A profile that was not refused is never touched."""

    def _dir(self):
        import tempfile
        return tempfile.mkdtemp()

    def test_refused_profile_is_set_aside_once_and_an_untouched_one_is_left_alone(self):
        from quote_runner.regi_runner import refused_marker, rotate_refused_profile

        d = self._dir()
        profile = os.path.join(d, "chrome-profile")
        os.makedirs(profile)
        open(os.path.join(profile, "Cookies"), "w").close()
        self.assertFalse(rotate_refused_profile(profile))
        self.assertTrue(os.path.isdir(profile))
        open(refused_marker(profile), "w").close()
        self.assertTrue(rotate_refused_profile(profile))
        self.assertFalse(os.path.exists(profile))
        self.assertFalse(os.path.exists(refused_marker(profile)))
        self.assertTrue(any(n.startswith("chrome-profile-refused-") for n in os.listdir(d)))

    def _run(self, exc, profile_dir):
        from quote_runner.plugins import CarrierPlugin, register
        from quote_runner.regi_runner import run_job

        key = "prof-" + str(id(exc))[-6:]

        def run(page, req, u, p, otp, answers, spend, ask=None):
            raise exc
        register(CarrierPlugin(key, "Demo", "https://x", lambda r: (r, None), run))
        return run_job(FakeClient(), {"id": 12, "carrier": key, "username": "u", "request": {}},
                       lambda: RunnerProgramTests.Page(""), "pw", profile_dir=profile_dir)

    def test_the_marker_is_written_only_when_the_browser_itself_was_refused(self):
        from quote_runner.plugins import ChallengeDetected
        from quote_runner.regi_runner import refused_marker

        d = self._dir()
        profile = os.path.join(d, "chrome-profile")
        self.assertEqual(self._run(ChallengeDetected("The portal refused this browser.", safe=True, rotate=True), profile), "blocked")
        self.assertTrue(os.path.exists(refused_marker(profile)))
        d2 = self._dir()
        profile2 = os.path.join(d2, "chrome-profile")
        self.assertEqual(self._run(ChallengeDetected("captcha"), profile2), "blocked")
        self.assertFalse(os.path.exists(refused_marker(profile2)))


class AttachTests(TestCase):
    """The runner attaches to the Chrome window the agent opened. Each way that can fail stops with one plain
    sentence, and none of them turns the login off."""

    def _fake_playwright(self, pages=(), error=None):
        import types
        from unittest.mock import patch

        state = {"stopped": False, "closed": False}

        class Browser:
            def __init__(self, pages):
                self.contexts = [types.SimpleNamespace(pages=list(pages))]
            def close(self):
                state["closed"] = True

        class Chromium:
            def __init__(self):
                self.chromium = self  # PlaywrightPage reaches connect_over_cdp through .chromium
            def connect_over_cdp(self, url):
                if error:
                    raise error
                return Browser(pages)
            def stop(self):
                state["stopped"] = True
            def start(self):
                return self

        mod = types.ModuleType("playwright")
        sub = types.ModuleType("playwright.sync_api")
        sub.sync_playwright = lambda: Chromium()
        mod.sync_api = sub
        return patch.dict(sys.modules, {"playwright": mod, "playwright.sync_api": sub}), state

    def _tab(self, url):
        import types
        return types.SimpleNamespace(url=url, title=lambda: "Agent Home", inner_text=lambda sel: "Portfolio")

    def test_nothing_listening_is_one_plain_sentence(self):
        from core.quote_engine.adapters.playwright_page import ChromeNotListening, PlaywrightPage

        patcher, _ = self._fake_playwright(error=Exception("connect ECONNREFUSED 127.0.0.1:9222"))
        with patcher:
            with self.assertRaises(ChromeNotListening):
                PlaywrightPage(cdp_url="http://127.0.0.1:9222", portal_host="foragentsonly.com")

    def test_chrome_without_a_portal_tab_is_one_plain_sentence(self):
        from core.quote_engine.adapters.playwright_page import NoPortalTab, PlaywrightPage

        patcher, _ = self._fake_playwright(pages=[self._tab("https://mail.google.com/")])
        with patcher:
            with self.assertRaises(NoPortalTab):
                PlaywrightPage(cdp_url="http://127.0.0.1:9222", portal_host="foragentsonly.com")

    def test_the_portal_tab_is_the_one_driven_and_the_window_is_left_open(self):
        from core.quote_engine.adapters.playwright_page import PlaywrightPage

        portal = self._tab("https://www.foragentsonly.com/Home/")
        patcher, state = self._fake_playwright(pages=[self._tab("https://mail.google.com/"), portal])
        with patcher:
            page = PlaywrightPage(cdp_url="http://127.0.0.1:9222", portal_host="foragentsonly.com")
            self.assertTrue(page.attached)
            self.assertIs(page.page, portal)
            page.close()
        self.assertTrue(state["stopped"])       # disconnected
        self.assertFalse(state["closed"])       # his window stays open

    def _run(self, exc=None, stop=None):
        from quote_runner.plugins import CarrierPlugin, ChallengeDetected, register
        from quote_runner.regi_runner import RunnerStop, run_job

        key = "att-" + str(id(exc) or id(stop))[-6:]

        def run(page, req, u, p, otp, answers, spend, ask=None):
            raise exc
        register(CarrierPlugin(key, "Demo", "https://x", lambda r: (r, None), run))
        c = FakeClient()

        def factory():
            if stop:
                raise stop
            return RunnerProgramTests.Page("")
        return run_job(c, {"id": 21, "carrier": key, "username": "u", "request": {}}, factory, "",
                       needs_password=False), c

    def test_no_chrome_open_is_reported_as_failed_not_as_a_blocked_login(self):
        from quote_runner.regi_runner import RunnerStop

        state, c = self._run(stop=RunnerStop("Chrome is not open with the debugging port (http://127.0.0.1:9222)."))
        self.assertEqual(state, "failed")
        self.assertEqual(c.events[-1][0], "failed")
        self.assertIn("Chrome is not open", c.events[-1][1])

    def test_a_refused_browser_does_not_turn_the_login_off(self):
        from quote_runner.plugins import ChallengeDetected

        state, c = self._run(exc=ChallengeDetected("The portal refused this browser.", safe=True, locks_login=False))
        self.assertEqual(state, "failed")
        self.assertIn("refused this browser", c.events[-1][1])

    def test_a_real_challenge_still_blocks_and_locks(self):
        from quote_runner.plugins import ChallengeDetected

        state, c = self._run(exc=ChallengeDetected("captcha"))
        self.assertEqual(state, "blocked")
        self.assertEqual(c.events[-1][0], "blocked")


class ProgressiveUnlockTests(TestCase):
    """The portal's stop can be cleared by a person from the Progressive page, and only that stop is cleared."""

    def setUp(self):
        from .models import OrganizationMembership, Space

        self.org = Organization.objects.create(name="Unlock Org", city="NYC")
        Space.objects.create(organization=self.org, key="insurance", label="Insurance")
        self.owner = get_user_model().objects.create_user(username="unlock-owner", password="x")
        OrganizationMembership.objects.create(user=self.owner, organization=self.org,
                                              role=OrganizationMembership.Role.OWNER, is_active=True)
        self.client.force_login(self.owner)
        self.url = reverse("insurance-progressive")

    def _locked_credential(self):
        c = CarrierCredential.objects.create(organization=self.org, carrier_key="progressive", line="auto",
                                             username="agent1", enabled=False)
        c.set_password("pw")
        c.status = CarrierCredential.Status.LOCKED
        c.consecutive_failures = 3
        c.last_error = "The portal showed a challenge or lockout. Stopped."
        c.save()
        return c

    def test_a_person_can_turn_the_login_back_on(self):
        cred = self._locked_credential()
        r = self.client.post(self.url, {"unlock": "1"})
        self.assertEqual(r.status_code, 302)
        cred.refresh_from_db()
        self.assertTrue(cred.enabled)
        self.assertEqual(cred.status, CarrierCredential.Status.UNTESTED)
        self.assertEqual(cred.consecutive_failures, 0)
        self.assertEqual(cred.last_error, "")
        self.assertEqual(cred.username, "agent1")  # nothing else touched
        self.assertTrue(cred.has_password())

    def test_the_page_offers_the_button_only_when_it_is_locked(self):
        self.assertNotContains(self.client.get(self.url), "I checked the login, turn it back on")
        self._locked_credential()
        self.assertContains(self.client.get(self.url), "I checked the login, turn it back on")


class ProgressivePortalAddressTests(ProgressiveUnlockTests):
    """The stored portal address is https only: a plain-HTTP one is upgraded when it is saved."""

    def test_an_http_address_is_saved_as_https(self):
        self.client.post(self.url, {"username": "agent1", "portal_url": "http://www.foragentsonly.com/",
                                    "new_password": "pw", "enabled": "1"})
        cred = CarrierCredential.objects.get(organization=self.org, carrier_key="progressive")
        self.assertEqual(cred.portal_url, "https://www.foragentsonly.com/")

    def test_an_https_address_is_kept(self):
        self.client.post(self.url, {"username": "agent1", "portal_url": "https://www.foragentsonly.com/",
                                    "new_password": "pw", "enabled": "1"})
        cred = CarrierCredential.objects.get(organization=self.org, carrier_key="progressive")
        self.assertEqual(cred.portal_url, "https://www.foragentsonly.com/")


class ChromeLaunchTests(TestCase):
    """The runner starts the real chrome.exe with the debugging port (never a Playwright browser), and uses a window that
    is already listening instead of starting a second one."""

    def test_the_port_is_read_from_the_url(self):
        from quote_runner.chrome_launch import port_of

        self.assertEqual(port_of("http://127.0.0.1:9222"), "9222")
        self.assertEqual(port_of("http://127.0.0.1:9333"), "9333")
        self.assertEqual(port_of("http://127.0.0.1"), "9222")

    def test_port_answers_reads_the_devtools_endpoint(self):
        from unittest.mock import patch
        from quote_runner.chrome_launch import port_answers

        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with patch("quote_runner.chrome_launch.urllib.request.urlopen", lambda url, timeout=0: R()):
            self.assertTrue(port_answers("http://127.0.0.1:9222"))
        with patch("quote_runner.chrome_launch.urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertFalse(port_answers("http://127.0.0.1:9222"))

    def test_a_window_already_listening_is_used_and_nothing_is_started(self):
        from quote_runner.chrome_launch import start_chrome

        started = []
        self.assertFalse(start_chrome("http://127.0.0.1:9222", "/tmp/profile", "https://www.foragentsonly.com/",
                                      say=lambda *a: None, launch=started.append, answers=lambda url: True))
        self.assertEqual(started, [])

    def test_chrome_is_started_with_the_port_the_profile_and_the_portal(self):
        import tempfile
        from unittest.mock import patch
        from quote_runner.chrome_launch import start_chrome

        exe = os.path.join(tempfile.mkdtemp(), "chrome.exe")
        open(exe, "w").close()
        started, state = [], {"answered": False}

        def answers(url):
            return state["answered"]

        def launch(cmd):
            started.append(cmd)
            state["answered"] = True

        with patch.dict(os.environ, {"REGI_CHROME": exe}):
            made = start_chrome("http://127.0.0.1:9222", tempfile.mkdtemp(), "https://www.foragentsonly.com/",
                                say=lambda *a: None, launch=launch, answers=answers, sleep=lambda s: None)
        self.assertTrue(made)
        self.assertEqual(len(started), 1)
        cmd = started[0]
        self.assertEqual(cmd[0], exe)
        self.assertIn("--remote-debugging-port=9222", cmd)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in cmd))
        self.assertEqual(cmd[-1], "https://www.foragentsonly.com/")   # https, and the last argument
        self.assertNotIn("--enable-automation", cmd)

    def test_a_port_that_never_answers_is_reported(self):
        import tempfile
        from unittest.mock import patch
        from quote_runner.chrome_launch import ChromeNotStarted, start_chrome

        exe = os.path.join(tempfile.mkdtemp(), "chrome.exe")
        open(exe, "w").close()
        with patch.dict(os.environ, {"REGI_CHROME": exe}):
            with self.assertRaises(ChromeNotStarted):
                start_chrome("http://127.0.0.1:9222", tempfile.mkdtemp(), "https://www.foragentsonly.com/",
                             say=lambda *a: None, launch=lambda cmd: None, answers=lambda url: False,
                             wait_seconds=1, sleep=lambda s: None)

    def test_a_missing_chrome_is_named(self):
        from unittest.mock import patch
        from quote_runner.chrome_launch import ChromeMissing, chrome_exe

        with patch("quote_runner.chrome_launch.chrome_paths", lambda: []):
            with self.assertRaises(ChromeMissing):
                chrome_exe()

    def test_the_runner_starts_chrome_when_nothing_is_listening_then_attaches(self):
        from unittest.mock import patch
        from core.quote_engine.adapters.playwright_page import ChromeNotListening
        from quote_runner.regi_runner import attach_page

        calls, sentinel = [], object()

        class Page:
            def __init__(self, cdp_url=None, portal_host="", shots_dir=None):
                calls.append(("page", cdp_url, portal_host))
                if len([c for c in calls if c[0] == "page"]) == 1:
                    raise ChromeNotListening(cdp_url)

        def fake_start(url, profile, portal, say=print):
            calls.append(("chrome", url, profile, portal))
            return True

        with patch("core.quote_engine.adapters.playwright_page.PlaywrightPage", Page), \
                patch("quote_runner.chrome_launch.start_chrome", fake_start):
            page = attach_page({"cdp_url": "http://127.0.0.1:9222"}, "/tmp/shots", "http://www.foragentsonly.com/")
        self.assertIsInstance(page, Page)  # the second attach, on the Chrome that was just started
        chrome = [c for c in calls if c[0] == "chrome"]
        self.assertEqual(len(chrome), 1)
        self.assertTrue(chrome[0][2].endswith("chrome-hand"))            # its own profile
        self.assertEqual(chrome[0][3], "https://www.foragentsonly.com/")  # https, never plain http
        self.assertEqual(len([c for c in calls if c[0] == "page"]), 2)   # attach, start, attach again

    def test_manual_mode_still_says_what_to_do(self):
        from unittest.mock import patch
        from core.quote_engine.adapters.playwright_page import ChromeNotListening
        from quote_runner.regi_runner import RunnerStop, attach_page

        class Page:
            def __init__(self, **kw):
                raise ChromeNotListening(kw.get("cdp_url"))

        with patch("core.quote_engine.adapters.playwright_page.PlaywrightPage", Page):
            with self.assertRaises(RunnerStop) as cm:
                attach_page({}, "/tmp/shots", "https://www.foragentsonly.com/", auto=False)
        self.assertIn("Progressive shortcut", str(cm.exception))
