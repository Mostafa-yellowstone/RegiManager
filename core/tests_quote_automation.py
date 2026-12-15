"""n8n automation API. No carrier portal is contacted."""
import json
import os
import threading
from datetime import date

from cryptography.fernet import Fernet
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.carrier_credentials_models import CarrierCredential
from core.models import Organization
from core.quote_automation_models import AutomationService
from core.quote_engine_models import QuoteEngineJob, QuoteEngineRun, RunnerDevice
from core.quote_engine.lead_bridge import LINE_BY_TYPE
from core.insurance_quote_pipeline_models import InsuranceQuoteLead, InsuranceQuoteLeadVehicle


def setUpModule():
    os.environ["CARRIER_CRED_KEY"] = Fernet.generate_key().decode()


def tearDownModule():
    os.environ.pop("CARRIER_CRED_KEY", None)


SECRET = "portal-secret-xyz"
VIN = "1HGCM82633A004352"
DL = "A123456789012345678"
STREET = "12 Secret Hollow"
DOB = "1985-04-02"
OTP = "918273-otp-secret"


@override_settings(SECURE_SSL_REDIRECT=False, QUOTE_MIN_GAP_MINUTES=0, QUOTE_DAILY_CAP=15)
class QuoteAutomationApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Automation Org")
        self.other = Organization.objects.create(name="Other Org")
        self.cred = CarrierCredential.objects.create(
            organization=self.org, carrier_key="progressive", line="auto", label="main",
            username="agent1", password_on_runner=True, enabled=True, otp_email="codes@example.com",
        )
        self.cred.set_password(SECRET)
        self.cred.save()
        self.lead = self._lead()
        self.service, self.token = AutomationService.issue(self.org, "n8n")
        self.resolve_only, self.resolve_token = AutomationService.issue(self.org, "resolve", enqueue=False, status=False)
        self.status_only, self.status_token = AutomationService.issue(self.org, "status", resolve=False, enqueue=False)
        self.other_service, self.other_token = AutomationService.issue(self.other, "n8n")
        self.device, self.runner_token = RunnerDevice.issue(self.org, "office")
        RunnerDevice.objects.filter(pk=self.device.pk).update(last_seen_at=timezone.now())
        from core.quote_automation_policy import apply_policy_change, approve_coverage_template

        apply_policy_change(self.org, None, enabled=True, progressive_auto=True)
        approve_coverage_template(self.org, None, {
            "bi_pd": "25/50/25", "med_pay": 5000, "obel": 25000, "snapshot": "Do Not Participate",
            "coverage_type": "liability",
        })

    def _lead(self, **overrides):
        fields = dict(
            organization=self.org, client_name="Ann Lee", phone="(718) 623-0199", email="quote-secret@example.com",
            street_address=STREET, city="Brooklyn", state="NY", zip_code="11201",
            insurance_type="auto_personal", vin=VIN, vehicle_year="2018", vehicle_make="Honda",
            vehicle_model="Civic", dl_number=DL, date_of_birth=date(1985, 4, 2), gender="male",
            vehicle_ownership="owned",
        )
        fields.update(overrides)
        return InsuranceQuoteLead.objects.create(**fields)

    def _post(self, name, payload, token=None, idem=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token or self.token}"}
        if idem:
            headers["HTTP_IDEMPOTENCY_KEY"] = idem
        return self.client.post(
            reverse(name), data=json.dumps(payload), content_type="application/json", **headers,
        )

    def _body(self, **overrides):
        payload = {
            "request_id": "REGI-TEST-001",
            "quote_lead_id": self.lead.id,
            "carrier": "progressive",
            "insurance_type": "auto_personal",
        }
        payload.update(overrides)
        return payload

    def _codes(self, response):
        return {row["code"] for row in response.json().get("errors", [])}

    def test_valid_context_resolution(self):
        found = self._post("automation-quote-resolve", self._body())
        self.assertEqual(found.status_code, 200)
        body = found.json()
        self.assertTrue(body["ready"])
        self.assertEqual(body["line_of_business"], "auto")
        self.assertEqual(body["carrier"]["registered"], True)
        self.assertTrue(body["carrier"]["eligible"])
        self.assertTrue(body["carrier"]["implemented"])
        self.assertTrue(body["carrier"]["credential_enabled"])
        self.assertTrue(body["carrier"]["runner_available"])
        self.assertTrue(body["carrier"]["spend_gate"])
        self.assertEqual(body["errors"], [])
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_missing_and_invalid_authentication(self):
        naked = self.client.post(reverse("automation-quote-resolve"), data="{}", content_type="application/json")
        self.assertEqual(naked.status_code, 401)
        wrong = self._post("automation-quote-resolve", self._body(), token="rga_not-a-real-token")
        self.assertEqual(wrong.status_code, 401)
        voice = self._post("automation-quote-resolve", self._body(), token="test-voice-key")
        self.assertEqual(voice.status_code, 401)
        runner = self._post("automation-quote-resolve", self._body(), token=self.runner_token)
        self.assertEqual(runner.status_code, 401)

    def test_disabled_service_is_rejected(self):
        self.service.revoke()
        found = self._post("automation-quote-resolve", self._body())
        self.assertEqual(found.status_code, 401)

    def test_insufficient_permissions(self):
        resolve = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, token=self.resolve_token, idem="perm-1")
        self.assertEqual(resolve.status_code, 403)
        self.assertEqual(resolve.json()["code"], "permission_denied")
        status = self.client.get(reverse("automation-quote-job-status", args=[1]), HTTP_AUTHORIZATION=f"Bearer {self.resolve_token}")
        self.assertEqual(status.status_code, 403)
        read = self._post("automation-quote-resolve", self._body(), token=self.status_token)
        self.assertEqual(read.status_code, 403)

    def test_cross_organization_lead_is_hidden(self):
        found = self._post("automation-quote-resolve", self._body(), token=self.other_token)
        self.assertEqual(found.status_code, 404)
        self.assertEqual(found.json()["code"], "quote_lead_not_found")

    def test_invalid_lead_id(self):
        found = self._post("automation-quote-resolve", self._body(quote_lead_id=999999))
        self.assertEqual(found.status_code, 404)

    def test_client_id_alone_is_rejected(self):
        payload = self._body()
        payload.pop("quote_lead_id")
        payload["client_id"] = 5
        found = self._post("automation-quote-resolve", payload)
        self.assertEqual(found.status_code, 400)
        self.assertEqual(found.json()["code"], "quote_lead_id_required")

    def test_unsupported_carrier(self):
        found = self._post("automation-quote-resolve", self._body(carrier="geico"))
        self.assertEqual(found.status_code, 200)
        self.assertFalse(found.json()["ready"])
        self.assertIn("unsupported_carrier", self._codes(found))
        self.assertFalse(found.json()["carrier"]["registered"])

    def test_unsupported_insurance_type(self):
        self.lead.insurance_type = "home_owners"
        self.lead.save(update_fields=["insurance_type"])
        found = self._post("automation-quote-resolve", self._body(insurance_type="home_owners"))
        self.assertFalse(found.json()["ready"])
        self.assertIn("unsupported_insurance_type", self._codes(found))
        self.assertNotIn("home_owners", LINE_BY_TYPE)

    def test_insurance_type_mismatch(self):
        found = self._post("automation-quote-resolve", self._body(insurance_type="commercial_auto"))
        self.assertEqual(found.status_code, 409)
        self.assertEqual(found.json()["code"], "insurance_type_mismatch")

    def test_commercial_auto_is_registered_but_not_executable(self):
        self.lead.insurance_type = "commercial_auto"
        self.lead.save(update_fields=["insurance_type"])
        found = self._post("automation-quote-resolve", self._body(insurance_type="commercial_auto"))
        self.assertFalse(found.json()["carrier"]["implemented"])
        self.assertIn("execution_not_implemented", self._codes(found))

    def test_missing_quote_information(self):
        self.lead.phone = ""
        self.lead.date_of_birth = None
        self.lead.vin = ""
        self.lead.gender = ""
        self.lead.save()
        found = self._post("automation-quote-resolve", self._body())
        self.assertFalse(found.json()["ready"])
        self.assertIn("dob_invalid", self._codes(found))
        self.assertIn("vin_missing", self._codes(found))
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="missing-1")
        self.assertEqual(queued.status_code, 422)
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_carrier_eligibility_failure(self):
        InsuranceQuoteLeadVehicle.objects.bulk_create([
            InsuranceQuoteLeadVehicle(lead=self.lead, vin=f"2HGCM82633A{i:06d}", year="2018", make="Honda", model="Civic")
            for i in range(99)
        ])
        found = self._post("automation-quote-resolve", self._body())
        self.assertIn("carrier_ineligible", self._codes(found))
        self.assertFalse(found.json()["carrier"]["eligible"])

    def test_disabled_credential(self):
        self.cred.enabled = False
        self.cred.save(update_fields=["enabled"])
        found = self._post("automation-quote-resolve", self._body())
        self.assertFalse(found.json()["carrier"]["credential_enabled"])
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="cred-off")
        self.assertEqual(queued.status_code, 409)
        self.assertEqual(queued.json()["error"], "credential_unavailable")
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_locked_credential(self):
        self.cred.status = CarrierCredential.Status.LOCKED
        self.cred.save(update_fields=["status"])
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="cred-lock")
        self.assertEqual(queued.status_code, 409)
        self.assertEqual(queued.json()["error"], "credential_locked")
        self.assertTrue(queued.json()["carrier"]["credential_locked"])
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_runner_offline(self):
        RunnerDevice.objects.filter(pk=self.device.pk).update(last_seen_at=None)
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="offline")
        self.assertEqual(queued.status_code, 409)
        self.assertEqual(queued.json()["error"], "runner_offline")

    def test_pacing_gap_daily_and_active_run(self):
        other = self._lead(client_name="Pace Other", phone="(718) 623-0188", email="pace@example.com", street_address="44 Other St")
        QuoteEngineJob.objects.create(lead=other, credential=self.cred, carrier_key="progressive", status="done")
        with self.settings(QUOTE_MIN_GAP_MINUTES=5):
            gap = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="gap")
        self.assertEqual(gap.status_code, 409)
        self.assertEqual(gap.json()["error"], "pacing_gap")
        with self.settings(QUOTE_MIN_GAP_MINUTES=0, QUOTE_DAILY_CAP=1):
            daily = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="daily")
        self.assertEqual(daily.status_code, 409)
        self.assertEqual(daily.json()["error"], "pacing_daily")
        QuoteEngineJob.objects.update(status="running")
        with self.settings(QUOTE_MIN_GAP_MINUTES=0, QUOTE_DAILY_CAP=15):
            active = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="active")
        self.assertEqual(active.status_code, 409)
        self.assertEqual(active.json()["error"], "pacing_active")
        self.assertEqual(QuoteEngineJob.objects.count(), 1)

    def test_duplicate_request_returns_the_same_job(self):
        payload = {**self._body(), "authorize_execution": True}
        first = self._post("automation-quote-job-create", payload, idem="same-key")
        second = self._post("automation-quote-job-create", payload, idem="same-key")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["idempotent_replay"])
        self.assertEqual(first.json()["job_id"], second.json()["job_id"])
        self.assertEqual(QuoteEngineJob.objects.count(), 1)

    def test_conflicting_idempotency_key_is_rejected(self):
        payload = {**self._body(), "authorize_execution": True}
        first = self._post("automation-quote-job-create", payload, idem="clash")
        self.assertEqual(first.status_code, 201)
        other = self._post("automation-quote-job-create", {**payload, "request_id": "REGI-TEST-002"}, idem="clash")
        self.assertEqual(other.status_code, 409)
        self.assertEqual(other.json()["code"], "idempotency_conflict")
        self.assertEqual(QuoteEngineJob.objects.count(), 1)

    def test_unauthorized_execution_does_not_queue(self):
        queued = self._post("automation-quote-job-create", self._body(), idem="no-auth")
        self.assertEqual(queued.status_code, 403)
        self.assertEqual(queued.json()["code"], "execution_not_authorized")
        self.assertEqual(QuoteEngineJob.objects.count(), 0)

    def test_job_status_and_cross_organization_rejection(self):
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="status-1")
        job_id = queued.json()["job_id"]
        QuoteEngineJob.objects.filter(pk=job_id).update(status="waiting_otp", otp_code_enc=OTP, message=STREET)
        found = self.client.get(
            reverse("automation-quote-job-status", args=[job_id]),
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["status"], "waiting_otp")
        self.assertEqual(found.json()["human_action"], "otp")
        self.assertFalse(found.json()["spend_approved"])
        hidden = self.client.get(
            reverse("automation-quote-job-status", args=[job_id]),
            HTTP_AUTHORIZATION=f"Bearer {self.other_token}",
        )
        self.assertEqual(hidden.status_code, 404)

    def test_spend_is_never_approved_by_the_api(self):
        queued = self._post(
            "automation-quote-job-create",
            {**self._body(), "authorize_execution": True, "spend_approved": True},
            idem="spend",
        )
        self.assertEqual(queued.status_code, 201)
        self.assertFalse(queued.json()["spend_approved"])
        self.assertFalse(QuoteEngineJob.objects.get().spend_approved)

    def test_responses_do_not_leak_sensitive_values(self):
        found = self._post("automation-quote-resolve", self._body())
        text = found.content.decode()
        for secret in (SECRET, VIN, DL, STREET, DOB, "quote-secret@example.com", "7186230199"):
            self.assertNotIn(secret, text)
        queued = self._post("automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="leak")
        QuoteEngineJob.objects.filter(pk=queued.json()["job_id"]).update(otp_code_enc=OTP, payload_enc=SECRET, message=STREET)
        status = self.client.get(
            reverse("automation-quote-job-status", args=[queued.json()["job_id"]]),
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        shown = status.content.decode()
        for secret in (SECRET, VIN, DL, STREET, OTP, "quote-secret@example.com"):
            self.assertNotIn(secret, shown)

    def test_indicative_results_are_not_final_quotes(self):
        run = QuoteEngineRun.objects.create(lead=self.lead, line_of_business="auto", results=[
            {"carrier": "Progressive", "status": "quoted", "indicative": True, "premium_term": "1200.55", "detail": STREET, "quote_ref": "Q1"},
            {"carrier": "Progressive", "status": "quoted", "indicative": False, "premium_term": "9999.00", "detail": DL, "quote_ref": "Q2"},
        ])
        job = QuoteEngineJob.objects.create(lead=self.lead, status="done", carrier_key="progressive", run=run, credential=self.cred)
        found = self.client.get(reverse("automation-quote-job-status", args=[job.id]), HTTP_AUTHORIZATION=f"Bearer {self.token}")
        rows = found.json()["results"]
        self.assertTrue(rows[0]["indicative"])
        self.assertFalse(rows[0]["final"])
        self.assertFalse(rows[1]["indicative"])
        self.assertTrue(rows[1]["final"])
        shown = found.content.decode()
        self.assertNotIn("1200.55", shown)
        self.assertNotIn("9999.00", shown)
        self.assertNotIn(STREET, shown)
        self.assertNotIn(DL, shown)

    def test_verification_is_one_use_and_hides_the_code(self):
        from datetime import timedelta
        from unittest.mock import patch
        job = QuoteEngineJob.objects.create(
            lead=self.lead, status="waiting_otp", carrier_key="progressive", credential=self.cred,
            automatic=True, lease_expires_at=timezone.now() + timedelta(minutes=10),
        )
        url = reverse("automation-quote-job-verification", args=[job.id])
        with patch("quote_runner.gmail_otp.read_authorized_code", return_value="482913") as reader:
            first = self.client.post(url, data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}")
            self.assertEqual(first.status_code, 200)
            self.assertTrue(first.json()["accepted"])
            self.assertTrue(first.json()["stored"])
            self.assertFalse(first.json()["duplicate"])
            self.assertNotIn("482913", first.content.decode())
            job.refresh_from_db()
            from core.carrier_credentials_models import decrypt_secret
            self.assertEqual(decrypt_secret(job.otp_code_enc), "482913")
            again = self.client.post(url, data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}")
            self.assertTrue(again.json()["duplicate"])
            self.assertEqual(reader.call_count, 1)
        pending_job = QuoteEngineJob.objects.create(
            lead=self.lead, status="waiting_otp", carrier_key="progressive", automatic=True,
            lease_expires_at=timezone.now() + timedelta(minutes=10),
        )
        with patch("quote_runner.gmail_otp.read_authorized_code", return_value=None):
            pending = self.client.post(
                reverse("automation-quote-job-verification", args=[pending_job.id]),
                data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}",
            )
        self.assertEqual(pending.status_code, 409)
        self.assertFalse(pending.json()["accepted"])
        self.assertEqual(pending.json()["code"], "verification_pending")
        self.assertNotIn("482913", pending.content.decode())
        other = self.client.post(url, data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.other_token}")
        self.assertEqual(other.status_code, 404)
        QuoteEngineJob.objects.filter(pk=job.id).update(status="blocked")
        blocked = QuoteEngineJob.objects.create(
            lead=self.lead, status="blocked", carrier_key="progressive", automatic=True,
            lease_expires_at=timezone.now() + timedelta(minutes=10),
        )
        refused = self.client.post(
            reverse("automation-quote-job-verification", args=[blocked.id]),
            data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(refused.json()["code"], "carrier_refused")
        expired = QuoteEngineJob.objects.create(
            lead=self.lead, status="waiting_otp", carrier_key="progressive", automatic=True,
            lease_expires_at=timezone.now() + timedelta(minutes=10),
            otp_verification_requested_at=timezone.now() - timedelta(minutes=11),
        )
        late = self.client.post(
            reverse("automation-quote-job-verification", args=[expired.id]),
            data=json.dumps({"authorize": True}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(late.json()["code"], "verification_expired")

    def test_oversized_body_is_rejected(self):
        raw = json.dumps({"request_id": "X" * 20000})
        response = self.client.post(
            reverse("automation-quote-resolve"), data=raw, content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(response.status_code, 413)


@override_settings(SECURE_SSL_REDIRECT=False, QUOTE_MIN_GAP_MINUTES=0, QUOTE_DAILY_CAP=15)
class QuoteAutomationConcurrencyTests(TransactionTestCase):
    def test_concurrent_same_key_creates_one_job(self):
        org = Organization.objects.create(name="Concurrent Org")
        cred = CarrierCredential.objects.create(
            organization=org, carrier_key="progressive", line="auto", label="main",
            username="agent1", password_on_runner=True, enabled=True,
        )
        lead = InsuranceQuoteLead.objects.create(
            organization=org, client_name="Ann Lee", phone="(718) 623-0199", email="a@b.co",
            street_address="10 Main St", city="Brooklyn", state="NY", zip_code="11201",
            insurance_type="auto_personal", vin=VIN, vehicle_year="2018", vehicle_make="Honda",
            vehicle_model="Civic", dl_number="123456789", date_of_birth=date(1985, 4, 2), gender="male",
            vehicle_ownership="owned",
        )
        _service, token = AutomationService.issue(org, "n8n")
        device, _runner = RunnerDevice.issue(org, "office")
        RunnerDevice.objects.filter(pk=device.pk).update(last_seen_at=timezone.now())
        from core.quote_automation_policy import apply_policy_change, approve_coverage_template

        apply_policy_change(org, None, enabled=True, progressive_auto=True)
        approve_coverage_template(org, None, {
            "bi_pd": "25/50/25", "med_pay": 5000, "obel": 25000, "snapshot": "Do Not Participate",
            "coverage_type": "liability",
        })
        payload = json.dumps({
            "request_id": "REGI-CONCURRENT",
            "quote_lead_id": lead.id,
            "carrier": "progressive",
            "insurance_type": "auto_personal",
            "authorize_execution": True,
        })
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def hit():
            from django.db import connection
            client = Client()
            try:
                barrier.wait(5)
                results.append(client.post(
                    reverse("automation-quote-job-create"), data=payload, content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_IDEMPOTENCY_KEY="concurrent-key",
                ))
            except Exception as exc:
                errors.append(repr(exc))
            finally:
                connection.close()

        threads = [threading.Thread(target=hit), threading.Thread(target=hit)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2, [getattr(item, "status_code", None) for item in results])
        self.assertEqual(QuoteEngineJob.objects.filter(credential=cred).count(), 1)
        follow = Client().post(
            reverse("automation-quote-job-create"), data=payload, content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}", HTTP_IDEMPOTENCY_KEY="concurrent-key",
        )
        self.assertIn(follow.status_code, (200, 201), follow.content[:800])
        job_id = follow.json()["job_id"]
        for item in results:
            self.assertIn(item.status_code, (200, 201, 409), item.content[:800])
            if item.status_code in (200, 201):
                self.assertEqual(item.json()["job_id"], job_id)
            else:
                self.assertIn(item.json().get("code"), {"idempotency_busy", "pacing_active", "not_queued"})


@override_settings(SECURE_SSL_REDIRECT=False, QUOTE_MIN_GAP_MINUTES=0, QUOTE_DAILY_CAP=15, AUTOMATION_TRIGGER_EAGER=True)
class QuoteAutomationPolicyTests(QuoteAutomationApiTests):
    def setUp(self):
        super().setUp()
        os.environ["N8N_QUOTE_INTAKE_URL"] = "https://automation.regimanager.com/webhook/regi/v1/quotes/intake"
        os.environ["N8N_QUOTE_INTAKE_KEY"] = "test-gateway-key"

    def tearDown(self):
        os.environ.pop("N8N_QUOTE_INTAKE_URL", None)
        os.environ.pop("N8N_QUOTE_INTAKE_KEY", None)
        super().tearDown()

    def _enable(self, *, enabled=True, carrier=True, when=None):
        from core.quote_automation_models import QuoteAutomationPolicy
        from core.quote_automation_policy import policy_for

        policy = policy_for(self.org)
        policy.enabled = enabled
        policy.enabled_at = when or timezone.now()
        policy.save(update_fields=["enabled", "enabled_at", "updated_at"])
        policy.carriers.filter(carrier_key="progressive", line_of_business="auto").update(enabled=carrier)
        return QuoteAutomationPolicy.objects.get(pk=policy.pk)

    def test_automatic_execution_when_policy_enabled(self):
        found = self._post("automation-quote-resolve", self._body())
        self.assertTrue(found.json()["automatic_execution_ready"])
        self.assertTrue(found.json()["policy_authorized"])
        created = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="policy-on",
        )
        self.assertEqual(created.status_code, 201, created.content[:800])
        self.assertFalse(created.json()["spend_approved"])

    def test_disabled_global_and_carrier_automation(self):
        self._enable(enabled=False, carrier=True)
        off = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="global-off",
        )
        self.assertEqual(off.status_code, 403)
        self.assertEqual(off.json()["code"], "automation_disabled")
        self._enable(enabled=True, carrier=False)
        carrier = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="carrier-off",
        )
        self.assertEqual(carrier.status_code, 403)
        self.assertEqual(carrier.json()["code"], "carrier_automation_disabled")

    def test_kill_switch_blocks_a_new_job(self):
        from core.quote_automation_policy import apply_policy_change

        apply_policy_change(self.org, None, enabled=False, progressive_auto=False)
        blocked = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="killed",
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["code"], "automation_disabled")

    def test_authorize_flag_is_not_enough(self):
        self._enable(enabled=False)
        blocked = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="flag-only",
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertNotEqual(blocked.json()["code"], "execution_not_authorized")

    def test_completed_lead_is_not_requeued(self):
        self.lead.stage = "quoted"
        self.lead.save(update_fields=["stage"])
        blocked = self._post(
            "automation-quote-job-create", {**self._body(), "authorize_execution": True}, idem="done-lead",
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "quote_completed")
        self.assertEqual(QuoteEngineJob.objects.filter(lead=self.lead).count(), 0)

    def test_historical_lead_is_not_triggered(self):
        from datetime import timedelta
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import evaluate_and_dispatch

        self._enable(when=timezone.now() + timedelta(days=1))
        evaluate_and_dispatch(self.lead.id)
        self.assertEqual(QuoteAutomationOutbox.objects.filter(lead=self.lead).count(), 0)

    def test_duplicate_trigger_sends_once(self):
        from unittest.mock import patch
        from datetime import timedelta
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import evaluate_and_dispatch

        self._enable(when=timezone.now() - timedelta(days=1))
        sent = []

        class Response:
            status = 202
            def read(self, _n=0):
                return b"{}"
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def capture(request, timeout=20):
            sent.append(json.loads(request.data.decode()))
            return Response()

        with patch("urllib.request.urlopen", side_effect=capture):
            evaluate_and_dispatch(self.lead.id)
            evaluate_and_dispatch(self.lead.id)
        self.assertEqual(QuoteAutomationOutbox.objects.filter(lead=self.lead).count(), 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(set(sent[0]), {"request_id", "quote_lead_id", "carrier", "insurance_type"})
        blob = json.dumps(sent[0])
        self.assertNotIn(VIN, blob)
        self.assertNotIn(DL, blob)
        self.assertNotIn(STREET, blob)
        self.assertNotIn("test-gateway-key", blob)
        row = QuoteAutomationOutbox.objects.get(lead=self.lead)
        self.assertEqual(row.status, "pending")
        self.assertEqual(row.last_error, "ack_not_durable")

    def test_failed_dispatch_is_not_retried(self):
        from unittest.mock import patch
        from datetime import timedelta
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import evaluate_and_dispatch

        self._enable(when=timezone.now() - timedelta(days=1))
        with patch("urllib.request.urlopen", side_effect=OSError("down")):
            evaluate_and_dispatch(self.lead.id)
            evaluate_and_dispatch(self.lead.id)
        row = QuoteAutomationOutbox.objects.get(lead=self.lead)
        self.assertEqual(row.status, "pending")
        self.assertEqual(row.attempt_count, 1)
        self.assertEqual(row.last_error, "intake_unreachable")
        self.assertNotIn(VIN, row.last_error)

    def test_unauthorized_policy_change(self):
        from django.contrib.auth import get_user_model
        from core.models import OrganizationMembership
        from core.quote_automation_models import QuoteAutomationPolicy

        user = get_user_model().objects.create_user("quote-agent", password="local-pass")
        OrganizationMembership.objects.create(
            user=user, organization=self.org, role=OrganizationMembership.Role.AGENT,
            can_deal_with_insurance=True, is_active=True,
        )
        QuoteAutomationPolicy.objects.filter(organization=self.org).update(enabled=False)
        client = Client()
        client.force_login(user)
        response = client.post(reverse("quote-automation-settings"), {"enabled": "1", "progressive_auto": "1"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(QuoteAutomationPolicy.objects.get(organization=self.org).enabled)

    def test_owner_saves_the_switch_without_quoting_existing_leads(self):
        from datetime import timedelta
        from django.contrib.auth import get_user_model
        from core.models import OrganizationMembership
        from core.quote_automation_models import QuoteAutomationOutbox, QuoteAutomationPolicy

        owner = get_user_model().objects.create_user("quote-owner", password="local-pass")
        OrganizationMembership.objects.create(
            user=owner, organization=self.org, role=OrganizationMembership.Role.OWNER, is_active=True,
        )
        QuoteAutomationPolicy.objects.filter(organization=self.org).update(
            enabled=False, enabled_at=timezone.now() - timedelta(days=2),
        )
        client = Client()
        client.force_login(owner)
        page = client.get(reverse("quote-automation-settings"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Progressive personal auto")
        saved = client.post(reverse("quote-automation-settings"), {"enabled": "1", "progressive_auto": "1"})
        self.assertEqual(saved.status_code, 302)
        self.assertTrue(QuoteAutomationPolicy.objects.get(organization=self.org).enabled)
        self.assertEqual(QuoteAutomationOutbox.objects.filter(organization=self.org).count(), 0)

    def test_owner_approves_coverage_from_the_settings_page(self):
        from django.contrib.auth import get_user_model
        from core.models import OrganizationMembership
        from core.quote_automation_models import QuoteAutomationPolicy

        owner = get_user_model().objects.create_user("quote-owner-coverage", password="local-pass")
        OrganizationMembership.objects.create(
            user=owner, organization=self.org, role=OrganizationMembership.Role.OWNER, is_active=True,
        )
        client = Client()
        client.force_login(owner)
        saved = client.post(reverse("quote-automation-settings"), {
            "bi_pd": "25/50/25", "med_pay": "5000", "obel": "25000", "snapshot": "Do Not Participate",
            "coverage_type": "liability",
        })
        self.assertEqual(saved.status_code, 302)
        policy = QuoteAutomationPolicy.objects.get(organization=self.org)
        self.assertIsNotNone(policy.coverage_template_approved_at)
        self.assertEqual(policy.coverage_template["coverage_type"], "liability")
        self.assertNotIn("deductible_comp", policy.coverage_template)

    def test_incomplete_or_unsupported_lead_is_not_dispatched(self):
        from datetime import timedelta
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import evaluate_and_dispatch

        self._enable(when=timezone.now() - timedelta(days=1))
        self.lead.gender = ""
        self.lead.save(update_fields=["gender"])
        evaluate_and_dispatch(self.lead.id)
        self.lead.gender = "male"
        self.lead.insurance_type = "home_owners"
        self.lead.save(update_fields=["gender", "insurance_type"])
        evaluate_and_dispatch(self.lead.id)
        self.assertEqual(QuoteAutomationOutbox.objects.filter(lead=self.lead).count(), 0)

    def test_trigger_waits_until_commit(self):
        from datetime import timedelta
        from unittest.mock import patch
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import schedule_auto_quote

        self._enable(when=timezone.now() - timedelta(days=1))
        with patch("urllib.request.urlopen", side_effect=OSError("down")):
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                schedule_auto_quote(self.lead.id)
            self.assertEqual(len(callbacks), 1)
            self.assertEqual(QuoteAutomationOutbox.objects.filter(lead=self.lead).count(), 1)
            callbacks[0]()
        self.assertEqual(QuoteAutomationOutbox.objects.get(lead=self.lead).status, "pending")

    def test_delivery_retries_then_stops(self):
        from datetime import timedelta
        from unittest.mock import patch
        import urllib.error
        from core.quote_automation_dispatch import dispatch_due
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_policy import evaluate_and_dispatch

        self._enable(when=timezone.now() - timedelta(days=1))
        import io
        denied = urllib.error.HTTPError(
            "https://automation.example/hook", 401, "no", {"content-type": "text/plain"}, io.BytesIO(b""),
        )
        with patch("urllib.request.urlopen", side_effect=denied):
            evaluate_and_dispatch(self.lead.id)
        row = QuoteAutomationOutbox.objects.get(lead=self.lead)
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.last_error, "auth_rejected")
        with patch("urllib.request.urlopen") as opened:
            dispatch_due(lead_id=self.lead.id)
        opened.assert_not_called()

    def test_exhausted_network_retries_fail_closed(self):
        from datetime import timedelta
        from unittest.mock import patch
        from core.quote_automation_models import QuoteAutomationOutbox
        from core.quote_automation_dispatch import dispatch_due

        self._enable(when=timezone.now() - timedelta(days=1))
        QuoteAutomationOutbox.objects.create(
            organization=self.org, lead=self.lead, request_id=f"auto-{self.lead.id}-1",
            idempotency_key=f"lead-{self.lead.id}-progressive-auto-1",
            carrier="progressive", insurance_type="auto_personal",
        )
        QuoteAutomationOutbox.objects.filter(lead=self.lead).update(
            attempt_count=5, next_attempt_at=timezone.now() - timedelta(seconds=1), lease_expires_at=None,
        )
        with patch("urllib.request.urlopen", side_effect=OSError("down")):
            dispatch_due(lead_id=self.lead.id)
        row = QuoteAutomationOutbox.objects.get(lead=self.lead)
        self.assertEqual(row.status, "failed")
        self.assertEqual(row.attempt_count, 6)
        self.assertEqual(row.last_error, "intake_unreachable")

    def test_ack_requires_a_real_job_and_is_idempotent(self):
        from core.quote_automation_models import AutomationIdempotencyKey, QuoteAutomationOutbox

        QuoteAutomationOutbox.objects.create(
            organization=self.org, lead=self.lead, request_id="auto-ack-1", idempotency_key="lead-ack-1",
            carrier="progressive", insurance_type="auto_personal",
        )
        empty = self._post("automation-quote-event-ack", {"accepted": True, "request_id": "auto-ack-1"})
        self.assertEqual(empty.status_code, 409)
        self.assertEqual(QuoteAutomationOutbox.objects.get(request_id="auto-ack-1").status, "pending")
        job = QuoteEngineJob.objects.create(
            lead=self.lead, status="queued", carrier_key="progressive", credential=self.cred, automatic=True,
        )
        AutomationIdempotencyKey.objects.create(
            service=self.service, key="auto-ack-1", payload_hash="abc", job=job,
        )
        acked = self._post("automation-quote-event-ack", {"accepted": True, "request_id": "auto-ack-1", "job_id": job.id})
        self.assertEqual(acked.status_code, 200, acked.content[:400])
        self.assertEqual(QuoteAutomationOutbox.objects.get(request_id="auto-ack-1").status, "sent")
        again = self._post("automation-quote-event-ack", {"accepted": True, "request_id": "auto-ack-1", "job_id": job.id})
        self.assertTrue(again.json()["duplicate"])

    def test_kill_switch_stops_unclaimed_automatic_jobs_only(self):
        from core.quote_automation_policy import apply_policy_change
        from core.quote_engine.runner_queue import claim_next

        automatic = QuoteEngineJob.objects.create(
            lead=self.lead, status="queued", carrier_key="progressive", credential=self.cred, automatic=True,
            message=VIN,
        )
        other = self._lead(client_name="Manual Person", phone="(718) 623-0177", email="manual@example.com")
        manual = QuoteEngineJob.objects.create(
            lead=other, status="queued", carrier_key="progressive", credential=self.cred, automatic=False,
        )
        apply_policy_change(self.org, None, enabled=False, progressive_auto=False)
        automatic.refresh_from_db()
        manual.refresh_from_db()
        self.assertEqual(automatic.status, "failed")
        self.assertEqual(automatic.payload_enc, "")
        self.assertNotIn(VIN, automatic.message)
        self.assertEqual(manual.status, "queued")
        claimed = claim_next(self.device)
        self.assertEqual(claimed["id"], manual.id)
        self.assertFalse(claimed["spend_approved"])

    def test_attention_notice_is_deduped_and_has_no_customer_data(self):
        from django.contrib.auth import get_user_model
        from core.models import Notification, OrganizationMembership
        from core.quote_automation_notify import notify_job_attention

        owner = get_user_model().objects.create_user("quote-owner-notice", password="local-pass")
        OrganizationMembership.objects.create(
            user=owner, organization=self.org, role=OrganizationMembership.Role.OWNER, is_active=True,
        )
        job = QuoteEngineJob.objects.create(
            lead=self.lead, status="waiting_otp", carrier_key="progressive", credential=self.cred,
            automatic=True, message=VIN, otp_code_enc=OTP,
        )
        self.assertEqual(notify_job_attention(job), 1)
        self.assertEqual(notify_job_attention(job), 0)
        note = Notification.objects.get(event_type="quote_job_action")
        self.assertEqual(note.user_id, owner.id)
        self.assertIn(f"/dashboard/insurance-quotes/{self.lead.id}/quote-engine/", note.action_url)
        blob = f"{note.title} {note.message} {note.action_url} {note.data}"
        self.assertNotIn(VIN, blob)
        self.assertNotIn(OTP, blob)
        self.assertNotIn(STREET, blob)
        found = self.client.post(
            reverse("automation-quote-job-attention", args=[job.id]),
            data=json.dumps({"action": "otp"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(found.status_code, 200, found.content[:400])
        self.assertFalse(found.json()["created"])
        self.assertEqual(Notification.objects.filter(event_type="quote_job_action").count(), 1)

    def test_watch_list_is_org_scoped_and_omits_secrets(self):
        job = QuoteEngineJob.objects.create(
            lead=self.lead, status="queued", carrier_key="progressive", credential=self.cred,
            automatic=True, message=STREET,
        )
        QuoteEngineJob.objects.create(
            lead=self.lead, status="queued", carrier_key="progressive", credential=self.cred, automatic=False,
        )
        found = self.client.get(
            reverse("automation-quote-job-create") + "?scope=watch&limit=50",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )
        self.assertEqual(found.status_code, 200, found.content[:400])
        body = found.json()
        self.assertEqual([row["job_id"] for row in body["jobs"]], [job.id])
        shown = found.content.decode()
        self.assertNotIn(STREET, shown)
        self.assertNotIn(VIN, shown)
        hidden = self.client.get(
            reverse("automation-quote-job-create"),
            HTTP_AUTHORIZATION=f"Bearer {self.other_token}",
        )
        self.assertEqual(hidden.json()["jobs"], [])
