"""Tests for owner companion API."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from core.models import (
    Client,
    DailyPaymentTransaction,
    InsuranceCompany,
    InsurancePolicy,
    MotorclubMembership,
    Notification,
    Organization,
    OrganizationMembership,
    ServiceRecord,
    Space,
)
from core.owner_api_metrics import build_owner_insurance_summary, build_system_profit_summary

User = get_user_model()


class OwnerAPITests(APITestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Owner PSB", city="Albany", state="NY")
        self.owner = User.objects.create_user(username="owner1", password="pass12345")
        self.agent = User.objects.create_user(username="agent1", password="pass12345")
        self.owner_mem = OrganizationMembership.objects.create(
            organization=self.org,
            user=self.owner,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
            can_view_spaces=True,
        )
        OrganizationMembership.objects.create(
            organization=self.org,
            user=self.agent,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
        )
        self.insurance_space = Space.objects.create(
            organization=self.org,
            key="insurance",
            label="Insurance",
        )
        self.owner_mem.accessible_spaces.add(self.insurance_space)
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Doe",
            email="jane@example.com",
        )
        self.company = InsuranceCompany.objects.create(
            organization=self.org,
            name="Test Insurance Co",
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Jane Doe",
            service_type="registration",
            status="completed",
            service_fee=Decimal("100.00"),
            processing_fee=Decimal("25.00"),
            transaction_date=timezone.localdate(),
        )
        self.owner_token = Token.objects.create(user=self.owner)
        self.agent_token = Token.objects.create(user=self.agent)

    def _auth(self, token):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    def test_owner_overview_returns_profit_data(self):
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-overview"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("profit", response.data)
        self.assertIn("combined_profit", response.data["profit"])
        self.assertEqual(response.data["profit"]["dmv_core"]["today"]["total_records"], 1)

    def test_owner_client_search_stays_inside_owned_offices(self):
        other = Organization.objects.create(name="Other PSB", city="Buffalo", state="NY")
        Client.objects.create(organization=other, first_name="Hidden", last_name="Client", email="hidden@example.com")
        self._auth(self.owner_token)
        found = self.client.get(reverse("api-owner-clients"), {"q": "Jane"})
        self.assertEqual(found.status_code, status.HTTP_200_OK)
        self.assertEqual(found.data["count"], 1)
        self.assertEqual(found.data["results"][0]["name"], "Jane Doe")
        hidden = self.client.get(reverse("api-owner-clients"), {"q": "Hidden"})
        self.assertEqual(hidden.data["count"], 0)
        detail = self.client.get(reverse("api-owner-client-detail", args=[self.client_obj.id]))
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertNotIn("ssn", detail.data["client"])
        blocked = self.client.post(reverse("api-owner-clients"), {"q": "Jane"}, format="json")
        self.assertEqual(blocked.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self._auth(self.agent_token)
        denied = self.client.get(reverse("api-owner-clients"), {"q": "Jane"})
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_agent_without_finance_permission_denied(self):
        self._auth(self.agent_token)
        response = self.client.get(reverse("api-owner-overview"))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_finance_compare_requires_months(self):
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-finance-compare"))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_finance_compare_returns_deltas(self):
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-finance-compare"),
            {"compare_a": "2026-04", "compare_b": "2026-05"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("deltas", response.data)

    def test_policy_bound_notifies_owner(self):
        manager = User.objects.create_user(username="mgr1", password="pass12345")
        OrganizationMembership.objects.create(
            organization=self.org,
            user=manager,
            role=OrganizationMembership.Role.MANAGER,
            is_active=True,
        )
        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-100",
            insurance_company=self.company,
            premium=Decimal("1200.00"),
            commission_rate=Decimal("10.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="quote",
            status="pending",
            bound_date=timezone.localdate(),
            added_by=self.agent,
        )
        policy.stage = "bound"
        policy.status = "active"
        policy.save()

        self.assertTrue(
            Notification.objects.filter(
                user=self.owner,
                event_type="policy_bound",
                policy=policy,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                user=manager,
                event_type="policy_bound",
                policy=policy,
            ).exists()
        )

    def test_notifications_list_filters_policy_bound(self):
        Notification.objects.create(
            user=self.owner,
            client=self.client_obj,
            organization=self.org,
            event_type="policy_bound",
            title="Policy bound",
            message="Test",
        )
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-notifications"),
            {"event_type": "policy_bound"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["notifications"]), 1)

    def test_owner_spaces_list(self):
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-spaces"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(response.data["spaces"]), 1)

    def test_finance_summary_nests_daily_payments_by_domain(self):
        DailyPaymentTransaction.objects.create(
            organization=self.org,
            client=self.client_obj,
            transaction_date=timezone.localdate(),
            amount=Decimal("40.00"),
            payment_type="new_business",
            payment_method="cash",
            recorded_by=self.agent,
        )
        ServiceRecord.objects.filter(organization=self.org).update(
            payment_method="cash",
            paid_amount=Decimal("100.00"),
            service_fee=Decimal("100.00"),
        )
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-finance-summary"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertNotIn("daily_payments", response.data)
        self.assertIn("daily_payments", response.data["dmv"])
        self.assertIn("daily_payments", response.data["insurance"])
        self.assertEqual(
            response.data["insurance"]["daily_payments"]["grand_total"],
            "40.00",
        )
        # DMV intake must not include the insurance daily payment.
        self.assertEqual(
            response.data["dmv"]["daily_payments"]["grand_total"],
            "100.00",
        )

    def test_combined_profit_does_not_double_count_insurance(self):
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-COMB",
            insurance_company=self.company,
            premium=Decimal("1000.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("50.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="bound",
            status="active",
            bound_date=timezone.localdate(),
            added_by=self.agent,
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-OFF",
            insurance_company=self.company,
            premium=Decimal("5000.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("500.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="bound",
            status="inactive",
            bound_date=timezone.localdate(),
            added_by=self.agent,
        )
        summary = build_system_profit_summary(
            self.org,
            self.owner_mem,
            ServiceRecord.objects.filter(organization=self.org),
            timezone.localdate(),
        )
        dmv_today = Decimal(summary["dmv_core"]["today"]["gross_profit"])
        spaces_today = sum(
            (Decimal(s["today"]["profit"]) for s in summary["spaces"]),
            Decimal("0"),
        )
        expected = dmv_today + spaces_today
        self.assertEqual(Decimal(summary["combined_profit"]["today"]), expected)
        # Insurance detail exists but must not be added again on top of spaces.
        self.assertEqual(
            Decimal(summary["insurance"]["today"]["total_profit"]),
            Decimal("150.00"),
        )
        desk = summary["desk"]["today"]
        self.assertEqual(Decimal(desk["desk_profit"]), dmv_today + Decimal("150.00"))
        self.assertEqual(Decimal(desk["dmv_profit"]), dmv_today)
        self.assertEqual(Decimal(desk["insurance_profit"]), Decimal("150.00"))
        self.assertEqual(summary["insurance"]["today"]["bound_count"], 2)
        self.assertNotEqual(
            Decimal(summary["combined_profit"]["today"]),
            expected + Decimal(summary["insurance"]["today"]["total_profit"]),
        )

    def test_today_insurance_ignores_policies_that_only_start_today(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-START",
            insurance_company=self.company,
            premium=Decimal("800.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("40.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="bound",
            status="active",
            bound_date=yesterday,
            added_by=self.agent,
        )
        summary = build_system_profit_summary(
            self.org,
            self.owner_mem,
            ServiceRecord.objects.filter(organization=self.org),
            timezone.localdate(),
        )
        self.assertEqual(Decimal(summary["insurance"]["today"]["total_profit"]), Decimal("0.00"))
        self.assertEqual(summary["insurance"]["today"]["bound_count"], 0)

    def test_insurance_money_matches_the_website_period(self):
        from core.insurance_space_metrics import period_stats

        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-UNDATED",
            insurance_company=self.company,
            premium=Decimal("400.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("25.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="bound",
            status="active",
            bound_date=None,
            added_by=self.agent,
        )
        today = timezone.localdate()
        summary = build_system_profit_summary(
            self.org,
            self.owner_mem,
            ServiceRecord.objects.filter(organization=self.org),
            today,
        )
        website = period_stats(
            InsurancePolicy.objects.filter(organization=self.org),
            today,
            today,
        )
        insurance = summary["insurance"]["today"]
        self.assertEqual(Decimal(insurance["commission"]), Decimal(str(website["earned_commission"])))
        self.assertEqual(Decimal(insurance["broker_fee"]), Decimal(str(website["broker_fee"])))
        self.assertEqual(insurance["bound_count"], website["bound"])

    def test_overview_custom_range_returns_ledger_totals(self):
        in_range = date(2026, 7, 10)
        out_of_range = date(2026, 7, 1)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="In Range",
            service_type="registration",
            status="completed",
            service_fee=Decimal("200.00"),
            processing_fee=Decimal("50.00"),
            payment_method="cash",
            paid_amount=Decimal("50.00"),
            transaction_date=in_range,
            receipt_number="RCPT-RANGE-IN-1",
            case_id="CASE-RANGE-IN-1",
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Out of Range",
            service_type="registration",
            status="completed",
            service_fee=Decimal("999.00"),
            processing_fee=Decimal("999.00"),
            payment_method="zelle",
            paid_amount=Decimal("999.00"),
            transaction_date=out_of_range,
            receipt_number="RCPT-RANGE-OUT-1",
            case_id="CASE-RANGE-OUT-1",
        )
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-overview"),
            {"from_date": "2026-07-10", "to_date": "2026-07-12"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        custom = response.data["profit"]["dmv_core"]["custom"]
        self.assertEqual(custom["total_records"], 1)
        # service_fee is recomputed from processing_fee on save
        self.assertEqual(custom["gross_profit"], "50.00")
        self.assertEqual(custom["total_revenue"], "50.00")
        self.assertEqual(response.data["range"]["source"], "ledger")
        self.assertEqual(
            response.data["profit"]["combined_profit"]["custom"],
            custom["gross_profit"],
        )

    def test_finance_summary_custom_range_payment_cards(self):
        ServiceRecord.objects.filter(organization=self.org).delete()
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Range Cash",
            service_type="registration",
            status="completed",
            service_fee=Decimal("80.00"),
            processing_fee=Decimal("20.00"),
            payment_method="cash",
            paid_amount=Decimal("20.00"),
            transaction_date=date(2026, 7, 11),
            receipt_number="RCPT-RANGE-CASH-1",
            case_id="CASE-RANGE-CASH-1",
        )
        DailyPaymentTransaction.objects.create(
            organization=self.org,
            client=self.client_obj,
            transaction_date=date(2026, 7, 11),
            amount=Decimal("35.00"),
            payment_type="new_business",
            payment_method="zelle",
            recorded_by=self.agent,
        )
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-finance-summary"),
            {"from_date": "2026-07-11", "to_date": "2026-07-11"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["dmv"]["custom"]["gross_profit"], "20.00")
        self.assertEqual(response.data["dmv"]["custom"]["total_revenue"], "20.00")
        self.assertEqual(response.data["dmv"]["daily_payments"]["grand_total"], "20.00")
        self.assertEqual(response.data["insurance"]["daily_payments"]["grand_total"], "35.00")

    def test_invalid_date_range_returns_400(self):
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-overview"),
            {"from_date": "2026-07-20", "to_date": "2026-07-10"},
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_finance_records_endpoint(self):
        ServiceRecord.objects.filter(organization=self.org).update(
            payment_method="cash",
            paid_amount=Decimal("100.00"),
            service_fee=Decimal("100.00"),
        )
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-finance-records"),
            {
                "category": "dmv",
                "method": "cash",
                "from_date": timezone.localdate().isoformat(),
                "to_date": timezone.localdate().isoformat(),
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["method"], "cash")

    def test_finance_records_forbidden_for_agent(self):
        self._auth(self.agent_token)
        response = self.client.get(reverse("api-owner-finance-records"))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_motorclub_space_detail_and_memberships(self):
        mc_space = Space.objects.create(
            organization=self.org,
            key="motorclub",
            label="Motor Club",
            description="Roadside assistance",
        )
        self.owner_mem.accessible_spaces.add(mc_space)
        MotorclubMembership.objects.create(
            organization=self.org,
            space=mc_space,
            client=self.client_obj,
            channel=MotorclubMembership.ChannelChoices.DIRECT,
            tier=50,
            status=MotorclubMembership.StatusChoices.ACTIVE,
            start_date=timezone.localdate(),
            provider_profit=Decimal("20.00"),
            psb_profit=Decimal("30.00"),
            added_by=self.agent,
        )
        MotorclubMembership.objects.create(
            organization=self.org,
            space=mc_space,
            client=self.client_obj,
            channel=MotorclubMembership.ChannelChoices.B2B,
            tier=75,
            status=MotorclubMembership.StatusChoices.PENDING,
            start_date=timezone.localdate(),
            provider_profit=Decimal("25.00"),
            psb_profit=Decimal("50.00"),
            added_by=self.agent,
        )

        self._auth(self.owner_token)
        detail = self.client.get(reverse("api-owner-space-detail", args=[mc_space.id]))
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["key"], "motorclub")
        self.assertIn("motorclub_summary", detail.data)
        self.assertEqual(detail.data["motorclub_summary"]["active_memberships"], 1)
        self.assertEqual(detail.data["motorclub_summary"]["pending_memberships"], 1)
        self.assertEqual(detail.data["motorclub_summary"]["psb_revenue"], "30.00")
        self.assertEqual(detail.data["motorclub_summary"]["tier_50_count"], 1)
        self.assertEqual(len(detail.data["motorclub_memberships"]), 1)
        self.assertEqual(detail.data["motorclub_memberships"][0]["plan_type"], "$50")

        active = self.client.get(
            reverse("api-owner-motorclub-memberships"),
            {"status": "active"},
        )
        self.assertEqual(active.status_code, status.HTTP_200_OK)
        self.assertEqual(len(active.data["memberships"]), 1)
        self.assertEqual(active.data["memberships"][0]["status"], "active")
        self.assertEqual(active.data["memberships"][0]["channel"], "direct")

        pending = self.client.get(
            reverse("api-owner-motorclub-memberships"),
            {"status": "pending"},
        )
        self.assertEqual(pending.status_code, status.HTTP_200_OK)
        self.assertEqual(len(pending.data["memberships"]), 1)
        self.assertEqual(pending.data["memberships"][0]["tier"], 75)

        bad = self.client.get(
            reverse("api-owner-motorclub-memberships"),
            {"status": "suspended"},
        )
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)

    def test_companion_space_books_detail_and_lists(self):
        from core.models import (
            InventoryProduct,
            KnowledgeHubMaterial,
            SpaceDocumentRecord,
            SpaceDocumentType,
        )
        from core.tlc_models import TLCPolicy

        inv_space = Space.objects.create(
            organization=self.org,
            key="custom_inventory",
            label="Kimo's Bikes",
            description="Inventory book",
        )
        docs_space = Space.objects.create(
            organization=self.org,
            key="documents",
            label="Documents",
            description="Vault",
        )
        kh_space = Space.objects.create(
            organization=self.org,
            key="knowledge_hub",
            label="Knowledge Hub",
            description="Training",
        )
        tlc_space = Space.objects.create(
            organization=self.org,
            key="tlc",
            label="TLC",
            description="TLC policies",
        )
        for space in (inv_space, docs_space, kh_space, tlc_space):
            self.owner_mem.accessible_spaces.add(space)

        InventoryProduct.objects.create(
            organization=self.org,
            space=inv_space,
            name="City Cruiser",
            sku="BIKE-01",
            quantity=3,
            low_stock_threshold=5,
            unit_price=Decimal("120.00"),
        )
        InventoryProduct.objects.create(
            organization=self.org,
            space=inv_space,
            name="Cargo Kit",
            sku="BIKE-02",
            quantity=0,
            low_stock_threshold=2,
            unit_price=Decimal("250.00"),
        )
        doc_type = SpaceDocumentType.objects.create(
            space=docs_space,
            organization=self.org,
            name="Registration",
        )
        SpaceDocumentRecord.objects.create(
            space=docs_space,
            organization=self.org,
            document_type=doc_type,
            order_number="ORD-1",
            quantity=1,
            added_by=self.agent,
        )
        KnowledgeHubMaterial.objects.create(
            space=kh_space,
            roadmap_name="DMV Rules",
            title="Plate Filing",
            description="How to file plates",
            step_number=1,
        )
        TLCPolicy.objects.create(
            organization=self.org,
            space=tlc_space,
            policy_number="TLC-100",
            named_insured="Midtown Limo",
            status=TLCPolicy.Status.ACTIVE,
            carrier="Lancer",
        )
        TLCPolicy.objects.create(
            organization=self.org,
            space=tlc_space,
            policy_number="TLC-200",
            named_insured="Queens Shuttle",
            status=TLCPolicy.Status.PENDING,
            carrier="Progressive",
        )

        self._auth(self.owner_token)

        inv_detail = self.client.get(reverse("api-owner-space-detail", args=[inv_space.id]))
        self.assertEqual(inv_detail.status_code, status.HTTP_200_OK)
        self.assertIn("inventory_summary", inv_detail.data)
        self.assertEqual(inv_detail.data["inventory_summary"]["total_products"], 2)
        self.assertEqual(len(inv_detail.data["inventory_items"]), 2)

        low = self.client.get(
            reverse("api-owner-inventory-products"),
            {"stock_status": "low_stock"},
        )
        self.assertEqual(low.status_code, status.HTTP_200_OK)
        self.assertEqual(len(low.data["items"]), 1)
        self.assertEqual(low.data["items"][0]["sku"], "BIKE-01")

        docs_detail = self.client.get(reverse("api-owner-space-detail", args=[docs_space.id]))
        self.assertEqual(docs_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(docs_detail.data["documents_summary"]["total_records"], 1)
        self.assertEqual(len(docs_detail.data["vault_documents"]), 1)

        kh_detail = self.client.get(reverse("api-owner-space-detail", args=[kh_space.id]))
        self.assertEqual(kh_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(kh_detail.data["knowledge_summary"]["total_materials"], 1)
        materials = self.client.get(
            reverse("api-owner-knowledge-materials"),
            {"roadmap": "DMV Rules"},
        )
        self.assertEqual(materials.status_code, status.HTTP_200_OK)
        self.assertEqual(len(materials.data["articles"]), 1)

        tlc_detail = self.client.get(reverse("api-owner-space-detail", args=[tlc_space.id]))
        self.assertEqual(tlc_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(tlc_detail.data["tlc_summary"]["active_policies"], 1)
        self.assertEqual(len(tlc_detail.data["tlc_policies"]), 1)
        pending = self.client.get(
            reverse("api-owner-tlc-policies"),
            {"status": "pending"},
        )
        self.assertEqual(pending.status_code, status.HTTP_200_OK)
        self.assertEqual(len(pending.data["policies"]), 1)
        self.assertEqual(pending.data["policies"][0]["policy_number"], "TLC-200")

    def test_insurance_summary_returns_premium_and_commissions(self):
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-SUM",
            insurance_company=self.company,
            premium=Decimal("2000.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("75.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate().replace(month=12, day=31),
            stage="bound",
            status="active",
            bound_date=timezone.localdate(),
            added_by=self.agent,
        )
        payload = build_owner_insurance_summary(
            self.org,
            self.owner_mem,
            start=timezone.localdate(),
            end=timezone.localdate(),
            today=timezone.localdate(),
        )
        self.assertTrue(payload["available"])
        self.assertEqual(payload["totals"]["period_premium"], "2000.00")
        self.assertEqual(payload["totals"]["period_broker_fee"], "75.00")
        self.assertEqual(len(payload["companies"]), 1)
        self.assertEqual(payload["companies"][0]["name"], "Test Insurance Co")
        self.assertEqual(payload["companies"][0]["period_premium"], "2000.00")
        self.assertIn("earned_commission", payload["totals"])
        self.assertIn("unearned_commission", payload["totals"])

    def test_insurance_summary_commissions_follow_date_range(self):
        today = timezone.localdate()
        old_day = today - timedelta(days=120)
        for number, bound_on, premium in (("POL-NEW", today, "1000.00"), ("POL-OLD", old_day, "3000.00")):
            InsurancePolicy.objects.create(
                organization=self.org,
                client=self.client_obj,
                policy_number=number,
                insurance_company=self.company,
                premium=Decimal(premium),
                commission_rate=Decimal("10.00"),
                start_date=bound_on,
                end_date=bound_on + timedelta(days=365),
                stage="bound",
                status="active",
                bound_date=bound_on,
                added_by=self.agent,
            )
        scoped = build_owner_insurance_summary(
            self.org, self.owner_mem, start=today, end=today, today=today
        )
        book = build_owner_insurance_summary(self.org, self.owner_mem, today=today)
        self.assertEqual(scoped["totals"]["period_premium"], "1000.00")
        self.assertEqual(scoped["totals"]["period_bound_count"], 1)
        scoped_total = Decimal(scoped["totals"]["earned_commission"]) + Decimal(
            scoped["totals"]["unearned_commission"]
        )
        book_total = Decimal(book["totals"]["earned_commission"]) + Decimal(
            book["totals"]["unearned_commission"]
        )
        self.assertLess(scoped_total, book_total)
        self.assertEqual(scoped["companies"][0]["active_count"], 2)

    def test_policy_bound_notification_includes_broker_fee(self):
        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-BRK",
            insurance_company=self.company,
            premium=Decimal("1000.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("50.00"),
            start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=365),
            stage="quote",
            status="pending",
            bound_date=timezone.localdate(),
            added_by=self.agent,
        )
        policy.stage = "bound"
        policy.status = "active"
        policy.save()
        note = Notification.objects.get(user=self.owner, event_type="policy_bound", policy=policy)
        self.assertIn("broker fee $50.00", note.message)
        self.assertEqual(note.data["kind"], "insurance")
        self.assertEqual(note.data["headline"]["amount"], "150.00")
        labels = {line["label"]: line["amount"] for line in note.data["lines"]}
        self.assertEqual(labels["Broker fee"], "50.00")
        self.assertEqual(labels["Commission"], "100.00")

    def test_dmv_transaction_notifies_owner_with_fee_split(self):
        Notification.objects.all().delete()
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Mark Roe",
            service_type="registration",
            status="completed",
            dmv_fee=Decimal("60.00"),
            dmv_sales_tax=Decimal("40.00"),
            processing_fee=Decimal("35.00"),
            transaction_date=timezone.localdate(),
        )
        note = Notification.objects.get(user=self.owner, event_type="dmv_transaction")
        self.assertFalse(
            Notification.objects.filter(user=self.agent, event_type="dmv_transaction").exists()
        )
        self.assertEqual(note.data["kind"], "dmv")
        self.assertEqual(note.data["headline"]["amount"], "35.00")
        dmv_total = next(line for line in note.data["lines"] if line.get("total"))
        self.assertEqual(dmv_total["amount"], "100.00")

    def test_dmv_notification_skips_refunds_and_backdated(self):
        Notification.objects.all().delete()
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Old Entry",
            service_type="registration",
            status="completed",
            processing_fee=Decimal("25.00"),
            transaction_date=timezone.localdate() - timedelta(days=30),
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            client_name="Refunded",
            service_type="registration",
            status="refund",
            processing_fee=Decimal("25.00"),
            transaction_date=timezone.localdate(),
        )
        self.assertFalse(Notification.objects.filter(event_type="dmv_transaction").exists())

    def test_notifications_kind_filter_and_data(self):
        Notification.objects.all().delete()
        Notification.objects.create(
            user=self.owner,
            organization=self.org,
            event_type="policy_bound",
            title="Policy bound",
            message="Bound",
            data={"kind": "insurance"},
        )
        Notification.objects.create(
            user=self.owner,
            organization=self.org,
            event_type="dmv_transaction",
            title="DMV transaction",
            message="DMV",
        )
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-notifications"), {"kind": "insurance"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["notifications"]), 1)
        self.assertEqual(response.data["notifications"][0]["data"], {"kind": "insurance"})
        self.assertEqual(response.data["unread_count"], 1)
        everything = self.client.get(reverse("api-owner-notifications"))
        self.assertEqual(everything.data["unread_count"], 2)

    def test_bank_cashflow_splits_dmv_and_insurance_expenses(self):
        from core.expense_models import Expense, ExpenseLabel
        from core.owner_api import _serialize_owner_bank_cashflow

        label, _ = ExpenseLabel.objects.get_or_create(organization=self.org, name="Rent & Lease")
        today = timezone.localdate()
        Expense.objects.create(
            organization=self.org,
            label=label,
            amount=Decimal("800.00"),
            expense_date=today,
        )
        payload = _serialize_owner_bank_cashflow(self.org, today, today)
        self.assertEqual(payload["segments"]["dmv"]["total"], "800.00")
        self.assertEqual(payload["segments"]["dmv"]["count"], 1)
        self.assertEqual(payload["segments"]["insurance"]["total"], "0.00")
        self.assertEqual(payload["dmv_expenses"][0]["category"], "Rent & Lease")
        self.assertEqual(payload["dmv_expenses"][0]["segment"], "dmv")

    def test_leaderboard_credits_binds_and_dmv_jobs_per_agent(self):
        today = timezone.localdate()
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-LB",
            insurance_company=self.company,
            premium=Decimal("1000.00"),
            commission_rate=Decimal("10.00"),
            broker_fee=Decimal("40.00"),
            start_date=today,
            end_date=today + timedelta(days=365),
            stage="bound",
            status="active",
            bound_date=today,
            added_by=self.agent,
        )
        self._auth(self.owner_token)
        response = self.client.get(
            reverse("api-owner-leaderboard"),
            {"from_date": today.isoformat(), "to_date": today.isoformat()},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        top = response.data["agents"][0]
        self.assertEqual(top["user_id"], self.agent.id)
        self.assertEqual(top["rank"], 1)
        self.assertEqual(top["policies_bound"], 1)
        self.assertEqual(top["broker_fee"], "40.00")
        self.assertEqual(top["dmv_jobs"], 1)
        self.assertEqual(top["dmv_office_keeps"], "25.00")
        self.assertEqual(top["total_earned"], "165.00")
        self.assertEqual(response.data["totals"]["policies_bound"], 1)

        self._auth(self.agent_token)
        denied = self.client.get(reverse("api-owner-leaderboard"))
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_expense_watch_alerts_large_expense_and_category_jump_once(self):
        from core.expense_models import Expense, ExpenseLabel

        today = timezone.localdate()
        last_month_day = today.replace(day=1) - timedelta(days=1)
        label, _ = ExpenseLabel.objects.get_or_create(organization=self.org, name="Utilities & Electric")
        Expense.objects.create(organization=self.org, label=label, amount=Decimal("100.00"), expense_date=last_month_day)
        Notification.objects.all().delete()

        Expense.objects.create(organization=self.org, label=label, amount=Decimal("600.00"), expense_date=today)
        alerts = Notification.objects.filter(user=self.owner, event_type="expense_alert")
        self.assertEqual(alerts.count(), 2)
        titles = set(alerts.values_list("title", flat=True))
        self.assertEqual(titles, {"Large expense", "Category over last month"})
        self.assertFalse(Notification.objects.filter(user=self.agent, event_type="expense_alert").exists())

        Expense.objects.create(organization=self.org, label=label, amount=Decimal("50.00"), expense_date=today)
        self.assertEqual(
            Notification.objects.filter(user=self.owner, title="Category over last month").count(), 1
        )

    def test_expense_watch_skips_backdated_and_disabled(self):
        from core.expense_models import Expense, ExpenseLabel, ExpenseWatchSettings

        label, _ = ExpenseLabel.objects.get_or_create(organization=self.org, name="Miscellaneous")
        Notification.objects.all().delete()
        Expense.objects.create(
            organization=self.org,
            label=label,
            amount=Decimal("900.00"),
            expense_date=timezone.localdate() - timedelta(days=60),
        )
        ExpenseWatchSettings.objects.update_or_create(organization=self.org, defaults={"enabled": False})
        Expense.objects.create(
            organization=self.org, label=label, amount=Decimal("900.00"), expense_date=timezone.localdate()
        )
        self.assertFalse(Notification.objects.filter(event_type="expense_alert").exists())

    def test_expense_watch_covers_insurance_bank_expenses(self):
        from core.models import BankAccount, BankTransaction

        account = BankAccount.objects.create(
            organization=self.org, account_name="Operating", balance=Decimal("0.00")
        )
        Notification.objects.all().delete()
        BankTransaction.objects.create(
            bank_account=account,
            transaction_type=BankTransaction.TransactionType.EXPENSE,
            amount=Decimal("750.00"),
            category="Marketing",
            date=timezone.localdate(),
        )
        note = Notification.objects.get(user=self.owner, event_type="expense_alert")
        self.assertEqual(note.data["segment"], "insurance")
        self.assertEqual(note.data["headline"]["amount"], "750.00")

    def test_expense_watch_endpoint_reads_and_saves_settings(self):
        self._auth(self.owner_token)
        response = self.client.get(reverse("api-owner-expense-watch"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["settings"]["single_expense_limit"], "500.00")
        self.assertEqual(response.data["settings"]["category_jump_percent"], 20)

        saved = self.client.post(
            reverse("api-owner-expense-watch"),
            {"single_expense_limit": "250", "category_jump_percent": 35, "enabled": True},
            format="json",
        )
        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        self.assertEqual(saved.data["settings"]["single_expense_limit"], "250.00")
        self.assertEqual(saved.data["settings"]["category_jump_percent"], 35)

        bad = self.client.post(
            reverse("api-owner-expense-watch"), {"single_expense_limit": "-5"}, format="json"
        )
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)

        self._auth(self.agent_token)
        denied = self.client.post(
            reverse("api-owner-expense-watch"), {"category_jump_percent": 5}, format="json"
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
