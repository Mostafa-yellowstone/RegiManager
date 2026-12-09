"""The office checks a quote by itself and only then lets the portal start."""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from core.hq_quote_relay import attach_portal_job, open_quote_relay, relay_snapshot
from core.insurance_quote_pipeline_models import InsuranceQuoteLeadDriver
from core.models import InsuranceQuoteLead, Organization
from core.quote_engine_models import QuoteEngineJob


class QuoteRelayTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Relay Org", city="Brooklyn", state="NY")
        self.user = get_user_model().objects.create_user(username="relay_owner", password="pass")

    def lead(self, **extra):
        fields = dict(
            organization=self.org,
            client_name="Nour Ali",
            phone="7185550100",
            street_address="12 Main St",
            city="Brooklyn",
            state="NY",
            zip_code="11201",
            insurance_type="auto_personal",
            vin="1HGCM82633A004352",
            vehicle_year="2003",
            vehicle_make="Honda",
            vehicle_model="Accord",
            dl_number="D1234567",
            date_of_birth=date(1985, 4, 2),
            vehicle_ownership="owned",
        )
        fields.update(extra)
        return InsuranceQuoteLead.objects.create(**fields)

    def test_two_drivers_keep_the_portal_closed(self):
        lead = self.lead()
        InsuranceQuoteLeadDriver.objects.create(lead=lead, full_name="Sam Driver")
        relay = open_quote_relay(self.org, lead, self.user)
        self.assertTrue(relay.blocked)
        self.assertEqual(relay.status, "stopped")
        self.assertIn("2 drivers", relay.brief)
        self.assertIn("portal was not started", relay.brief.lower())
        self.assertNotIn("D1234567", relay.brief)
        self.assertNotIn("1HGCM82633A004352", relay.brief)

    def test_a_clean_file_hands_itself_to_the_portal_and_calls_when_it_finishes(self):
        lead = self.lead()
        relay = open_quote_relay(self.org, lead, self.user)
        self.assertFalse(relay.blocked)
        self.assertEqual(
            [step["title"] for step in relay.steps],
            [
                "Personal Auto Intake Agent",
                "Personal Auto Data Collection Agent",
                "Personal Auto Document Checker",
                "Personal Auto Quote Preparation Agent",
            ],
        )
        self.assertTrue(all(step["ok"] for step in relay.steps))
        job = QuoteEngineJob.objects.create(lead=lead, created_by=self.user, status="running", carrier_key="progressive")
        attach_portal_job(relay, job)
        relay.refresh_from_db()
        self.assertEqual(relay.status, "running")
        job.status = "needs_approval"
        job.message = "Indicative rate is ready."
        job.save(update_fields=["status", "message"])
        snap = relay_snapshot(self.org)
        self.assertEqual(snap["status"], "briefed")
        self.assertIn("MVR", snap["brief"])
        self.assertTrue(snap["speak"])
        self.assertEqual(snap["client"], "Nour Ali")
        self.assertNotIn("D1234567", snap["brief"])
        self.assertEqual(len(snap["steps"]), 4)
