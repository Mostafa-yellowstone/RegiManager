"""Phone agent API: lookup by number, save a draft, hand the caller to staff."""

import json

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from core.agent_portal_models import AgentTask
from core.insurance_quote_pipeline_models import InsuranceQuoteLead
from core.models import (
    Client,
    ClientIntake,
    ClientNote,
    DailyPaymentTransaction,
    InsuranceCompany,
    InsurancePolicy,
    InsurancePolicyDriver,
    InsurancePolicyInstallment,
    InsurancePolicyVehicle,
    Notification,
    Organization,
    OrganizationMembership,
    ServiceRecord,
    Vehicle,
)
from core.voice_models import PhoneCall

User = get_user_model()

KEY = "test-voice-key"


@override_settings(
    SECURE_SSL_REDIRECT=False,
    VOICE_AGENT_API_KEY=KEY,
    VOICE_ORGANIZATION_ID="",
    VOICE_QUEUE_DMV="+17185550100",
    VOICE_QUEUE_INSURANCE="+17185550101",
    VOICE_QUEUE_OWNER="+17185550102",
)
class VoiceCallApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Voice Org", city="Brooklyn", state="NY")
        self.owner = User.objects.create_user(username="voice_owner", password="pass", first_name="Sam", last_name="Owner")
        self.dmv = User.objects.create_user(username="voice_dmv", password="pass", first_name="Dina", last_name="Desk")
        self.ins = User.objects.create_user(username="voice_ins", password="pass", first_name="Ivan", last_name="Quote")
        OrganizationMembership.objects.create(
            user=self.owner, organization=self.org, role=OrganizationMembership.Role.OWNER, is_active=True
        )
        OrganizationMembership.objects.create(
            user=self.dmv,
            organization=self.org,
            role=OrganizationMembership.Role.AGENT,
            can_use_psb_portal=True,
            is_active=True,
        )
        OrganizationMembership.objects.create(
            user=self.ins,
            organization=self.org,
            role=OrganizationMembership.Role.AGENT,
            can_deal_with_insurance=True,
            can_use_psb_portal=False,
            is_active=True,
        )
        self.client_row = Client.objects.create(
            organization=self.org,
            first_name="Ahmed",
            last_name="Hassan",
            phone_number="(718) 623-0134",
        )

    def _post(self, url, payload, key=KEY):
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {key}",
        )

    def test_refuses_missing_or_wrong_key(self):
        url = reverse("voice-call-start")
        naked = self.client.post(url, data="{}", content_type="application/json")
        self.assertEqual(naked.status_code, 401)
        wrong = self._post(url, {"caller_number": "7186230134"}, key="nope")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(PhoneCall.objects.count(), 0)

    def test_start_matches_formatted_phone_and_replays_zoom_id(self):
        first = self._post(
            reverse("voice-call-start"),
            {"caller_number": "+1 (718) 623-0134", "zoom_call_id": "zoom-1"},
        )
        self.assertEqual(first.status_code, 201)
        body = first.json()
        self.assertEqual(body["match"], "ask")
        self.assertIsNone(body["client"])
        self.assertNotIn("Ahmed", json.dumps(body))
        self.assertIsNone(PhoneCall.objects.get(pk=body["call_id"]).client_id)
        again = self._post(
            reverse("voice-call-start"),
            {"caller_number": "7186230134", "zoom_call_id": "zoom-1"},
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["call_id"], body["call_id"])
        self.assertEqual(PhoneCall.objects.count(), 1)

    def test_many_matches_do_not_pick_a_client(self):
        Client.objects.create(
            organization=self.org,
            first_name="Other",
            last_name="Person",
            phone_number="7186230134",
        )
        started = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()
        self.assertEqual(started["match"], "ask")
        self.assertIsNone(started["client"])
        call = PhoneCall.objects.get(pk=started["call_id"])
        self.assertIsNone(call.client_id)
        found = self._post(
            reverse("voice-tool"),
            {"name": "find_client", "arguments": {"call_id": call.id, "phone_number": "7186230134"}},
        )
        self.assertEqual(found.json()["match"], "many")
        self.assertIn("Ahmed Hassan", found.json()["say"])
        self.assertIn("Other Person", found.json()["say"])
        self.assertNotIn("no profile", found.json()["say"])
        call.refresh_from_db()
        self.assertIsNone(call.client_id)

    def test_deleted_client_is_not_a_match(self):
        self.client_row.delete()
        started = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()
        self.assertEqual(started["match"], "ask")
        found = self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": started["call_id"],
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "phone_number": "7186230134",
                },
            },
        )
        self.assertEqual(found.json()["match"], "none")

    def test_save_known_client_writes_a_note_and_leaves_the_file_alone(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        saved = self._post(
            reverse("voice-call-save", args=[call_id]),
            {
                "intent": "registration",
                "summary": "Wants to renew the registration.",
                "fields": {
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "vin": "1HGCM82633A004352",
                    "ssn": "123-45-6789",
                    "plate_number": "ABC1234",
                },
            },
        )
        self.assertEqual(saved.status_code, 200)
        body = saved.json()
        self.assertEqual(body["client_id"], self.client_row.id)
        self.assertIsNone(body["intake_id"])
        self.assertEqual(body["missing"], [])
        self.assertFalse(body["service_record_created"])
        self.client_row.refresh_from_db()
        self.assertEqual(self.client_row.phone_number, "(718) 623-0134")
        self.assertEqual(self.client_row.first_name, "Ahmed")
        note = ClientNote.objects.get(client=self.client_row)
        self.assertIn("renew", note.content)
        self.assertNotIn("123-45-6789", note.content)
        call = PhoneCall.objects.get(pk=call_id)
        self.assertNotIn("ssn", call.collected)
        self.assertEqual(ClientIntake.objects.count(), 0)
        self.assertEqual(ServiceRecord.objects.count(), 0)
        note_row = Notification.objects.get(user=self.owner, event_type="phone_inquiry")
        self.assertEqual(note_row.title, "Xpress Plates")
        self.assertIn("requesting", note_row.message)
        self.assertEqual(note_row.client_id, self.client_row.id)
        self.assertTrue(Notification.objects.filter(user=self.dmv, client=self.client_row, title="Xpress Plates").exists())
        self.assertFalse(Notification.objects.filter(user=self.ins, client=self.client_row).exists())

    def test_unknown_caller_becomes_a_profile_and_a_dmv_notification(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550100"}).json()["call_id"]
        early = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "plate_transfer", "fields": {"first_name": "Lina", "last_name": "Costa"}},
        )
        self.assertTrue(early.json()["profile_created"])
        self.assertIsNone(early.json()["intake_id"])
        self.assertIn("/intake/", early.json()["say"])
        profile = Client.objects.get(last_name="Costa")
        self.assertEqual(profile.first_name, "Lina")
        self.assertEqual(profile.phone_number, "9175550100")
        alert = Notification.objects.get(user=self.owner, client=profile)
        self.assertEqual(alert.title, "Xpress Plates")
        self.assertIn("new caller", alert.message)
        done = self._post(
            reverse("voice-call-save", args=[call_id]),
            {
                "intent": "plate_transfer",
                "fields": {"vin": "1hgcm82633a004352", "plate_to_transfer": "OLD123", "ssn_last_4": "99"},
            },
        )
        self.assertEqual(done.status_code, 200)
        self.assertFalse(done.json()["profile_created"])
        self.assertEqual(done.json()["client_id"], profile.id)
        self.assertEqual(Client.objects.filter(last_name="Costa").count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.owner, client=profile).count(), 1)
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_same_phone_different_name_opens_a_new_profile_and_notifies(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        saved = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "insurance", "fields": {"first_name": "Nora", "last_name": "Ali"}},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["profile_created"])
        profile = Client.objects.get(last_name="Ali")
        self.assertNotEqual(profile.id, self.client_row.id)
        alert = Notification.objects.get(user=self.owner, client=profile)
        self.assertEqual(alert.title, "Xpress Insurance")
        self.assertIn("new caller", alert.message)
        self.assertTrue(Notification.objects.filter(user=self.ins, client=profile, title="Xpress Insurance").exists())
        self.assertFalse(Notification.objects.filter(user=self.dmv, client=profile).exists())
        again = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "insurance", "fields": {"make": "Toyota"}},
        )
        self.assertEqual(Notification.objects.filter(user=self.owner, client=profile).count(), 1)
        self.assertFalse(again.json()["profile_created"])
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_handoff_assigns_the_desk_and_does_not_open_a_service(self):
        reg_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        self._post(
            reverse("voice-call-save", args=[reg_id]),
            {"intent": "registration", "summary": "Renewal.", "fields": {"plate_number": "T123"}},
        )
        handed = self._post(reverse("voice-call-handoff", args=[reg_id]), {"reason": "Asked for a person."})
        self.assertEqual(handed.status_code, 200)
        body = handed.json()
        self.assertTrue(body["transfer"])
        self.assertEqual(body["transfer_number"], "+17185550100")
        self.assertEqual(body["queue"], "dmv")
        self.assertEqual(body["assignee"], "Dina Desk")
        self.assertFalse(body["service_record_created"])
        task = AgentTask.objects.get(pk=body["task_id"])
        self.assertEqual(task.assigned_to.user, self.dmv)
        self.assertEqual(task.status, AgentTask.Status.TODO)
        repeat = self._post(reverse("voice-call-handoff", args=[reg_id]), {})
        self.assertEqual(repeat.json()["task_id"], task.id)
        self.assertEqual(AgentTask.objects.count(), 1)
        self.assertEqual(ServiceRecord.objects.count(), 0)

        ins_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550199"}).json()["call_id"]
        self._post(
            reverse("voice-call-save", args=[ins_id]),
            {"intent": "insurance", "fields": {"first_name": "Nora", "last_name": "Ali", "year": "2018", "make": "Toyota"}},
        )
        insurance = self._post(reverse("voice-call-handoff", args=[ins_id]), {}).json()
        self.assertEqual(insurance["queue"], "insurance")
        self.assertEqual(insurance["transfer_number"], "+17185550101")
        self.assertEqual(insurance["assignee"], "Ivan Quote")
        self.assertEqual(insurance["missing"], [])
        self.assertEqual(ClientIntake.objects.count(), 0)

    def test_tool_url_starts_and_hands_off_from_one_payload(self):
        started = self._post(
            reverse("voice-tool"),
            {
                "message": {
                    "type": "tool-calls",
                    "call": {"id": "platform-1"},
                    "toolCallList": [
                        {
                            "id": "tc-start",
                            "function": {"name": "start_call", "arguments": {"caller_number": "7186230134"}},
                        }
                    ],
                }
            },
        )
        self.assertEqual(started.status_code, 200)
        result = started.json()["results"][0]["result"]
        self.assertEqual(result["match"], "ask")
        self.assertIsNone(result["client"])
        call = PhoneCall.objects.get(pk=result["call_id"])
        self.assertEqual(call.zoom_call_id, "platform-1")
        handed = self._post(
            reverse("voice-tool"),
            {"name": "handoff_call", "arguments": {"call_id": call.id, "reason": "Caller asked for a person."}},
        )
        self.assertEqual(handed.status_code, 200)
        body = handed.json()
        self.assertTrue(body["transfer"])
        self.assertEqual(body["transfer_number"], "+17185550102")
        self.assertEqual(body["assignee"], "Sam Owner")
        self.assertIn("Transfer the live call", body["say"])
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_retell_sends_args_and_the_caller_number_on_the_call(self):
        started = self._post(
            reverse("voice-tool"),
            {
                "name": "start_call",
                "args": {},
                "call": {"call_id": "retell-1", "from_number": "+1 (718) 623-0134"},
            },
        )
        self.assertEqual(started.status_code, 200)
        body = started.json()
        self.assertEqual(body["match"], "ask")
        self.assertIsNone(body["client"])
        self.assertNotIn("Ahmed", json.dumps(body))
        self.assertEqual(PhoneCall.objects.get(pk=body["call_id"]).zoom_call_id, "retell-1")

    def test_short_number_and_bad_intent(self):
        started = self._post(reverse("voice-call-start"), {"caller_number": "555"}).json()
        self.assertEqual(started["match"], "none")
        saved = self._post(reverse("voice-call-save", args=[started["call_id"]]), {"intent": "bind", "fields": {}})
        self.assertEqual(saved.status_code, 400)
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_retell_flat_name_opens_a_profile_without_our_call_id(self):
        self._post(
            reverse("voice-tool"),
            {
                "name": "start_call",
                "args": {},
                "call": {"call_id": "retell-new", "from_number": "+1 (917) 555-0199"},
            },
        )
        saved = self._post(
            reverse("voice-tool"),
            {
                "name": "save_call",
                "args": {
                    "intent": "registration",
                    "first_name": "Lina",
                    "last_name": "Costa",
                    "fields": "not-json",
                },
                "call": {"call_id": "retell-new", "from_number": "+19175550199"},
            },
        )
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["profile_created"])
        profile = Client.objects.get(last_name="Costa")
        self.assertEqual(profile.first_name, "Lina")
        self.assertEqual(Notification.objects.get(user=self.owner, client=profile).title, "Xpress Plates")

    def test_finished_call_opens_a_profile_from_the_transcript(self):
        ended = self.client.post(
            reverse("voice-retell") + f"?key={KEY}",
            data=json.dumps(
                {
                    "event": "call_ended",
                    "call": {
                        "call_id": "retell-end",
                        "from_number": "+19175550188",
                        "transcript": (
                            "Agent: What is your first and last name?\n"
                            "User: Mina Farouk\n"
                            "User: I need registration\n"
                        ),
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ended.status_code, 200)
        profile = Client.objects.get(last_name="Farouk")
        self.assertEqual(profile.first_name, "Mina")
        self.assertEqual(Notification.objects.get(user=self.owner, client=profile).title, "Xpress Plates")
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_finished_call_without_a_name_still_opens_a_profile(self):
        ended = self.client.post(
            reverse("voice-retell") + f"?key={KEY}",
            data=json.dumps(
                {
                    "event": "call_ended",
                    "call": {
                        "call_id": "retell-noname",
                        "from_number": "+19175550177",
                        "transcript": "Agent: How can I help?\nUser: registration\nUser: Honda\n",
                    },
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(ended.status_code, 200)
        self.assertTrue(ended.json()["profile_created"])
        profile = Client.objects.get(last_name="9175550177")
        self.assertEqual(profile.first_name, "Caller")
        self.assertEqual(Notification.objects.get(user=self.owner, client=profile).title, "Xpress Plates")
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_life_insurance_is_refused_and_plates_go_to_the_plates_office(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550144"}).json()["call_id"]
        life = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "life_insurance", "fields": {"first_name": "Nora", "last_name": "Life"}},
        )
        self.assertEqual(life.status_code, 200)
        self.assertFalse(life.json()["accepted"])
        self.assertIn("does not write life insurance", life.json()["say"])
        self.assertNotIn("$", life.json()["say"])
        plates = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "duplicate_title", "fields": {"first_name": "Nora", "last_name": "Life"}},
        )
        card = plates.json()["office"]
        self.assertEqual(card["name"], "Xpress Plates and Registration")
        self.assertIn("800 Yonkers Ave", card["address"])
        self.assertIn("/intake/", card["intake_url"])
        note = Notification.objects.get(user=self.owner, client_id=plates.json()["client_id"], title="Xpress Plates")
        self.assertIn("duplicate title", note.message)

    def test_hamza_reads_the_posted_payment_and_checks_the_license(self):
        self.client_row.driver_license = "123456789"
        self.client_row.save(update_fields=["driver_license"])
        DailyPaymentTransaction.objects.create(
            organization=self.org,
            client=self.client_row,
            transaction_date="2026-12-01",
            amount="120.00",
            payment_type=DailyPaymentTransaction.PaymentType.MONTHLY_PAYMENT,
            payment_method=DailyPaymentTransaction.PaymentMethod.CASH,
            next_payment_due="2026-12-20",
            next_payment_amount="95.50",
        )
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": call_id,
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "phone_number": "7186230134",
                },
            },
        )
        self._post(reverse("voice-call-save", args=[call_id]), {"intent": "payment_due", "fields": {}})
        looked = self._post(reverse("voice-tool"), {"name": "account_lookup", "arguments": {"call_id": call_id}})
        self.assertEqual(looked.status_code, 200)
        self.assertEqual(looked.json()["amount_on_file"], "95.50")
        self.assertEqual(looked.json()["payment_due"], "2026-12-20")
        self.assertIn("not a new quote", looked.json()["say"])
        self.assertEqual(looked.json()["office"]["address"], "787 Yonkers Ave, Yonkers, NY")
        matched = self._post(
            reverse("voice-tool"),
            {"name": "confirm_license", "arguments": {"call_id": call_id, "driver_license": "123 456 789"}},
        )
        self.assertEqual(matched.json()["match"], "matches")
        missed = self._post(
            reverse("voice-tool"),
            {"name": "confirm_license", "arguments": {"call_id": call_id, "driver_license": "999888777"}},
        )
        self.assertEqual(missed.json()["match"], "does_not_match")
        self.assertNotIn("fake", missed.json()["say"])
        self.assertTrue(
            Notification.objects.filter(user=self.owner, client=self.client_row, title="Confirm driver license").exists()
        )
        handed = self._post(reverse("voice-call-handoff", args=[call_id]), {"reason": "Payment question."})
        self.assertEqual(handed.json()["queue"], "hamza")
        self.assertEqual(handed.json()["transfer_to"], "Xpress Insurance Solutions")
        self.assertEqual(handed.json()["transfer_number"], "+17185550101")

    def test_inquiry_email_goes_to_the_office(self):
        self.owner.email = "owner@xpress.test"
        self.owner.save(update_fields=["email"])
        self.dmv.email = "dmv@xpress.test"
        self.dmv.save(update_fields=["email"])
        self.ins.email = "ins@xpress.test"
        self.ins.save(update_fields=["email"])
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550166"}).json()["call_id"]
        saved = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "registration", "fields": {"first_name": "Omar", "last_name": "Said"}},
        )
        self.assertTrue(saved.json()["profile_created"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["dmv@xpress.test"])
        self.assertNotIn("owner@xpress.test", mail.outbox[0].to)
        self.assertIn("Omar Said", mail.outbox[0].body)
        profile = Client.objects.get(last_name="Said")
        self.assertTrue(Notification.objects.filter(user=self.owner, client=profile).exists())
        self.assertFalse(Notification.objects.filter(user=self.ins, client=profile).exists())
        insurance = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "insurance", "fields": {"first_name": "Omar", "last_name": "Said", "year": "2019", "make": "Honda"}},
        )
        self.assertEqual(insurance.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ["ins@xpress.test"])
        self.assertNotIn("owner@xpress.test", mail.outbox[1].to)
        self.assertTrue(Notification.objects.filter(user=self.owner, client=profile, title="Xpress Insurance").exists())
        self.assertFalse(Notification.objects.filter(user=self.dmv, client=profile, title="Xpress Insurance").exists())

    def test_a_call_still_lands_when_several_offices_exist(self):
        xpress = Organization.objects.create(name="Xpress Business Group", city="Yonkers", state="NY")
        started = self._post(reverse("voice-call-start"), {"caller_number": "9175550122"})
        self.assertEqual(started.status_code, 201)
        call = PhoneCall.objects.get(pk=started.json()["call_id"])
        self.assertEqual(call.organization_id, xpress.id)

    def test_unknown_number_without_a_name_does_not_open_a_caller_profile(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550133"}).json()["call_id"]
        saved = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "registration", "fields": {"vin": "1HGCM82633A004352"}},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertIsNone(saved.json()["client_id"])
        self.assertFalse(Client.objects.filter(first_name="Caller").exists())

    def test_known_client_file_lists_cars_and_license_and_can_add_one(self):
        self.client_row.driver_license = "D1234567"
        self.client_row.save(update_fields=["driver_license"])
        Vehicle.objects.create(client=self.client_row, vin="1HGCM82633A004352", year=2018, make="Honda", model="Civic", plate_number="ABC1234")
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": call_id,
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "phone_number": "7186230134",
                },
            },
        )
        opened = self._post(reverse("voice-tool"), {"name": "client_file", "arguments": {"call_id": call_id}})
        body = opened.json()
        self.assertEqual(body["driver_license"], "D1234567")
        self.assertEqual(body["vehicles"][0]["make"], "Honda")
        self.assertIn("ABC1234", body["say"])
        added = self._post(
            reverse("voice-tool"),
            {
                "name": "add_vehicle",
                "arguments": {"call_id": call_id, "vin": "2HGCM82633A004353", "year": "2020", "make": "Toyota", "model": "Camry"},
            },
        )
        self.assertTrue(added.json()["added"])
        self.assertIn("/intake/", added.json()["say"])
        self.assertTrue(self.client_row.vehicles.filter(vin="2HGCM82633A004353").exists())
        self.assertEqual(ServiceRecord.objects.count(), 0)

    def test_a_different_number_or_plate_opens_that_clients_file(self):
        from datetime import date

        self.client_row.driver_license = "D1234567"
        self.client_row.save(update_fields=["driver_license"])
        Vehicle.objects.create(
            client=self.client_row,
            vin="1HGCM82633A004352",
            year=2018,
            make="Honda",
            model="Civic",
            plate_number="ABC1234",
            registration_expiration_date=date(2026, 3, 1),
        )
        Client.objects.create(
            organization=self.org,
            first_name="Ahmed",
            last_name="Hassan",
            phone_number="9175550100",
        )
        started = self._post(reverse("voice-call-start"), {"caller_number": "9175550199"})
        call_id = started.json()["call_id"]
        by_phone = self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": call_id,
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "phone_number": "718-623-0134",
                },
            },
        )
        self.assertEqual(by_phone.json()["match"], "many")
        self.assertNotIn("no profile", by_phone.json()["say"])
        chosen = self._post(
            reverse("voice-tool"),
            {"name": "find_client", "arguments": {"call_id": call_id, "client_id": self.client_row.id}},
        )
        self.assertEqual(chosen.json()["client_id"], self.client_row.id)
        self.assertTrue(ClientNote.objects.filter(client=self.client_row).exists())
        self.assertTrue(Notification.objects.filter(client=self.client_row, user=self.owner).exists())
        call = PhoneCall.objects.get(pk=call_id)
        self.assertEqual(call.caller_number, "9175550199")
        self.assertEqual(call.client_id, self.client_row.id)
        opened = self._post(reverse("voice-tool"), {"name": "client_file", "arguments": {"call_id": call_id}})
        self.assertIn("March 01, 2026", opened.json()["say"])
        self.assertEqual(opened.json()["driver_license"], "D1234567")
        by_plate = self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": call_id,
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "plate_number": "ABC1234",
                },
            },
        )
        self.assertIn("Ahmed Hassan", by_plate.json()["say"])
        self.assertNotIn("no profile", by_plate.json()["say"])
        by_name = self._post(
            reverse("voice-tool"),
            {"name": "find_client", "arguments": {"call_id": call_id, "first_name": "Ahmed", "last_name": "Hassan"}},
        )
        self.assertEqual(by_name.json()["match"], "many")
        saved = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "registration", "fields": {"first_name": "Ahmed", "last_name": "Hassan"}},
        )
        self.assertEqual(saved.json()["client_id"], self.client_row.id)
        self.assertFalse(saved.json()["profile_created"])

    def test_insurance_file_reads_the_policy_and_hides_the_premium(self):
        from datetime import date
        from decimal import Decimal

        company = InsuranceCompany.objects.create(organization=self.org, name="Example Carrier")
        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_row,
            policy_number="POL100",
            insurance_company=company,
            premium=Decimal("1200.00"),
            stage=InsurancePolicy.StageChoices.BOUND,
            status=InsurancePolicy.StatusChoices.ACTIVE,
            insurance_type="auto_personal",
            start_date=date(2026, 6, 1),
            end_date=date(2026, 12, 1),
            renewal_date=date(2026, 12, 1),
        )
        InsurancePolicyVehicle.objects.create(
            policy=policy, year=2018, make="Honda", plate_number="ABC1234", vin="1HGCM82633A004352"
        )
        InsurancePolicyDriver.objects.create(policy=policy, name="Ahmed Hassan", license_number="D1234567")
        InsurancePolicyInstallment.objects.create(
            policy=policy,
            installment_number=1,
            due_date=date(2026, 12, 20),
            amount=Decimal("95.50"),
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_row,
            policy_number="Q100",
            premium=Decimal("9999.00"),
            stage=InsurancePolicy.StageChoices.QUOTE,
            insurance_type="general_liability",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 7, 1),
        )
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "7186230134"}).json()["call_id"]
        self._post(
            reverse("voice-tool"),
            {
                "name": "find_client",
                "arguments": {
                    "call_id": call_id,
                    "first_name": "Ahmed",
                    "last_name": "Hassan",
                    "phone_number": "7186230134",
                },
            },
        )
        opened = self._post(reverse("voice-tool"), {"name": "insurance_file", "arguments": {"call_id": call_id}})
        body = opened.json()
        self.assertEqual(opened.status_code, 200)
        say = body["say"]
        self.assertIn("POL100", say)
        self.assertIn("Example Carrier", say)
        self.assertIn("95.50", say)
        self.assertIn("not a new quote", say)
        self.assertIn("December 01, 2026", say)
        self.assertIn("Q100", say)
        self.assertIn("not a bound policy", say)
        self.assertNotIn("1200", say)
        self.assertNotIn("9999", say)
        self.assertNotIn("premium", json.dumps(body).lower())
        self.assertIn("/insurance-intake/", body["intake_url"])

    def test_a_quote_opens_one_pipeline_lead_and_later_details_update_it(self):
        call_id = self._post(reverse("voice-call-start"), {"caller_number": "9175550188"}).json()["call_id"]
        opened = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "quote", "summary": "Wants an auto quote.", "fields": {"first_name": "Lina", "last_name": "Costa"}},
        )
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.json()["say"], "What city is the vehicle kept in?")
        self.assertNotIn("got it", opened.json()["say"].lower())
        lead_id = opened.json()["quote_lead_id"]
        lead = InsuranceQuoteLead.objects.get(pk=lead_id)
        self.assertEqual(lead.client_name, "Lina Costa")
        self.assertEqual(lead.phone, "9175550188")
        self.assertEqual(InsuranceQuoteLead.objects.count(), 1)
        filled = self._post(
            reverse("voice-call-save", args=[call_id]),
            {
                "intent": "auto",
                "fields": {
                    "first_name": "Lina",
                    "last_name": "Costa",
                    "city": "Yonkers",
                    "year": "2019",
                    "make": "Honda",
                    "coverage_type": "full",
                    "driver_license": "D5555555",
                },
            },
        )
        self.assertEqual(filled.json()["quote_lead_id"], lead_id)
        self.assertEqual(InsuranceQuoteLead.objects.count(), 1)
        lead.refresh_from_db()
        self.assertEqual(lead.insurance_type, "auto_personal")
        self.assertEqual(lead.city, "Yonkers")
        self.assertEqual(lead.vehicle_make, "Honda")
        self.assertEqual(lead.vehicle_year, "2019")
        self.assertEqual(lead.coverage_type, "full")
        self.assertEqual(lead.dl_number, "D5555555")
        self.assertIn("call back with the figures", filled.json()["say"])
        payment = self._post(
            reverse("voice-call-save", args=[call_id]),
            {"intent": "monthly_payment", "fields": {"first_name": "Lina", "last_name": "Costa"}},
        )
        self.assertIsNone(payment.json()["quote_lead_id"])
        self.assertEqual(InsuranceQuoteLead.objects.count(), 1)


@override_settings(SECURE_SSL_REDIRECT=False, VOICE_AGENT_API_KEY="")
class VoiceCallLockedTests(TestCase):
    def test_empty_key_refuses_the_endpoint(self):
        response = self.client.post(reverse("voice-call-start"), data="{}", content_type="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "voice agent key is not configured")
