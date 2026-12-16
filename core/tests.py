from datetime import date, timedelta

from django.test import TestCase, Client as TestClient, override_settings
from django.urls import reverse
from django.contrib.auth.models import User
from decimal import Decimal
from core.models import Organization, OrganizationMembership, Client, InsuranceCompany, InsurancePolicy, Space, Vehicle, ServiceRecord, Referral
from core.forms import ClientForm
from core.client_referral import apply_client_referral_from_form
from core.client_search import build_full_client_search_q, build_client_name_search_q
from core.dashboard_metrics import build_service_cards
from core.finance_hub_metrics import build_daily_payment_cards, build_month_goal_forecast

class InsuranceSpaceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password123")
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        # Assign membership so _get_user_organizations returns this org
        OrganizationMembership.objects.create(user=self.user, organization=self.org, is_active=True, role="owner")
        
        self.company = InsuranceCompany.objects.create(organization=self.org, name="Allstate")
        self.client = TestClient()
        self.client.login(username="testuser", password="password123")
        self.quote_date = date.today().isoformat()

    def test_add_policy_creates_client_if_not_exists(self):
        # We start with 0 clients in the organization
        self.assertEqual(Client.objects.filter(organization=self.org).count(), 0)
        
        response = self.client.post(reverse("add-insurance-policy"), {
            "organization": self.org.id,
            "client_name": "John Doe",
            "insurance_company": self.company.id,
            "policy_number": "POL-999",
            "premium": "1200.00",
            "commission_rate": "10.00",
            "stage": "bound",
            "status": "active",
            "bound_date": self.quote_date,
            "start_date": "2026-06-01",
            "end_date": "2026-12-01",
            "insurance_period_months": "6",
        })
        
        # Verify the client was automatically created
        self.assertEqual(Client.objects.filter(organization=self.org).count(), 1)
        new_client = Client.objects.filter(organization=self.org).first()
        self.assertEqual(new_client.first_name, "John")
        self.assertEqual(new_client.last_name, "Doe")
        
        # Verify the policy is associated with this new client
        policy = InsurancePolicy.objects.filter(organization=self.org).first()
        self.assertIsNotNone(policy)
        self.assertEqual(policy.client, new_client)
        self.assertEqual(policy.policy_number, "POL-999")
        self.assertEqual(policy.premium, Decimal("1200.00"))
        self.assertEqual(policy.commission_amount, Decimal("120.00"))

    def test_add_policy_requires_quote_date(self):
        response = self.client.post(reverse("add-insurance-policy"), {
            "organization": self.org.id,
            "client_name": "No Quote Date",
            "insurance_company": self.company.id,
            "policy_number": "POL-NO-QUOTE",
            "premium": "900.00",
            "commission_rate": "10.00",
            "stage": "quote",
            "status": "active",
            "start_date": "2026-06-01",
            "end_date": "2026-12-01",
            "insurance_period_months": "6",
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(InsurancePolicy.objects.filter(policy_number="POL-NO-QUOTE").exists())

    def test_add_policy_uses_existing_client_if_exists(self):
        # Create an existing client
        existing_client = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Smith",
            source="walk-in"
        )
        self.assertEqual(Client.objects.filter(organization=self.org).count(), 1)
        
        response = self.client.post(reverse("add-insurance-policy"), {
            "organization": self.org.id,
            "client_name": "Jane Smith",
            "insurance_company": self.company.id,
            "policy_number": "POL-888",
            "premium": "1000.00",
            "commission_rate": "15.00",
            "stage": "bound",
            "status": "active",
            "bound_date": self.quote_date,
            "start_date": "2026-06-01",
            "end_date": "2026-12-01",
            "insurance_period_months": "6",
        })
        
        # Check that no new client was created
        self.assertEqual(Client.objects.filter(organization=self.org).count(), 1)
        
        # Verify the policy uses the existing client
        policy = InsurancePolicy.objects.filter(organization=self.org).first()
        self.assertEqual(policy.client, existing_client)

    def test_add_policy_with_new_fields(self):
        response = self.client.post(reverse("add-insurance-policy"), {
            "organization": self.org.id,
            "client_name": "New Field Client",
            "insurance_company": self.company.id,
            "policy_number": "POL-NEW-111",
            "premium": "1500.00",
            "commission_rate": "12.50",
            "stage": "bound",
            "status": "pending",
            "insurance_type": "commercial_auto",
            "source": "google_search",
            "business_type": "renewal",
            "bound_date": "2026-06-04",
            "start_date": "2026-06-05",
            "end_date": "2026-12-05",
            "insurance_period_months": "6",
        })
        policy = InsurancePolicy.objects.filter(policy_number="POL-NEW-111").first()
        self.assertIsNotNone(policy)
        self.assertEqual(policy.status, "pending")
        self.assertEqual(policy.source, "google_search")
        self.assertEqual(policy.business_type, "renewal")
        self.assertEqual(str(policy.bound_date), "2026-06-04")

    def test_edit_policy_with_new_fields(self):
        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=Client.objects.create(organization=self.org, first_name="A", last_name="B"),
            insurance_company=self.company,
            policy_number="POL-EDIT-222",
            premium=Decimal("800.00"),
            commission_rate=Decimal("15.00"),
            start_date="2026-06-01",
            end_date="2026-12-01",
            stage="quote",
            status="active"
        )
        # Edit policy via AJAX POST
        response = self.client.post(reverse("edit-insurance-policy", args=[policy.id]), {
            "insurance_company": self.company.id,
            "client_name": "A B",
            "policy_number": "POL-EDIT-222",
            "premium": "850.00",
            "commission_rate": "15.00",
            "stage": "bound",
            "status": "rejected",
            "insurance_type": "trucking",
            "source": "meta_platform",
            "business_type": "rewrite",
            "bound_date": "2026-06-02",
            "start_date": "2026-06-03",
            "end_date": "2026-12-03",
            "insurance_period_months": "6",
        })
        policy.refresh_from_db()
        self.assertEqual(policy.status, "rejected")
        self.assertEqual(policy.source, "meta_platform")
        self.assertEqual(policy.business_type, "rewrite")
        self.assertEqual(str(policy.bound_date), "2026-06-02")
        self.assertEqual(policy.premium, Decimal("850.00"))

    def test_agent_detail_period_auditing(self):
        # Assign agent role capabilities to user
        membership = OrganizationMembership.objects.filter(user=self.user, organization=self.org).first()
        membership.can_deal_with_insurance = True
        membership.save()

        client = Client.objects.create(organization=self.org, first_name="Audited", last_name="Client")
        today = date.today()
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=self.company,
            policy_number="POL-A",
            premium=Decimal("100.00"),
            commission_rate=Decimal("15.00"),
            start_date="2026-06-01",
            end_date="2026-12-01",
            stage="bound",
            status="active",
            added_by=self.user,
            bound_date=today,
        )

        response = self.client.get(reverse("insurance-agent-detail", args=[self.user.id]) + "?period=today&crm=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["bound_count"], 1)
        self.assertEqual(response.context["total_premium"], Decimal("100.00"))


@override_settings(
    SECURE_SSL_REDIRECT=False,
    SESSION_COOKIE_SECURE=False,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class InsurancePolicyEditPermissionTests(TestCase):
    def setUp(self):
        from core.role_permissions import apply_role_permission_pack

        self.org = Organization.objects.create(name="Edit Org", city="NYC")
        self.space = Space.objects.create(organization=self.org, label="Insurance", key="insurance")
        self.company = InsuranceCompany.objects.create(organization=self.org, name="Allstate")
        self.insured = Client.objects.create(organization=self.org, first_name="Pat", last_name="Policy")
        self.owner_user = User.objects.create_user(username="polowner", password="password123")
        self.manager_user = User.objects.create_user(username="polmgr", password="password123")
        self.agent_user = User.objects.create_user(username="polagent", password="password123")
        self.other_user = User.objects.create_user(username="polother", password="password123")

        self.owner = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner_user,
            organization=self.org,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )
        apply_role_permission_pack(self.owner)
        self.manager = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.manager_user,
            organization=self.org,
            role=OrganizationMembership.Role.MANAGER,
            is_active=True,
        )
        apply_role_permission_pack(self.manager)
        self.agent = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.agent_user,
            organization=self.org,
            role=OrganizationMembership.Role.INSURANCE_AGENT,
            is_active=True,
        )
        apply_role_permission_pack(self.agent)
        self.other = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.other_user,
            organization=self.org,
            role=OrganizationMembership.Role.INSURANCE_AGENT,
            is_active=True,
        )
        apply_role_permission_pack(self.other)
        for membership in (self.owner, self.manager, self.agent, self.other):
            membership.accessible_spaces.add(self.space)

        self.policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.insured,
            insurance_company=self.company,
            policy_number="POL-OWN",
            premium=Decimal("800.00"),
            commission_rate=Decimal("15.00"),
            start_date="2026-06-01",
            end_date="2026-12-01",
            bound_date=date.today(),
            stage="bound",
            status="active",
            added_by=self.agent_user,
        )
        self.http = TestClient()

    def _edit_payload(self, **overrides):
        data = {
            "insurance_company": self.company.id,
            "client_name": "Pat Policy",
            "policy_number": "POL-OWN",
            "premium": "999.00",
            "commission_rate": "15.00",
            "stage": "bound",
            "status": "active",
            "insurance_type": "commercial_auto",
            "source": "walk_in",
            "business_type": "new_business",
            "bound_date": date.today().isoformat(),
            "start_date": "2026-06-01",
            "end_date": "2026-12-01",
            "insurance_period_months": "6",
        }
        data.update(overrides)
        return data

    def _login(self, username):
        self.http.login(username=username, password="password123")
        session = self.http.session
        session["active_organization_id"] = self.org.id
        session.save()

    def test_creator_agent_can_edit(self):
        self._login("polagent")
        response = self.http.get(reverse("edit-insurance-policy", args=[self.policy.id]))
        self.assertEqual(response.status_code, 200)
        post = self.http.post(
            reverse("edit-insurance-policy", args=[self.policy.id]),
            self._edit_payload(),
        )
        self.assertEqual(post.status_code, 302)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.premium, Decimal("999.00"))

    def test_other_agent_cannot_edit(self):
        self._login("polother")
        response = self.http.get(reverse("edit-insurance-policy", args=[self.policy.id]))
        self.assertEqual(response.status_code, 403)
        self.http.post(
            reverse("edit-insurance-policy", args=[self.policy.id]),
            self._edit_payload(premium="50.00"),
        )
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.premium, Decimal("800.00"))

    def test_manager_can_edit(self):
        self._login("polmgr")
        post = self.http.post(
            reverse("edit-insurance-policy", args=[self.policy.id]),
            self._edit_payload(premium="875.00"),
        )
        self.assertEqual(post.status_code, 302)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.premium, Decimal("875.00"))

    def test_owner_can_edit(self):
        self._login("polowner")
        post = self.http.post(
            reverse("edit-insurance-policy", args=[self.policy.id]),
            self._edit_payload(premium="910.00"),
        )
        self.assertEqual(post.status_code, 302)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.premium, Decimal("910.00"))

    def test_crm_hides_edit_for_other_agent(self):
        self._login("polother")
        response = self.http.get(reverse("insurance-policies") + "?tab=insurance")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f"editPolicy({self.policy.id})")
        self.assertNotContains(response, f"/policy/{self.policy.id}/delete/")
        self.http.logout()
        self._login("polagent")
        response = self.http.get(reverse("insurance-policies") + "?tab=insurance")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"editPolicy({self.policy.id})")
        self.assertNotContains(response, f"/policy/{self.policy.id}/delete/")
        self.http.logout()
        self._login("polowner")
        response = self.http.get(reverse("insurance-policies") + "?tab=insurance")
        self.assertContains(response, f"/policy/{self.policy.id}/delete/")
        self.http.logout()
        self._login("polmgr")
        response = self.http.get(reverse("insurance-policies") + "?tab=insurance")
        self.assertContains(response, f"/policy/{self.policy.id}/delete/")

    def test_finance_toggle_lets_agent_edit_any_policy(self):
        self.other.can_view_banking = True
        self.other.save(update_fields=["can_view_banking"])
        self._login("polother")
        response = self.http.get(reverse("edit-insurance-policy", args=[self.policy.id]))
        self.assertEqual(response.status_code, 200)
        post = self.http.post(
            reverse("edit-insurance-policy", args=[self.policy.id]),
            self._edit_payload(premium="720.00"),
        )
        self.assertEqual(post.status_code, 302)
        self.policy.refresh_from_db()
        self.assertEqual(self.policy.premium, Decimal("720.00"))
        crm = self.http.get(reverse("insurance-policies") + "?tab=insurance")
        self.assertContains(crm, f"editPolicy({self.policy.id})")

    def test_agent_cannot_delete_policy_from_crm_url(self):
        self._login("polagent")
        response = self.http.get(reverse("delete-insurance-policy", args=[self.policy.id]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(InsurancePolicy.objects.filter(id=self.policy.id).exists())

    def test_manager_and_owner_can_delete_policy(self):
        extra = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.insured,
            insurance_company=self.company,
            policy_number="POL-DEL-MGR",
            premium=Decimal("100.00"),
            commission_rate=Decimal("10.00"),
            start_date="2026-06-01",
            end_date="2026-12-01",
            bound_date=date.today(),
            stage="bound",
            status="active",
            added_by=self.agent_user,
        )
        self._login("polmgr")
        response = self.http.get(reverse("delete-insurance-policy", args=[extra.id]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(InsurancePolicy.objects.filter(id=extra.id).exists())

        self._login("polowner")
        response = self.http.get(reverse("delete-insurance-policy", args=[self.policy.id]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(InsurancePolicy.objects.filter(id=self.policy.id).exists())

    def test_crm_search_matches_full_name_case_and_policy_number(self):
        self._login("polowner")
        url = reverse("insurance-policies")
        for query in ("Pat Policy", "pat policy", "PAT POLICY", "POL-OWN", "pol-own"):
            response = self.http.get(url, {"tab": "insurance", "q": query})
            self.assertEqual(response.status_code, 200, query)
            self.assertContains(response, "POL-OWN", msg_prefix=query)

    def test_crm_live_search_partial_returns_matching_rows(self):
        self._login("polowner")
        url = reverse("insurance-policies")
        response = self.http.get(
            url,
            {"tab": "insurance", "q": "pat policy", "partial": "crm_policies"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "POL-OWN")
        self.assertContains(response, "Pat Policy")
        self.assertNotContains(response, "Search Policies")
        self.assertNotContains(response, "id=\"insCrmSearchForm\"")


class AddVehicleViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="password123")
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=self.org,
            is_active=True,
            role="owner",
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Doe",
        )
        self.client = TestClient()
        self.client.login(username="owner", password="password123")

    def test_add_vehicle_post_succeeds(self):
        response = self.client.post(
            reverse("add-vehicle", args=[self.client_obj.id]),
            {
                "vehicle_type": "passenger",
                "plate_type": "personal",
                "vin": "1HGCM82633A123456",
                "vehicle_number": "VEH-123456",
                "year": "2003",
                "make": "Honda",
                "model": "Accord",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Vehicle.objects.filter(client=self.client_obj, vin="1HGCM82633A123456").exists()
        )

    def test_add_vehicle_page_renders(self):
        response = self.client.get(reverse("add-vehicle", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Save Vehicle")
        self.assertContains(response, "clientSideVinLooksValid")
        self.assertContains(response, "isManualVehicleType")

    def test_add_vehicle_post_boat_skips_strict_vin(self):
        response = self.client.post(
            reverse("add-vehicle", args=[self.client_obj.id]),
            {
                "vehicle_type": "boat",
                "plate_type": "personal",
                "vin": "ABC12345",
                "vehicle_number": "VEH-BOAT01",
                "year": "2015",
                "make": "Sea Ray",
                "model": "210",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Vehicle.objects.filter(client=self.client_obj, vin="ABC12345", vehicle_type="boat").exists()
        )

    def test_check_vin_ajax_skips_decode_for_boat(self):
        response = self.client.get(
            reverse("check-vin"),
            {
                "vin": "ABC12345",
                "org_id": self.org.id,
                "client_id": self.client_obj.id,
                "vehicle_type": "boat",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["is_valid"])
        self.assertTrue(data["is_manual_type"])
        self.assertNotIn("decoded", data)

    def test_check_vin_ajax_decodes_passenger(self):
        with self.settings(
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
        ):
            response = self.client.get(
                reverse("check-vin"),
                {
                    "vin": "1HGCM82633A123456",
                    "org_id": self.org.id,
                    "client_id": self.client_obj.id,
                    "vehicle_type": "passenger",
                },
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["is_valid"])
        self.assertFalse(data.get("is_manual_type", False))

    def test_add_vehicle_legacy_vin_succeeds(self):
        response = self.client.post(
            reverse("add-vehicle", args=[self.client_obj.id]),
            {
                "vehicle_type": "passenger",
                "plate_type": "personal",
                "vin": "ABC12",
                "is_legacy_vin": "on",
                "vehicle_number": "VEH-LEG001",
                "year": "1975",
                "make": "Ford",
                "model": "F100",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 302)
        vehicle = Vehicle.objects.get(client=self.client_obj, vin="ABC12")
        self.assertTrue(vehicle.is_legacy_vin)

    def test_add_vehicle_legacy_vin_requires_year_make_model(self):
        response = self.client.post(
            reverse("add-vehicle", args=[self.client_obj.id]),
            {
                "vehicle_type": "passenger",
                "plate_type": "personal",
                "vin": "ABC12",
                "is_legacy_vin": "on",
                "vehicle_number": "VEH-LEG002",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Vehicle.objects.filter(client=self.client_obj, vin="ABC12").exists())

    def test_edit_vehicle_invalid_post_renders_form_not_500(self):
        vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="1HGCM82633A123456",
            year=2003,
            make="Honda",
            model="Accord",
            vehicle_type="passenger",
            plate_type="personal",
            fuel_type="gas",
        )
        response = self.client.post(
            reverse("edit-vehicle", args=[vehicle.id]),
            {
                "vehicle_type": "passenger",
                "plate_type": "personal",
                "vin": "SHORT",
                "vehicle_number": vehicle.vehicle_number or "VEH-EDIT01",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Save Changes")

    def test_edit_vehicle_legacy_vin_succeeds(self):
        vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="1HGCM82633A123456",
            year=2003,
            make="Honda",
            model="Accord",
            vehicle_type="passenger",
            plate_type="personal",
            fuel_type="gas",
        )
        response = self.client.post(
            reverse("edit-vehicle", args=[vehicle.id]),
            {
                "vehicle_type": "passenger",
                "plate_type": "personal",
                "vin": "LEGACY1",
                "is_legacy_vin": "on",
                "vehicle_number": vehicle.vehicle_number or "VEH-EDIT02",
                "year": "1978",
                "make": "Chevy",
                "model": "C10",
                "fuel_type": "gas",
            },
        )
        self.assertEqual(response.status_code, 302)
        vehicle.refresh_from_db()
        self.assertEqual(vehicle.vin, "LEGACY1")
        self.assertTrue(vehicle.is_legacy_vin)


class ClientMatchingTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Match Org", city="NYC")
        self.personal = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Doe",
            gender="female",
        )
        self.business = Client.objects.create(
            organization=self.org,
            is_commercial=True,
            business_name="Acme Fleet LLC",
            first_name="Commercial",
            last_name="Acme Fleet LLC",
        )

    def test_find_client_by_display_name_matches_personal(self):
        from core.client_matching import find_client_by_display_name

        self.assertEqual(
            find_client_by_display_name(self.org, "Jane Doe"),
            self.personal,
        )

    def test_find_client_by_display_name_matches_commercial(self):
        from core.client_matching import find_client_by_display_name

        self.assertEqual(
            find_client_by_display_name(self.org, "Acme Fleet LLC"),
            self.business,
        )

    def test_get_or_create_reuses_existing_profile(self):
        from core.client_matching import get_or_create_client_from_display_name

        client = get_or_create_client_from_display_name(self.org, "Jane Doe")
        self.assertEqual(client.id, self.personal.id)
        self.assertEqual(Client.objects.filter(organization=self.org).count(), 2)


class VehicleSoftDeleteTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Smith",
            source="walk-in"
        )

    def test_soft_deleted_vehicle_allows_duplicate_vin(self):
        # 1. Create first vehicle
        v1 = Vehicle.objects.create(
            client=self.client_obj,
            vin="1234567890ABCDEFG",
            year=2020,
            make="Toyota",
            model="Camry"
        )
        
        # 2. Soft-delete the first vehicle
        v1.delete()
        self.assertIsNotNone(v1.deleted_at)
        
        # 3. Create second vehicle with the same VIN (should succeed)
        v2 = Vehicle.objects.create(
            client=self.client_obj,
            vin="1234567890ABCDEFG",
            year=2022,
            make="Toyota",
            model="Rav4"
        )
        self.assertEqual(v2.vin, "1234567890ABCDEFG")
        
        # 4. Attempt to create a third vehicle with the same VIN while v2 is still active (should fail)
        from django.db import IntegrityError
        with self.assertRaises(IntegrityError):
            Vehicle.objects.create(
                client=self.client_obj,
                vin="1234567890ABCDEFG",
                year=2023,
                make="Toyota",
                model="Prius"
            )

    def test_duplicate_vin_across_different_clients_allowed(self):
        # 1. Create a second client
        client2 = Client.objects.create(
            organization=self.org,
            first_name="Bob",
            last_name="Johnson",
            source="walk-in"
        )
        
        # 2. Create vehicle with same VIN for client 1
        Vehicle.objects.create(
            client=self.client_obj,
            vin="1234567890ABCDEFG",
            year=2020,
            make="Toyota",
            model="Camry"
        )
        
        # 3. Create vehicle with same VIN for client 2 (should succeed)
        v2 = Vehicle.objects.create(
            client=client2,
            vin="1234567890ABCDEFG",
            year=2022,
            make="Toyota",
            model="Rav4"
        )
        self.assertEqual(v2.vin, "1234567890ABCDEFG")



class ReceiptAddressTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password123")
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        OrganizationMembership.objects.create(user=self.user, organization=self.org, is_active=True, role="owner")
        
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="John",
            last_name="Doe",
            building_no="123",
            street_address="Main St",
            city="New York",
            state="NY",
            zip_code="10001",
            source="walk-in"
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="VIN1234567890ABCD",
            vehicle_number="VEH-001"
        )
        self.client = TestClient()
        self.client.login(username="testuser", password="password123")

    def test_service_record_auto_populates_client_details_on_save(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration"
        )
        self.assertEqual(record.client_name, "John Doe")
        self.assertEqual(record.client_address, "123, Main St, New York, NY, 10001")
        self.assertEqual(record.vehicle_number, "VEH-001")
        self.assertEqual(record.vin, "VIN1234567890ABCD")

    def test_client_save_updates_associated_service_records(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration"
        )
        # Verify initial values
        self.assertEqual(record.client_address, "123, Main St, New York, NY, 10001")
        
        # Modify client address and save client
        self.client_obj.building_no = "456"
        self.client_obj.street_address = "Broadway"
        self.client_obj.save()
        
        # Refresh service record from DB and verify values updated
        record.refresh_from_db()
        self.assertEqual(record.client_address, "456, Broadway, New York, NY, 10001")

    def test_pdf_receipt_renders_with_fallback(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration"
        )
        # Clear the snapshot address to force fallback
        record.client_address = ""
        record.save()
        
        response = self.client.get(reverse("service-receipt-pdf", args=[record.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_pdf_receipt_uses_psbc_license_and_keeps_receipt_number_box(self):
        from io import BytesIO
        from pypdf import PdfReader

        self.org.psbc_license = "PSB-LIC-98765"
        self.org.email = "receipts@testpsb.com"
        self.org.state = "NY"
        self.org.save()
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
        )

        response = self.client.get(reverse("service-receipt-pdf", args=[record.id]))
        self.assertEqual(response.status_code, 200)

        pdf_text = "".join(
            page.extract_text() or "" for page in PdfReader(BytesIO(response.content)).pages
        )
        self.assertIn("PSB-LIC-98765", pdf_text)
        self.assertIn("receipts@testpsb.com", pdf_text)
        self.assertIn("00001", pdf_text)
        self.assertNotIn("RCPT", pdf_text)
        self.assertIn("Client", pdf_text)
        self.assertIn("SERVICES PROVIDED", pdf_text)
        self.assertIn("The sum of", pdf_text)
        self.assertIn(
            "This is a Liscensed Private Service Bureau, but is not an official agency",
            pdf_text,
        )
        self.assertIn(
            "of the Department of Motor Vehicles , State of New York",
            pdf_text,
        )


class AgentAuditingTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.space = Space.objects.create(organization=self.org, label="Insurance Space", key="insurance")
        self.company = InsuranceCompany.objects.create(organization=self.org, name="Geico")
        self.quote_date = date.today()
        
        # User 1: Deal with insurance
        self.user1 = User.objects.create_user(username="agent1", password="password123")
        self.m1 = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user1, organization=self.org, is_active=True, role="agent",
            can_deal_with_insurance=True, can_view_spaces=True
        )
        self.m1.accessible_spaces.add(self.space)
        
        # User 2: Deal with insurance
        self.user2 = User.objects.create_user(username="agent2", password="password123")
        self.m2 = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user2, organization=self.org, is_active=True, role="agent",
            can_deal_with_insurance=True, can_view_spaces=True
        )
        self.m2.accessible_spaces.add(self.space)
        
        # User 3: Do NOT deal with insurance
        self.user3 = User.objects.create_user(username="agent3", password="password123")
        self.m3 = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user3, organization=self.org, is_active=True, role="agent",
            can_deal_with_insurance=False, can_view_spaces=True
        )
        self.m3.accessible_spaces.add(self.space)

        # Clients
        self.client_obj1 = Client.objects.create(organization=self.org, first_name="Client", last_name="One")
        self.client_obj2 = Client.objects.create(organization=self.org, first_name="Client", last_name="Two")
        
        self.client = TestClient()
        self.client.login(username="agent1", password="password123")

    def test_auditing_metrics_calculation(self):
        # Create some policies/quotes
        # Agent 1 has:
        # - 1 quote
        # - 1 bound policy (premium 1000.00, broker_fee 50.00, commission_rate 10%)
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj1, policy_number="POL-A1",
            insurance_company=self.company, premium=Decimal("500.00"), broker_fee=Decimal("10.00"),
            commission_rate=Decimal("10.00"), stage="quote", status="active", added_by=self.user1,
            start_date="2026-06-01", end_date="2026-12-01", insurance_period_months=6, bound_date=self.quote_date
        )
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj1, policy_number="POL-A2",
            insurance_company=self.company, premium=Decimal("1000.00"), broker_fee=Decimal("50.00"),
            commission_rate=Decimal("10.00"), stage="bound", status="active", added_by=self.user1,
            start_date="2026-06-01", end_date="2026-12-01", insurance_period_months=6, bound_date=self.quote_date
        )
        
        # Agent 2 has:
        # - 1 bound policy (premium 2000.00, broker_fee 100.00, commission_rate 15%)
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj2, policy_number="POL-B1",
            insurance_company=self.company, premium=Decimal("2000.00"), broker_fee=Decimal("100.00"),
            commission_rate=Decimal("15.00"), stage="bound", status="active", added_by=self.user2,
            start_date="2026-06-01", end_date="2026-12-01", insurance_period_months=6, bound_date=self.quote_date
        )
        
        response = self.client.get(reverse("insurance-agents"))
        self.assertEqual(response.status_code, 200)
        
        # Verify only agents who can deal with insurance are in the list
        insurance_agents = response.context["insurance_agents"]
        self.assertEqual(len(insurance_agents), 2)
        agent_ids = [m.user.id for m in insurance_agents]
        self.assertIn(self.user1.id, agent_ids)
        self.assertIn(self.user2.id, agent_ids)
        self.assertNotIn(self.user3.id, agent_ids)
        
        # Verify stats calculations
        agent_stats = response.context["agent_stats"]
        self.assertEqual(len(agent_stats), 2)
        
        # Since agent_stats is sorted by premium volume descending:
        # agent2: total_premium=2000.00, total_profit=400.00 (commission 300.00 + fee 100.00 = 400.00)
        # agent1: total_premium=1000.00, total_profit=150.00 (commission 100.00 + fee 50.00 = 150.00)
        
        stats2 = agent_stats[0]
        self.assertEqual(stats2["agent"], self.user2)
        self.assertEqual(stats2["quotes_count"], 0)
        self.assertEqual(stats2["policies_bound"], 1)
        self.assertEqual(stats2["total_premium"], Decimal("2000.00"))
        self.assertEqual(stats2["total_commission"], Decimal("300.00"))
        self.assertEqual(stats2["total_broker_fee"], Decimal("100.00"))
        self.assertEqual(stats2["total_profit"], Decimal("400.00"))
        
        stats1 = agent_stats[1]
        self.assertEqual(stats1["agent"], self.user1)
        self.assertEqual(stats1["quotes_count"], 1)
        self.assertEqual(stats1["policies_bound"], 1)
        self.assertEqual(stats1["total_premium"], Decimal("1000.00"))
        self.assertEqual(stats1["total_commission"], Decimal("100.00"))
        self.assertEqual(stats1["total_broker_fee"], Decimal("50.00"))
        self.assertEqual(stats1["total_profit"], Decimal("150.00"))
        
        # Verify best performer
        self.assertEqual(response.context["best_performer"]["agent"], self.user2)

    def test_advanced_filters(self):
        # Create different policies to test filter parameters
        # Policy A
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj1, policy_number="POL-FILTER-A",
            insurance_company=self.company, premium=Decimal("1500.00"), broker_fee=Decimal("50.00"),
            commission_rate=Decimal("10.00"), stage="bound", status="active", added_by=self.user1,
            start_date="2026-06-01", end_date="2026-12-01", insurance_period_months=6, bound_date=self.quote_date
        )
        # Policy B
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj2, policy_number="POL-FILTER-B",
            insurance_company=self.company, premium=Decimal("2500.00"), broker_fee=Decimal("80.00"),
            commission_rate=Decimal("12.00"), stage="quote", status="active", added_by=self.user2,
            start_date="2026-06-15", end_date="2026-12-15", insurance_period_months=6, bound_date=self.quote_date
        )
        
        # Filter by stage = "bound"
        response = self.client.get(reverse("insurance-policies") + "?stage=bound")
        self.assertEqual(len(response.context["policies"]), 1)
        self.assertEqual(response.context["policies"][0].policy_number, "POL-FILTER-A")
        
        # Filter by agent
        response = self.client.get(reverse("insurance-policies") + f"?agent={self.user2.id}")
        self.assertEqual(len(response.context["policies"]), 1)
        self.assertEqual(response.context["policies"][0].policy_number, "POL-FILTER-B")

        # Filter by min_premium & max_premium
        response = self.client.get(reverse("insurance-policies") + "?min_premium=2000")
        self.assertEqual(len(response.context["policies"]), 1)
        self.assertEqual(response.context["policies"][0].policy_number, "POL-FILTER-B")

    def test_pagination_preserves_advanced_filters(self):
        for idx in range(13):
            InsurancePolicy.objects.create(
                organization=self.org,
                client=self.client_obj1,
                policy_number=f"POL-PAGE-{idx}",
                insurance_company=self.company,
                premium=Decimal("3000.00"),
                broker_fee=Decimal("50.00"),
                commission_rate=Decimal("10.00"),
                stage="bound",
                status="active",
                added_by=self.user1,
                business_type="renewal",
                source="referral",
                start_date="2026-06-01",
                end_date="2026-12-01",
                insurance_period_months=6,
                bound_date=self.quote_date,
            )

        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj2,
            policy_number="POL-PAGE-OTHER",
            insurance_company=self.company,
            premium=Decimal("500.00"),
            broker_fee=Decimal("10.00"),
            commission_rate=Decimal("10.00"),
            stage="quote",
            status="active",
            added_by=self.user2,
            business_type="new_business",
            source="walk_in",
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
            bound_date=self.quote_date,
        )

        query = (
            "?tab=insurance&stage=bound&business_type=renewal&source=referral"
            "&min_premium=2500&agent=" + str(self.user1.id) + "&page=2"
        )
        response = self.client.get(reverse("insurance-policies") + query)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stage_filter"], "bound")
        self.assertEqual(response.context["business_type_filter"], "renewal")
        self.assertEqual(response.context["source_filter"], "referral")
        self.assertEqual(response.context["min_premium"], "2500")
        self.assertEqual(response.context["agent_filter"], str(self.user1.id))
        self.assertEqual(response.context["crm_policies_page"].number, 2)
        self.assertIn("stage=bound", response.context["insurance_policies_query_string"])
        self.assertIn("business_type=renewal", response.context["insurance_policies_query_string"])
        self.assertIn("source=referral", response.context["insurance_policies_query_string"])
        self.assertIn("min_premium=2500", response.context["insurance_policies_query_string"])
        self.assertIn(f"agent={self.user1.id}", response.context["insurance_policies_query_string"])
        self.assertNotIn("page=", response.context["insurance_policies_query_string"])

    def test_insurance_space_filters_and_sorts_by_quote_date_month(self):
        today = date.today()
        if today.month == 1:
            prior_month_day = date(today.year - 1, 12, 10)
        else:
            prior_month_day = date(today.year, today.month - 1, 10)

        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj1,
            policy_number="POL-MONTH-CURRENT-LATE",
            insurance_company=self.company,
            premium=Decimal("900.00"),
            broker_fee=Decimal("10.00"),
            commission_rate=Decimal("10.00"),
            stage="quote",
            status="active",
            added_by=self.user1,
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
            bound_date=today.replace(day=min(28, today.day + 2)) if today.day <= 26 else today,
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj1,
            policy_number="POL-MONTH-CURRENT-EARLY",
            insurance_company=self.company,
            premium=Decimal("800.00"),
            broker_fee=Decimal("10.00"),
            commission_rate=Decimal("10.00"),
            stage="quote",
            status="active",
            added_by=self.user1,
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
            bound_date=today.replace(day=1),
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj2,
            policy_number="POL-MONTH-PRIOR",
            insurance_company=self.company,
            premium=Decimal("700.00"),
            broker_fee=Decimal("10.00"),
            commission_rate=Decimal("10.00"),
            stage="quote",
            status="active",
            added_by=self.user2,
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
            bound_date=prior_month_day,
        )

        response = self.client.get(reverse("insurance-policies") + "?tab=insurance")
        policy_numbers = [p.policy_number for p in response.context["policies"]]
        self.assertIn("POL-MONTH-CURRENT-EARLY", policy_numbers)
        self.assertIn("POL-MONTH-CURRENT-LATE", policy_numbers)
        self.assertNotIn("POL-MONTH-PRIOR", policy_numbers)
        self.assertEqual(policy_numbers[0], "POL-MONTH-CURRENT-LATE")

        response = self.client.get(
            reverse("insurance-policies") + "?tab=insurance&comp_month_offset=-1"
        )
        policy_numbers = [p.policy_number for p in response.context["policies"]]
        self.assertEqual(policy_numbers, ["POL-MONTH-PRIOR"])

    def test_policy_counts_in_its_quote_month_not_effective_or_cancel_month(self):
        today = date.today()
        this_month = today.replace(day=1)
        prior_month_day = (this_month - timedelta(days=1)).replace(day=10)

        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj1, policy_number="POL-BOUND-PRIOR-EFF-NOW",
            insurance_company=self.company, premium=Decimal("900.00"), commission_rate=Decimal("10.00"),
            stage="bound", status="active", added_by=self.user1,
            start_date=this_month, end_date=this_month + timedelta(days=180),
            bound_date=prior_month_day,
        )
        InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj2, policy_number="POL-BOUND-PRIOR-CANCEL-NOW",
            insurance_company=self.company, premium=Decimal("700.00"), commission_rate=Decimal("10.00"),
            stage="bound", status="inactive", added_by=self.user1,
            start_date=prior_month_day, end_date=prior_month_day + timedelta(days=180),
            inactive_date=this_month, bound_date=prior_month_day,
        )

        response = self.client.get(reverse("insurance-policies") + "?tab=insurance")
        current = [p.policy_number for p in response.context["policies"]]
        self.assertNotIn("POL-BOUND-PRIOR-EFF-NOW", current)
        self.assertNotIn("POL-BOUND-PRIOR-CANCEL-NOW", current)

        response = self.client.get(reverse("insurance-policies") + "?tab=insurance&comp_month_offset=-1")
        prior = [p.policy_number for p in response.context["policies"]]
        self.assertIn("POL-BOUND-PRIOR-EFF-NOW", prior)
        self.assertIn("POL-BOUND-PRIOR-CANCEL-NOW", prior)

    def test_inactive_policy_shows_prorated_unearned_before_commission_is_received(self):
        session = self.client.session
        session["active_org_id"] = self.org.id
        session.save()

        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj1,
            policy_number="POL-UNEARNED-OPEN",
            insurance_company=self.company,
            premium=Decimal("1000.00"),
            broker_fee=Decimal("0.00"),
            commission_rate=Decimal("10.00"),
            stage="bound",
            status="inactive",
            added_by=self.user1,
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
            inactive_date="2026-09-01",
            bound_date=self.quote_date,
            commission_received=False,
        )
        self.assertGreater(policy.unearned_commission, Decimal("0.00"))

        response = self.client.get(reverse("insurance-policies") + "?status=inactive&all_dates=1")
        context_policy = next(p for p in response.context["policies"] if p.id == policy.id)
        self.assertEqual(context_policy.unearned_commission, policy.unearned_commission)
        self.assertContains(response, f"Inactive (${policy.unearned_commission:.2f})")

        partial = self.client.get(
            reverse("insurance-policies") + "?partial=crm_policies&status=inactive&all_dates=1",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertContains(partial, f"Inactive (${policy.unearned_commission:.2f})")

    def test_unearned_commission_deducted_by_transactions(self):
        # Set active_org_id in session for PDF report endpoint compatibility
        session = self.client.session
        session['active_org_id'] = self.org.id
        session.save()

        # Create an inactive policy that has unearned commission
        policy = InsurancePolicy.objects.create(
            organization=self.org, client=self.client_obj1, policy_number="POL-UNEARNED",
            insurance_company=self.company, premium=Decimal("1000.00"), broker_fee=Decimal("0.00"),
            commission_rate=Decimal("10.00"), stage="bound", status="inactive", added_by=self.user1,
            start_date="2026-06-01", end_date="2026-12-01", insurance_period_months=6,
            inactive_date="2026-06-01", bound_date=self.quote_date, commission_received=True,
        )
        # Verify initial unearned commission is exactly commission_amount ($100.00)
        self.assertEqual(policy.commission_amount, Decimal("100.00"))
        self.assertEqual(policy.unearned_commission, Decimal("100.00"))

        # Access view and check initial unearned values
        response = self.client.get(reverse("insurance-policies"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_unearned_commission"], Decimal("100.00"))
        
        # Verify policy unearned in context policies list
        context_policy = next(p for p in response.context["policies"] if p.id == policy.id)
        self.assertEqual(context_policy.unearned_commission, Decimal("100.00"))

        # Create a bank account
        from .models import BankAccount, BankTransaction
        bank_account = BankAccount.objects.create(
            organization=self.org, account_name="Main Account", bank_name="Chase", balance=Decimal("1000.00")
        )

        # Log an income transaction (refund) linked to the company
        tx1 = BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.INCOME,
            amount=Decimal("40.00"),
            category="Commission Refund",
            insurance_company=self.company
        )

        # Access view and check if unearned commission has decreased by $40
        response = self.client.get(reverse("insurance-policies"))
        self.assertEqual(response.context["total_unearned_commission"], Decimal("60.00"))
        context_policy = next(p for p in response.context["policies"] if p.id == policy.id)
        self.assertEqual(context_policy.unearned_commission, Decimal("60.00"))

        # Log an expense transaction (another payback/refund) linked to the company
        tx2 = BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.EXPENSE,
            amount=Decimal("80.00"),
            category="Commission Refund",
            insurance_company=self.company
        )

        # Access view and check if unearned commission is now $0.00 (since 40 + 80 = 120 > 100)
        response = self.client.get(reverse("insurance-policies"))
        self.assertEqual(response.context["total_unearned_commission"], Decimal("0.00"))
        context_policy = next(p for p in response.context["policies"] if p.id == policy.id)
        self.assertEqual(context_policy.unearned_commission, Decimal("0.00"))

        # Verify company summaries unearned commission
        OrganizationMembership.objects.filter(user=self.user1, organization=self.org).update(can_view_banking=True)
        response = self.client.get(reverse("insurance-companies"))
        company_summary = next(c for c in response.context["company_summaries"] if c["id"] == self.company.id)
        self.assertEqual(company_summary["unearned_commission"], Decimal("0.00"))

        # Verify PDF report matches
        response_pdf = self.client.get(reverse("export-insurance-report-pdf"))
        self.assertEqual(response_pdf.status_code, 200)


class CompanyProfileCommissionTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.owner = User.objects.create_user(username="owner", password="password123")
        self.owner_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner,
            organization=self.org,
            is_active=True,
            role="agent",
            can_deal_with_insurance=True,
            can_view_banking=True,
        )
        self.company = InsuranceCompany.objects.create(organization=self.org, name="Geico")
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="John",
            last_name="Doe",
        )
        self.policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-RCV",
            insurance_company=self.company,
            premium=Decimal("1000.00"),
            broker_fee=Decimal("0.00"),
            commission_rate=Decimal("10.00"),
            stage="bound",
            status="active",
            added_by=self.owner,
            start_date="2026-06-01",
            end_date="2026-12-01",
            insurance_period_months=6,
        )
        self.client = TestClient()
        self.client.login(username="owner", password="password123")

    def test_bank_transaction_does_not_affect_received_commission(self):
        from .models import BankAccount, BankTransaction

        bank_account = BankAccount.objects.create(
            organization=self.org,
            account_name="Main",
            bank_name="Chase",
            balance=Decimal("1000.00"),
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.INCOME,
            amount=Decimal("50.00"),
            category="Commission Payment",
            insurance_company=self.company,
        )
        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_received_commission"], Decimal("0.00"))

    def test_bank_cashflow_metrics_net_profit_and_transfer_flow(self):
        from core.insurance_space_metrics import bank_cashflow_metrics
        from .models import BankAccount, BankTransaction

        bank_account = BankAccount.objects.create(
            organization=self.org,
            account_name="Treasury",
            bank_name="Chase",
            balance=Decimal("0.00"),
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.INCOME_CREDIT_TRANSFER,
            amount=Decimal("100.00"),
            category="Commission Payment",
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.EXPENSE_DEBIT_TRANSFER,
            amount=Decimal("30.00"),
            category="Payroll",
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.CREDIT_TRANSFER,
            amount=Decimal("200.00"),
            category="Internal Transfer",
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.DEBIT_TRANSFER,
            amount=Decimal("50.00"),
            category="Internal Transfer",
        )
        metrics = bank_cashflow_metrics(BankTransaction.objects.filter(bank_account=bank_account))
        self.assertEqual(metrics["income"], Decimal("100.00"))
        self.assertEqual(metrics["expense"], Decimal("30.00"))
        self.assertEqual(metrics["net_profit"], Decimal("70.00"))
        self.assertEqual(metrics["credit_transfer"], Decimal("300.00"))
        self.assertEqual(metrics["debit_transfer"], Decimal("80.00"))
        self.assertEqual(metrics["net_cash_flow"], Decimal("220.00"))

    def test_income_credit_transfer_counts_in_income_and_credit_only(self):
        from core.insurance_space_metrics import bank_cashflow_metrics
        from .models import BankAccount, BankTransaction

        bank_account = BankAccount.objects.create(
            organization=self.org,
            account_name="Treasury",
            bank_name="Chase",
            balance=Decimal("0.00"),
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.INCOME_CREDIT_TRANSFER,
            amount=Decimal("75.00"),
            category="Commission Payment",
        )
        metrics = bank_cashflow_metrics(BankTransaction.objects.filter(bank_account=bank_account))
        self.assertEqual(metrics["income"], Decimal("75.00"))
        self.assertEqual(metrics["credit_transfer"], Decimal("75.00"))
        self.assertEqual(metrics["expense"], Decimal("0.00"))
        self.assertEqual(metrics["debit_transfer"], Decimal("0.00"))

    def test_credit_transfer_only_not_counted_in_income(self):
        from core.insurance_space_metrics import bank_cashflow_metrics
        from .models import BankAccount, BankTransaction

        bank_account = BankAccount.objects.create(
            organization=self.org,
            account_name="Treasury",
            bank_name="Chase",
            balance=Decimal("0.00"),
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.CREDIT_TRANSFER,
            amount=Decimal("40.00"),
            category="Internal Transfer",
        )
        metrics = bank_cashflow_metrics(BankTransaction.objects.filter(bank_account=bank_account))
        self.assertEqual(metrics["income"], Decimal("0.00"))
        self.assertEqual(metrics["credit_transfer"], Decimal("40.00"))

    def test_credit_and_debit_transfer_update_account_balance(self):
        from .models import BankAccount, BankTransaction

        bank_account = BankAccount.objects.create(
            organization=self.org,
            account_name="Treasury",
            bank_name="Chase",
            balance=Decimal("100.00"),
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.INCOME_CREDIT_TRANSFER,
            amount=Decimal("40.00"),
            category="Internal Transfer",
        )
        BankTransaction.objects.create(
            bank_account=bank_account,
            transaction_type=BankTransaction.TransactionType.EXPENSE_DEBIT_TRANSFER,
            amount=Decimal("15.00"),
            category="Internal Transfer",
        )
        bank_account.refresh_from_db()
        self.assertEqual(bank_account.balance, Decimal("125.00"))

    def test_policy_checkbox_updates_received_commission(self):
        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.context["total_received_commission"], Decimal("0.00"))
        self.assertEqual(response.context["total_commission"], Decimal("100.00"))

        response = self.client.post(
            reverse("toggle-policy-commission-received", args=[self.policy.id]),
            {"received": "1"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["received_commission"], "100.00")
        self.assertEqual(data["earned_commission"], "0.00")

        self.policy.refresh_from_db()
        self.assertTrue(self.policy.commission_received)

        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.context["total_received_commission"], Decimal("100.00"))
        self.assertEqual(response.context["total_commission"], Decimal("0.00"))

    def _cancel_policy(self, inactive_date="2026-09-01"):
        self.policy.status = "inactive"
        self.policy.inactive_date = inactive_date
        self.policy.save()

    def _toggle(self, received):
        response = self.client.post(
            reverse("toggle-policy-commission-received", args=[self.policy.id]),
            {"received": "1" if received else "0"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_received_inactive_policy_splits_earned_and_unearned(self):
        self._cancel_policy()
        unearned = (Decimal("100.00") * Decimal(91) / Decimal(183)).quantize(Decimal("0.01"))
        earned = Decimal("100.00") - unearned

        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.context["total_commission"], earned)
        self.assertEqual(response.context["total_received_commission"], Decimal("0.00"))
        self.assertEqual(response.context["total_unearned"], Decimal("0.00"))

        data = self._toggle(True)
        self.assertEqual(data["received_commission"], f"{earned:.2f}")
        self.assertEqual(data["earned_commission"], "0.00")
        self.assertEqual(data["unearned_commission"], f"{unearned:.2f}")
        self.assertEqual(data["policy_earned"], f"{earned:.2f}")
        self.assertEqual(data["policy_unearned"], f"{unearned:.2f}")

        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.context["total_received_commission"], earned)
        self.assertEqual(response.context["total_unearned"], unearned)
        self.assertContains(response, 'id="unearnedCommissionValue"')

        data = self._toggle(False)
        self.assertEqual(data["received_commission"], "0.00")
        self.assertEqual(data["earned_commission"], f"{earned:.2f}")
        self.assertEqual(data["unearned_commission"], "0.00")

    def test_received_policy_cancelled_before_start_is_fully_unearned(self):
        self._cancel_policy("2026-05-15")
        data = self._toggle(True)
        self.assertEqual(data["received_commission"], "0.00")
        self.assertEqual(data["earned_commission"], "0.00")
        self.assertEqual(data["unearned_commission"], "100.00")

    def test_received_inactive_without_cancel_date_keeps_full_commission(self):
        self._cancel_policy(None)
        data = self._toggle(True)
        self.assertEqual(data["received_commission"], "100.00")
        self.assertEqual(data["unearned_commission"], "0.00")

    def test_refunds_larger_than_unearned_never_go_negative(self):
        from .models import BankAccount, BankTransaction

        self._cancel_policy("2026-05-15")
        self._toggle(True)
        account = BankAccount.objects.create(
            organization=self.org, account_name="Main", bank_name="Chase", balance=Decimal("500.00")
        )
        BankTransaction.objects.create(
            bank_account=account,
            transaction_type=BankTransaction.TransactionType.EXPENSE,
            amount=Decimal("250.00"),
            category="Unearned Commission Refund",
            insurance_company=self.company,
        )
        data = self._toggle(True)
        self.assertEqual(data["unearned_commission"], "0.00")

    def test_quote_cannot_be_marked_received(self):
        self.policy.stage = "quote"
        self.policy.save()
        response = self.client.post(
            reverse("toggle-policy-commission-received", args=[self.policy.id]),
            {"received": "1"},
        )
        self.assertEqual(response.status_code, 400)
        self.policy.refresh_from_db()
        self.assertFalse(self.policy.commission_received)

    def test_toggle_denied_without_finance_permission(self):
        self.owner_membership.can_view_banking = False
        self.owner_membership.save(update_fields=["can_view_banking"])

        response = self.client.get(reverse("insurance-company-detail", args=[self.company.id]))
        self.assertEqual(response.status_code, 403)

        response = self.client.post(
            reverse("toggle-policy-commission-received", args=[self.policy.id]),
            {"received": "1"},
        )
        self.assertEqual(response.status_code, 403)

    def test_policies_crm_query_string_keeps_filters_without_page(self):
        from django.test import RequestFactory
        from core.views import _query_string_without_page

        request = RequestFactory().get(
            "/company/?page=2&q=POL-CRM&stage=bound&status=active"
            "&business_type=renewal&source=referral&min_premium=2500&agent=9"
        )
        qs = _query_string_without_page(request)
        self.assertIn("q=POL-CRM", qs)
        self.assertIn("stage=bound", qs)
        self.assertIn("status=active", qs)
        self.assertIn("business_type=renewal", qs)
        self.assertIn("source=referral", qs)
        self.assertIn("min_premium=2500", qs)
        self.assertIn("agent=9", qs)
        self.assertNotIn("page=", qs)

    def test_policies_crm_pagination_preserves_filters(self):
        from django.test import override_settings

        for idx in range(16):
            InsurancePolicy.objects.create(
                organization=self.org,
                client=self.client_obj,
                policy_number=f"POL-CRM-{idx}",
                insurance_company=self.company,
                premium=Decimal("3000.00"),
                broker_fee=Decimal("50.00"),
                commission_rate=Decimal("10.00"),
                stage="bound",
                status="active",
                added_by=self.owner,
                business_type="renewal",
                source="referral",
                start_date="2026-06-01",
                end_date="2026-12-01",
                insurance_period_months=6,
            )

        query = (
            "?q=POL-CRM&stage=bound&status=active&business_type=renewal"
            "&source=referral&min_premium=2500&agent=" + str(self.owner.id) + "&page=2"
        )
        with override_settings(
            SECURE_SSL_REDIRECT=False,
            SESSION_COOKIE_SECURE=False,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        ):
            response = self.client.get(
                reverse("insurance-company-detail", args=[self.company.id]) + query
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["search_query"], "POL-CRM")
        self.assertEqual(response.context["stage_filter"], "bound")
        self.assertEqual(response.context["status_filter"], "active")
        self.assertEqual(response.context["business_type_filter"], "renewal")
        self.assertEqual(response.context["source_filter"], "referral")
        self.assertEqual(response.context["min_premium"], "2500")
        self.assertEqual(response.context["agent_filter"], str(self.owner.id))
        self.assertEqual(response.context["policies_page"].number, 2)
        qs = response.context["policies_query_string"]
        self.assertIn("q=POL-CRM", qs)
        self.assertIn("stage=bound", qs)
        self.assertIn("status=active", qs)
        self.assertIn("business_type=renewal", qs)
        self.assertIn("source=referral", qs)
        self.assertIn("min_premium=2500", qs)
        self.assertIn(f"agent={self.owner.id}", qs)
        self.assertNotIn("page=", qs)
        self.assertContains(response, "?page=1&")
        self.assertContains(response, "business_type=renewal")
        self.assertContains(response, "min_premium=2500")


class SplitPaymentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password123")
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        OrganizationMembership.objects.create(user=self.user, organization=self.org, is_active=True, role="owner")
        
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="John",
            last_name="Doe",
            source="walk-in"
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="VIN1234567890ABCD",
            vehicle_number="VEH-001"
        )
        self.client = TestClient()
        self.client.login(username="testuser", password="password123")

    def test_start_process_empty_paid_amount_2_coerced_to_zero(self):
        post_data = {
            "transaction_date": "2026-06-04",
            "service_type": "vehicle_registration",
            "status": "pending",
            "payment_method": "cash",
            "payment_method_2": "",
            "paid_amount_2": "",
            "terminal_number": "123",
            "transaction_type": "OLRS",
            "processing_fee": "100.00",
            "dmv_fee": "50.00",
            "sales_tax": "10.00",
            "dmv_sales_tax": "5.00",
            "credit_card_fee": "0.00",
            "other_fees": "0.00",
            "other_dmv_fee": "0.00",
            "paid_amount": "165.00",
            "referral_balance": "0.00",
            "notes": "Testing blank paid_amount_2"
        }
        response = self.client.post(reverse("start-process", args=[self.vehicle.id]), post_data)
        self.assertEqual(response.status_code, 302)
        
        record = ServiceRecord.objects.filter(vehicle=self.vehicle).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.paid_amount_2, Decimal("0.00"))

    def test_edit_service_empty_paid_amount_2_coerced_to_zero(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            payment_method="cash",
            paid_amount=Decimal("100.00"),
            paid_amount_2=Decimal("50.00"),
            payment_method_2="cash"
        )
        post_data = {
            "transaction_date": "2026-06-04",
            "service_type": "vehicle_registration",
            "status": "pending",
            "payment_method": "cash",
            "payment_method_2": "",
            "paid_amount_2": "",
            "terminal_number": "123",
            "transaction_type": "OLRS",
            "processing_fee": "100.00",
            "dmv_fee": "50.00",
            "sales_tax": "10.00",
            "dmv_sales_tax": "5.00",
            "credit_card_fee": "0.00",
            "other_fees": "0.00",
            "other_dmv_fee": "0.00",
            "paid_amount": "165.00",
            "referral_balance": "0.00",
            "notes": "Testing blank paid_amount_2 in edit"
        }
        response = self.client.post(reverse("edit-service", args=[record.id]), post_data)
        self.assertEqual(response.status_code, 302)
        
        record.refresh_from_db()
        self.assertEqual(record.paid_amount_2, Decimal("0.00"))
        self.assertIsNone(record.payment_method_2)

    def test_edit_service_calculates_paid_amount_1_correctly(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            payment_method="visa",
            paid_amount=Decimal("153.50"),
            paid_amount_2=Decimal("50.00"),
            payment_method_2="cash"
        )
        response = self.client.get(reverse("edit-service", args=[record.id]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("service_paid_amount_1", response.context)
        self.assertEqual(response.context["service_paid_amount_1"], Decimal("100.00"))
        self.assertIn("service_paid_amount_2", response.context)
        self.assertEqual(response.context["service_paid_amount_2"], Decimal("50.00"))


class NewsPermissionTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.owner = User.objects.create_user(username="owner", password="password123")
        self.agent = User.objects.create_user(username="agent", password="password123")
        
        # Owner membership
        OrganizationMembership.objects.create(user=self.owner, organization=self.org, is_active=True, role="owner")
        # Agent membership
        self.membership = OrganizationMembership.objects.create(user=self.agent, organization=self.org, is_active=True, role="agent")
        
        self.client = TestClient()

    def test_owner_can_manage_news(self):
        self.client.login(username="owner", password="password123")
        response = self.client.get(reverse("site-news-list"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_manage"])

    def test_agent_cannot_manage_news_by_default(self):
        self.client.login(username="agent", password="password123")
        response = self.client.get(reverse("site-news-list"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_manage"])

    def test_agent_can_manage_news_when_permitted(self):
        self.membership.can_manage_news = True
        self.membership.save()
        self.client.login(username="agent", password="password123")
        response = self.client.get(reverse("site-news-list"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_manage"])

    def test_agent_post_news_permitted(self):
        self.membership.can_manage_news = True
        self.membership.save()
        self.client.login(username="agent", password="password123")
        response = self.client.post(reverse("site-news-list"), {
            "title": "Agent Announcement",
            "content": "Announcement content here",
            "is_active": "on"
        })
        self.assertEqual(response.status_code, 302)
        
        from core.models import SiteNews
        self.assertTrue(SiteNews.objects.filter(title="Agent Announcement").exists())

    def test_owner_can_edit_news(self):
        from core.models import SiteNews
        news = SiteNews.objects.create(
            title="Original Title",
            content="Original content",
            is_active=True,
            organization=self.org,
        )
        self.client.login(username="owner", password="password123")
        response = self.client.post(reverse("site-news-list"), {
            "action": "edit",
            "news_id": news.id,
            "title": "Updated Title",
            "content": "Updated content",
        })
        self.assertEqual(response.status_code, 302)
        news.refresh_from_db()
        self.assertEqual(news.title, "Updated Title")
        self.assertEqual(news.content, "Updated content")
        self.assertFalse(news.is_active)


class SiteNewsAlertTests(TestCase):
    def setUp(self):
        self.org_a = Organization.objects.create(name="Org A", city="NYC")
        self.org_b = Organization.objects.create(name="Org B", city="LA")
        self.owner = User.objects.create_user(username="newsowner", password="password123")
        self.agent = User.objects.create_user(username="newsagent", password="password123")
        self.other_agent = User.objects.create_user(username="otheragent", password="password123")

        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner, organization=self.org_a, is_active=True, role="owner"
        )
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.agent, organization=self.org_a, is_active=True, role="agent"
        )
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.other_agent, organization=self.org_b, is_active=True, role="agent"
        )
        self.client = TestClient()

    def test_unread_badge_for_psb_members(self):
        from core.models import SiteNews

        SiteNews.objects.create(
            title="PSB Update",
            content="Important update for Org A.",
            is_active=True,
            organization=self.org_a,
            published_by=self.owner,
        )
        self.client.login(username="newsagent", password="password123")
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["site_news_unread_count"], 1)
        self.assertContains(response, "nav-news-badge")

    def test_other_psb_does_not_see_unread(self):
        from core.models import SiteNews

        SiteNews.objects.create(
            title="Org A only",
            content="Private to Org A.",
            is_active=True,
            organization=self.org_a,
            published_by=self.owner,
        )
        self.client.login(username="otheragent", password="password123")
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["site_news_unread_count"], 0)

    def test_opening_news_page_marks_all_read(self):
        from core.models import SiteNews, SiteNewsRead

        SiteNews.objects.create(
            title="One",
            content="First",
            is_active=True,
            organization=self.org_a,
        )
        SiteNews.objects.create(
            title="Two",
            content="Second",
            is_active=True,
            organization=self.org_a,
        )
        self.client.login(username="newsagent", password="password123")
        response = self.client.get(reverse("site-news-list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SiteNewsRead.objects.filter(user=self.agent).count(), 2)

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["site_news_unread_count"], 0)

    def test_mark_single_news_read_api(self):
        from core.models import SiteNews

        news = SiteNews.objects.create(
            title="API test",
            content="Mark me read.",
            is_active=True,
            organization=self.org_a,
        )
        self.client.login(username="newsagent", password="password123")
        response = self.client.post(
            reverse("mark-site-news-read"),
            {"news_id": news.id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["unread_count"], 0)

    def test_editing_news_resets_read_state(self):
        from core.models import SiteNews, SiteNewsRead

        news = SiteNews.objects.create(
            title="Original",
            content="Body",
            is_active=True,
            organization=self.org_a,
        )
        SiteNewsRead.objects.create(user=self.agent, news=news)

        self.client.login(username="newsowner", password="password123")
        self.client.post(reverse("site-news-list"), {
            "action": "edit",
            "news_id": news.id,
            "title": "Updated title",
            "content": "Body",
            "is_active": "on",
        })
        self.assertFalse(SiteNewsRead.objects.filter(user=self.agent, news=news).exists())

    def test_new_post_sets_organization(self):
        self.client.login(username="newsowner", password="password123")
        self.client.post(reverse("site-news-list"), {
            "title": "Scoped post",
            "content": "For Org A only.",
            "is_active": "on",
        })
        from core.models import SiteNews

        news = SiteNews.objects.get(title="Scoped post")
        self.assertEqual(news.organization_id, self.org_a.id)
        self.assertEqual(news.published_by_id, self.owner.id)


class KnowledgeHubTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.owner = User.objects.create_user(username="owner", password="password123")
        self.agent = User.objects.create_user(username="agent", password="password123")
        
        self.owner_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner, organization=self.org, is_active=True, role="owner"
        )
        self.agent_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.agent, organization=self.org, is_active=True, role="agent"
        )
        
        self.client = TestClient()

    def test_spaces_home_auto_creates_knowledge_hub(self):
        self.owner_membership.can_view_spaces = True
        self.owner_membership.save()
        self.client.login(username="owner", password="password123")
        response = self.client.get(reverse("spaces-home"))
        self.assertEqual(response.status_code, 200)
        
        from core.models import Space
        self.assertTrue(Space.objects.filter(organization=self.org, key="knowledge_hub").exists())

    def test_agent_cannot_view_knowledge_hub_without_accessible_spaces(self):
        self.client.login(username="agent", password="password123")
        # trigger auto-creation first
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        
        response = self.client.get(reverse("inventory-detail", args=[space.id]))
        self.assertEqual(response.status_code, 403)

    def test_agent_can_view_knowledge_hub_with_accessible_spaces(self):
        self.agent_membership.can_view_spaces = True
        self.agent_membership.save()
        self.client.login(username="agent", password="password123")
        # trigger auto-creation first
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        
        self.agent_membership.accessible_spaces.add(space)
        
        response = self.client.get(reverse("inventory-detail", args=[space.id]))
        self.assertEqual(response.status_code, 200)

    def test_owner_can_add_material(self):
        self.owner_membership.can_view_spaces = True
        self.owner_membership.save()
        self.client.login(username="owner", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        self.owner_membership.accessible_spaces.add(space)
        
        response = self.client.post(reverse("add-knowledge-material", args=[space.id]), {
            "title": "Test Guideline",
            "description": "Step 1 details",
            "step_number": 1,
            "external_url": "https://google.com"
        })
        self.assertEqual(response.status_code, 302)
        
        from core.models import KnowledgeHubMaterial
        self.assertTrue(KnowledgeHubMaterial.objects.filter(title="Test Guideline", step_number=1).exists())

    def test_agent_cannot_add_material(self):
        self.client.login(username="agent", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        
        response = self.client.post(reverse("add-knowledge-material", args=[space.id]), {
            "title": "Hack material",
            "description": "Agent adding material",
            "step_number": 2
        })
        self.assertEqual(response.status_code, 403)

    def test_owner_cannot_view_spaces_without_permission(self):
        self.client.login(username="owner", password="password123")
        response = self.client.get(reverse("spaces-home"))
        self.assertEqual(response.status_code, 403)

    def test_owner_cannot_view_space_without_accessible_spaces(self):
        self.owner_membership.can_view_spaces = True
        self.owner_membership.save()
        self.client.login(username="owner", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        response = self.client.get(reverse("inventory-detail", args=[space.id]))
        self.assertEqual(response.status_code, 403)

    def test_owner_can_view_space_with_permissions(self):
        self.owner_membership.can_view_spaces = True
        self.owner_membership.save()
        self.client.login(username="owner", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        self.owner_membership.accessible_spaces.add(space)
        response = self.client.get(reverse("inventory-detail", args=[space.id]))
        self.assertEqual(response.status_code, 200)

    def test_agent_with_permission_can_add_material(self):
        self.agent_membership.can_manage_knowledge_hub = True
        self.agent_membership.can_view_spaces = True
        self.agent_membership.save()
        
        self.client.login(username="agent", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        self.agent_membership.accessible_spaces.add(space)
        
        response = self.client.post(reverse("add-knowledge-material", args=[space.id]), {
            "title": "Allowed Material",
            "description": "Agent adding material with permission",
            "step_number": 2
        })
        self.assertEqual(response.status_code, 302)
        
        from core.models import KnowledgeHubMaterial
        self.assertTrue(KnowledgeHubMaterial.objects.filter(title="Allowed Material", step_number=2).exists())

    def test_agent_with_permission_but_without_space_access_cannot_add_material(self):
        self.agent_membership.can_manage_knowledge_hub = True
        self.agent_membership.save()
        
        self.client.login(username="agent", password="password123")
        from core.models import Space
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        
        response = self.client.post(reverse("add-knowledge-material", args=[space.id]), {
            "title": "Hack Material",
            "description": "Agent adding material without space access",
            "step_number": 2
        })
        self.assertEqual(response.status_code, 403)

    def test_agent_without_permission_cannot_delete_material(self):
        from core.models import Space, KnowledgeHubMaterial
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        material = KnowledgeHubMaterial.objects.create(space=space, title="Delete Me Agent", step_number=1)
        
        self.client.login(username="agent", password="password123")
        response = self.client.post(reverse("delete-knowledge-material", args=[material.id]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(KnowledgeHubMaterial.objects.filter(id=material.id).exists())

    def test_agent_with_permission_can_delete_material(self):
        self.agent_membership.can_manage_knowledge_hub = True
        self.agent_membership.save()
        
        from core.models import Space, KnowledgeHubMaterial
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        self.agent_membership.accessible_spaces.add(space)
        material = KnowledgeHubMaterial.objects.create(space=space, title="Delete Me Agent 2", step_number=1)
        
        self.client.login(username="agent", password="password123")
        response = self.client.post(reverse("delete-knowledge-material", args=[material.id]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(KnowledgeHubMaterial.objects.filter(id=material.id).exists())

    def test_agent_with_permission_but_without_space_access_cannot_delete_material(self):
        self.agent_membership.can_manage_knowledge_hub = True
        self.agent_membership.save()
        
        from core.models import Space, KnowledgeHubMaterial
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        material = KnowledgeHubMaterial.objects.create(space=space, title="Delete Me Agent 3", step_number=1)
        
        self.client.login(username="agent", password="password123")
        response = self.client.post(reverse("delete-knowledge-material", args=[material.id]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(KnowledgeHubMaterial.objects.filter(id=material.id).exists())

    def test_owner_can_delete_material(self):
        from core.models import Space, KnowledgeHubMaterial
        space, _ = Space.objects.get_or_create(organization=self.org, key="knowledge_hub")
        material = KnowledgeHubMaterial.objects.create(space=space, title="Delete Me", step_number=1)
        
        self.client.login(username="owner", password="password123")
        response = self.client.post(reverse("delete-knowledge-material", args=[material.id]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(KnowledgeHubMaterial.objects.filter(id=material.id).exists())

    def test_toggle_agent_knowledge_hub_permission(self):
        self.client.login(username="owner", password="password123")
        
        response = self.client.post(reverse("update-agent-permissions"), {
            "membership_id": self.agent_membership.id,
            "field": "can_manage_knowledge_hub",
            "value": "true"
        })
        self.assertEqual(response.status_code, 200)
        self.agent_membership.refresh_from_db()
        self.assertTrue(self.agent_membership.can_manage_knowledge_hub)

        # toggle off
        response = self.client.post(reverse("update-agent-permissions"), {
            "membership_id": self.agent_membership.id,
            "field": "can_manage_knowledge_hub",
            "value": "false"
        })
        self.assertEqual(response.status_code, 200)
        self.agent_membership.refresh_from_db()
        self.assertFalse(self.agent_membership.can_manage_knowledge_hub)


class ClientIntakeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="password123")
        self.org = Organization.objects.create(
            name="Test Org",
            city="NYC",
            portal_token="test-portal-token",
            is_active=True,
            is_public_intake_enabled=True,
        )
        OrganizationMembership.objects.create(user=self.user, organization=self.org, is_active=True, role="owner")
        self.client = TestClient()

    def test_public_intake_form_contains_source_dropdown(self):
        response = self.client.get(reverse("public-intake-direct", args=[self.org.portal_token]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="source"')
        self.assertContains(response, "Select how you heard about us...")
        self.assertNotContains(response, 'value="google_search" selected')
        self.assertContains(response, 'value="meta_platform"')
        self.assertContains(response, 'value="google_campaigns"')
        self.assertContains(response, 'value="website"')
        self.assertContains(response, 'value="lost_client"')

    def test_intake_views_imports_client_ip_for_rate_limit(self):
        from core import intake_views

        self.assertTrue(callable(intake_views.client_ip))

    def test_public_intake_submission_saves_source(self):
        from core.models import ClientIntake, Referral
        dealer = Referral.objects.create(organization=self.org, name="Portal Dealer", category="dealer")
        response = self.client.post(reverse("public-intake-direct", args=[self.org.portal_token]), {
            "first_name": "Intake",
            "last_name": "Test",
            "gender": "male",
            "phone_number": "1234567890",
            "vin": "12345678901234567",
            "source": "dealer",
            "referral_select": str(dealer.id),
            "services": ["registration_title"],
            "vehicle_type": "passenger",
            "fuel_type": "gas",
        })
        # Check redirect to success page
        self.assertEqual(response.status_code, 302)
        # Verify intake object is created and has correct source
        intake = ClientIntake.objects.filter(organization=self.org).first()
        self.assertIsNotNone(intake)
        self.assertEqual(intake.source, "dealer")

    def test_public_intake_submission_saves_fee_estimates(self):
        from core.models import ClientIntake

        response = self.client.post(reverse("public-intake-direct", args=[self.org.portal_token]), {
            "first_name": "Intake",
            "last_name": "Fees",
            "gender": "male",
            "phone_number": "1234567890",
            "vin": "12345678901234568",
            "source": "walk_in",
            "services": ["registration_title"],
            "vehicle_type": "passenger",
            "fuel_type": "gas",
            "estimated_sales_tax": "125.50",
            "estimated_dmv_fees": "89.00",
        })
        self.assertEqual(response.status_code, 302)
        intake = ClientIntake.objects.filter(organization=self.org, last_name="Fees").first()
        self.assertIsNotNone(intake)
        self.assertEqual(intake.estimated_sales_tax, Decimal("125.50"))
        self.assertEqual(intake.estimated_dmv_fees, Decimal("89.00"))

    def test_public_intake_shows_ny_fee_section_for_ny_org(self):
        response = self.client.get(reverse("public-intake-direct", args=[self.org.portal_token]))
        self.assertContains(response, "Estimate NY DMV Costs")
        self.assertContains(response, "NY Sales Tax Calculator")
        self.assertContains(response, "process.dmv.ny.gov/regfeecalc")

    def test_public_intake_hides_ny_fee_section_for_non_ny_org(self):
        self.org.state = "CT"
        self.org.save(update_fields=["state"])
        response = self.client.get(reverse("public-intake-direct", args=[self.org.portal_token]))
        self.assertNotContains(response, "Estimate NY DMV Costs")

    def test_approve_intake_propagates_source_to_client(self):
        from core.models import ClientIntake
        intake = ClientIntake.objects.create(
            organization=self.org,
            first_name="Intake",
            last_name="Test",
            gender="male",
            phone_number="1234567890",
            vin="12345678901234567",
            source="meta_platform",
        )
        self.client.login(username="owner", password="password123")
        response = self.client.post(reverse("approve-intake", args=[intake.id]))
        self.assertEqual(response.status_code, 302) # Redirects to dashboard
        
        # Verify client was created with the correct source
        client = Client.objects.filter(organization=self.org, first_name="Intake").first()
        self.assertIsNotNone(client)
        self.assertEqual(client.source, "meta_platform")

    def test_intake_rejects_non_pdf_insurance_id_card(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        pdf = SimpleUploadedFile("id.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        jpg = SimpleUploadedFile("id.jpg", b"fakejpg", content_type="image/jpeg")
        base = {
            "first_name": "Intake",
            "last_name": "Test",
            "gender": "male",
            "phone_number": "1234567890",
            "vin": "12345678901234567",
            "source": "walk_in",
            "services": ["registration_title"],
            "vehicle_type": "passenger",
            "fuel_type": "gas",
        }
        ok = self.client.post(
            reverse("public-intake-direct", args=[self.org.portal_token]),
            {**base, "insurance_id_card": pdf},
        )
        self.assertEqual(ok.status_code, 302)
        bad = self.client.post(
            reverse("public-intake-direct", args=[self.org.portal_token]),
            {**base, "insurance_id_card": jpg},
        )
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, "Insurance ID card must be a PDF file.")

    def test_approve_intake_copies_insurance_id_to_client_documents(self):
        from core.models import ClientIntake, ServiceDocument
        from django.core.files.uploadedfile import SimpleUploadedFile

        pdf = SimpleUploadedFile("insurance-card.pdf", b"%PDF-1.4 insurance", content_type="application/pdf")
        intake = ClientIntake.objects.create(
            organization=self.org,
            first_name="Doc",
            last_name="Upload",
            gender="male",
            phone_number="1234567890",
            vin="VIN12345678901234",
            source="referral",
        )
        intake.insurance_id_card.save("insurance-card.pdf", pdf, save=True)
        self.client.login(username="owner", password="password123")
        response = self.client.post(reverse("approve-intake", args=[intake.id]))
        self.assertEqual(response.status_code, 302)
        client = Client.objects.filter(organization=self.org, first_name="Doc").first()
        self.assertIsNotNone(client)
        doc = ServiceDocument.objects.filter(
            vehicle__client=client,
            document_type="insurance_id",
        ).first()
        self.assertIsNotNone(doc)
        self.assertEqual(doc.display_name, "Insurance ID Card")


class PortalIntakeListTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="intakeowner", password="password123")
        self.agent = User.objects.create_user(username="intakeagent", password="password123")
        self.org = Organization.objects.create(
            name="Portal Org",
            city="NYC",
            portal_token="portal-crm-token",
            is_active=True,
            is_public_intake_enabled=True,
        )
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner,
            organization=self.org,
            is_active=True,
            role="owner",
        )
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.agent,
            organization=self.org,
            is_active=True,
            role="agent",
        )
        self.http = TestClient()

    def test_owner_can_access_portal_intake_crm(self):
        from core.models import ClientIntake

        ClientIntake.objects.create(
            organization=self.org,
            first_name="Portal",
            last_name="Client",
            gender="male",
            phone_number="5551234567",
            vin="1HGBH41JXMN109186",
            source="walk_in",
            status=ClientIntake.Status.APPROVED,
            processed_by=self.owner,
        )
        client = Client.objects.create(
            organization=self.org,
            first_name="Portal",
            last_name="Client",
            gender="male",
            phone_number="5551234567",
        )
        Vehicle.objects.create(
            client=client,
            vin="1HGBH41JXMN109186",
            vehicle_type="passenger",
            fuel_type="gas",
        )
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(reverse("portal-intake-list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Portal Client")
        self.assertContains(response, "client-name-link")
        self.assertContains(response, reverse("client-detail", args=[client.id]))
        self.assertContains(response, "intakeowner")

    def test_agent_can_access_portal_intake_crm(self):
        from core.models import ClientIntake

        ClientIntake.objects.create(
            organization=self.org,
            first_name="Agent",
            last_name="View",
            gender="male",
            phone_number="5559998888",
            vin="VINAGENT123456789",
            source="walk_in",
            status=ClientIntake.Status.PENDING,
        )
        self.http.login(username="intakeagent", password="password123")
        response = self.http.get(reverse("portal-intake-list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Agent View")

    def test_portal_disabled_when_feature_flag_off(self):
        self.org.is_public_intake_enabled = False
        self.org.save()
        response = self.http.get(reverse("public-intake-direct", args=[self.org.portal_token]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Intake Portal Unavailable")
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(reverse("portal-intake-list"))
        self.assertEqual(response.status_code, 403)
        self.http.login(username="intakeagent", password="password123")
        response = self.http.get(reverse("portal-intake-list"))
        self.assertEqual(response.status_code, 403)

    def test_dashboard_shows_portal_intake_button_for_owner(self):
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Portal Intakes")
        self.assertContains(response, "NY Sales Tax Calculator")
        self.assertContains(response, "process.dmv.ny.gov/regfeecalc")

    def test_dashboard_shows_portal_intake_chip_for_agent(self):
        self.http.login(username="intakeagent", password="password123")
        response = self.http.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Portal Intakes")

    def test_dashboard_hides_portal_intake_button_when_disabled(self):
        self.org.is_public_intake_enabled = False
        self.org.save()
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Portal Intakes")

    def test_portal_intake_crm_filters_by_status(self):
        from core.models import ClientIntake

        ClientIntake.objects.create(
            organization=self.org,
            first_name="Pending",
            last_name="One",
            gender="male",
            phone_number="5551111111",
            vin="VIN11111111111111",
            source="walk_in",
            status=ClientIntake.Status.PENDING,
        )
        ClientIntake.objects.create(
            organization=self.org,
            first_name="Done",
            last_name="Two",
            gender="male",
            phone_number="5552222222",
            vin="VIN22222222222222",
            source="walk_in",
            status=ClientIntake.Status.APPROVED,
            processed_by=self.owner,
        )
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(reverse("portal-intake-list"), {"status": "pending"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pending One")
        self.assertNotContains(response, "Done Two")

    def test_owner_sees_intake_source_profit_cards(self):
        from datetime import date

        from core.models import Referral

        referral = Referral.objects.create(
            organization=self.org,
            name="Intake Profit Partner",
            referral_fee=Decimal("20.00"),
        )
        client = Client.objects.create(
            organization=self.org,
            first_name="Profit",
            last_name="Client",
            gender="male",
            phone_number="5554443333",
            source="walk_in",
        )
        vehicle = Vehicle.objects.create(
            client=client,
            vin="VINPROFIT12345678",
            vehicle_type="passenger",
            fuel_type="gas",
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            vehicle=vehicle,
            referral=referral,
            service_type="vehicle_registration",
            source="walk_in",
            processing_fee=Decimal("100.00"),
            transaction_date=date(2026, 6, 10),
            status="completed",
            receipt_number=f"RCPT-INTAKE-CRM-{self.org.id}",
        )
        self.http.login(username="intakeowner", password="password123")
        response = self.http.get(
            reverse("portal-intake-list"),
            {
                "profit_period": "custom",
                "profit_date_from": "2026-06-01",
                "profit_date_to": "2026-06-30",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Net Profit by Acquisition Source")
        self.assertContains(response, "Filtered by service transaction date")
        self.assertContains(response, "$80.00")

        outside_range = self.http.get(
            reverse("portal-intake-list"),
            {
                "profit_period": "custom",
                "profit_date_from": "2026-07-01",
                "profit_date_to": "2026-07-31",
            },
        )
        self.assertEqual(outside_range.status_code, 200)
        self.assertNotContains(outside_range, "$80.00")

        all_time = self.http.get(
            reverse("portal-intake-list"),
            {"profit_period": "all"},
        )
        self.assertEqual(all_time.status_code, 200)
        self.assertContains(all_time, "$80.00")

    def test_agent_does_not_see_intake_source_profit_cards(self):
        self.http.login(username="intakeagent", password="password123")
        response = self.http.get(reverse("portal-intake-list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Net Profit by Acquisition Source")


class AgentServiceAuditTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        self.owner = User.objects.create_user(username="auditowner", password="password123")
        self.agent = User.objects.create_user(username="auditagent", password="password123")
        self.org = Organization.objects.create(name="Audit Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner,
            organization=self.org,
            is_active=True,
            role="owner",
        )
        self.agent_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.agent,
            organization=self.org,
            is_active=True,
            role="agent",
        )
        self.http = TestClient()
        self.today = date.today()
        self.yesterday = self.today - timedelta(days=1)

    def test_today_audit_uses_transaction_date_not_created_at(self):
        from django.utils import timezone as dj_tz

        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            service_type="vehicle_registration",
            processing_fee=Decimal("75.00"),
            transaction_date=self.today,
            receipt_number=f"RCPT-AUDIT-TODAY-{self.org.id}",
        )
        old_record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.agent,
            service_type="vehicle_registration",
            processing_fee=Decimal("25.00"),
            transaction_date=self.yesterday,
            receipt_number=f"RCPT-AUDIT-YDAY-{self.org.id}",
        )
        ServiceRecord.objects.filter(pk=old_record.pk).update(created_at=dj_tz.now())

        self.http.login(username="auditowner", password="password123")
        response = self.http.get(
            reverse("agent-audit", args=[self.agent_membership.id]),
            {"period": "today"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_records"], 1)
        self.assertEqual(response.context["total_profit"], Decimal("75.00"))


class DocumentsSpaceTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Docs Org", city="NYC")
        self.owner = User.objects.create_user(username="docsowner", password="password123")
        self.owner_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner,
            organization=self.org,
            is_active=True,
            role="owner",
            can_view_spaces=True,
            can_manage_documents=True,
        )
        self.space = Space.objects.create(
            organization=self.org,
            key="documents",
            label="Documents",
            description="Document records",
        )
        self.owner_membership.accessible_spaces.add(self.space)
        self.client = TestClient()
        self.client.login(username="docsowner", password="password123")

    def test_spaces_home_creates_documents_space(self):
        response = self.client.get(reverse("spaces-home"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Space.objects.filter(organization=self.org, key="documents").exists())

    def test_documents_space_renders(self):
        response = self.client.get(reverse("inventory-detail", args=[self.space.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Documents")
        self.assertContains(response, "Document Type")

    def test_no_default_document_types_seeded(self):
        from core.models import SpaceDocumentType

        self.client.get(reverse("inventory-detail", args=[self.space.id]))
        self.assertEqual(SpaceDocumentType.objects.filter(space=self.space).count(), 0)

    def test_add_folder_and_record(self):
        from core.models import DocumentFolder, SpaceDocumentRecord, SpaceDocumentType

        response = self.client.post(
            reverse("add-document-folder", args=[self.space.id]),
            {"name": "DMV Forms"},
        )
        self.assertEqual(response.status_code, 302)
        folder = DocumentFolder.objects.get(space=self.space, name="DMV Forms")
        doc_type = SpaceDocumentType.objects.create(
            space=self.space,
            organization=self.org,
            name="MV-82",
        )
        response = self.client.post(
            reverse("add-document-record", args=[self.space.id]),
            {
                "folder_id": folder.id,
                "document_type": doc_type.id,
                "order_number": "ORD-100",
                "range_start": "5001",
                "range_end": "5100",
                "quantity": "250",
            },
        )
        self.assertEqual(response.status_code, 302)
        record = SpaceDocumentRecord.objects.get(space=self.space)
        self.assertTrue(record.record_number.startswith("DOC-"))
        self.assertEqual(record.order_number, "ORD-100")
        self.assertEqual(record.range_start, "5001")
        self.assertEqual(record.range_end, "5100")
        self.assertEqual(record.quantity, 250)
        self.assertEqual(record.added_by, self.owner)

    def test_rename_folder_and_document_type(self):
        from core.models import DocumentFolder, SpaceDocumentType

        folder = DocumentFolder.objects.create(
            space=self.space,
            organization=self.org,
            name="Old Folder",
            created_by=self.owner,
        )
        doc_type = SpaceDocumentType.objects.create(
            space=self.space,
            organization=self.org,
            name="Old Type",
        )

        response = self.client.post(
            reverse("edit-document-folder", args=[folder.id]),
            {"name": "New Folder", "redirect_folder_id": folder.id},
        )
        self.assertEqual(response.status_code, 302)
        folder.refresh_from_db()
        self.assertEqual(folder.name, "New Folder")

        response = self.client.post(
            reverse("edit-document-type", args=[doc_type.id]),
            {"name": "New Type", "folder_id": folder.id},
        )
        self.assertEqual(response.status_code, 302)
        doc_type.refresh_from_db()
        self.assertEqual(doc_type.name, "New Type")

    def _record_with_file(self):
        from django.core.files.base import ContentFile
        from core.models import SpaceDocumentRecord, SpaceDocumentType

        self.doc_type = SpaceDocumentType.objects.create(space=self.space, organization=self.org, name="MV-82")
        self.other_type = SpaceDocumentType.objects.create(space=self.space, organization=self.org, name="MV-900")
        record = SpaceDocumentRecord(
            space=self.space, organization=self.org, document_type=self.doc_type,
            order_number="ORD-1", quantity=10, notes="old", added_by=self.owner,
        )
        record.file.save("manifest.pdf", ContentFile(b"%PDF-1.4"), save=False)
        record.save()
        return record

    def test_edit_record_updates_details_and_keeps_file(self):
        record = self._record_with_file()
        file_name = record.file.name
        response = self.client.post(
            reverse("edit-document-record", args=[record.id]),
            {
                "document_type": self.other_type.id,
                "order_number": "ORD-2",
                "range_start": "100",
                "range_end": "200",
                "quantity": "25",
                "notes": "updated",
            },
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.document_type, self.other_type)
        self.assertEqual(record.order_number, "ORD-2")
        self.assertEqual((record.range_start, record.range_end), ("100", "200"))
        self.assertEqual(record.quantity, 25)
        self.assertEqual(record.notes, "updated")
        self.assertEqual(record.file.name, file_name)
        record.file.delete(save=False)

    def test_edit_record_rejects_type_from_another_space_and_non_managers(self):
        from core.models import SpaceDocumentType

        record = self._record_with_file()
        foreign_space = Space.objects.create(organization=self.org, key="documents_other", label="X")
        foreign_type = SpaceDocumentType.objects.create(space=foreign_space, organization=self.org, name="Z")
        response = self.client.post(
            reverse("edit-document-record", args=[record.id]), {"document_type": foreign_type.id}
        )
        self.assertEqual(response.status_code, 404)

        self.owner_membership.role = "agent"
        self.owner_membership.can_manage_documents = False
        self.owner_membership.save()
        response = self.client.post(
            reverse("edit-document-record", args=[record.id]),
            {"document_type": self.other_type.id, "order_number": "HACK"},
        )
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.order_number, "ORD-1")
        record.file.delete(save=False)

    def test_records_table_shows_edit_action(self):
        record = self._record_with_file()
        response = self.client.get(reverse("inventory-detail", args=[self.space.id]))
        self.assertContains(response, reverse("edit-document-record", args=[record.id]))
        self.assertContains(response, 'id="editRecordModal"')
        record.file.delete(save=False)

    def test_folder_record_row_has_rename_icon(self):
        from core.models import DocumentFolder

        record = self._record_with_file()
        folder = DocumentFolder.objects.create(
            space=self.space, organization=self.org, name="DMV Forms", created_by=self.owner,
        )
        record.folder = folder
        record.save(update_fields=["folder"])
        response = self.client.get(reverse("inventory-detail", args=[self.space.id]), {"folder": folder.id})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("rename-document-record", args=[record.id]))
        self.assertContains(response, 'title="Rename document"')
        self.assertContains(response, 'id="renameRecordModal"')
        self.assertContains(response, "manifest.pdf")
        record.file.delete(save=False)

    def test_rename_record_saves_file_under_the_new_name(self):
        record = self._record_with_file()
        old_name = record.file.name
        response = self.client.post(
            reverse("rename-document-record", args=[record.id]),
            {"name": "Correct MV-82"},
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.label, "Correct MV-82")
        self.assertTrue(record.file.name.endswith("/Correct MV-82.pdf"), record.file.name)
        self.assertNotEqual(record.file.name, old_name)
        with record.file.open("rb") as saved:
            self.assertTrue(saved.read().startswith(b"%PDF"))
        self.assertFalse(record.file.storage.exists(old_name))
        record.file.delete(save=False)

    def test_rename_keeps_real_file_type_when_the_typed_name_has_another(self):
        record = self._record_with_file()
        response = self.client.post(
            reverse("rename-document-record", args=[record.id]),
            {"name": "Correct MV-82.docx"},
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.label, "Correct MV-82.pdf")
        self.assertTrue(record.file.name.endswith("/Correct MV-82.pdf"), record.file.name)
        record.file.delete(save=False)

    def test_rename_record_without_a_file_saves_the_label(self):
        from core.models import SpaceDocumentRecord, SpaceDocumentType

        doc_type = SpaceDocumentType.objects.create(space=self.space, organization=self.org, name="MV-82")
        record = SpaceDocumentRecord.objects.create(
            space=self.space, organization=self.org, document_type=doc_type, added_by=self.owner,
        )
        response = self.client.post(
            reverse("rename-document-record", args=[record.id]),
            {"name": "Desk copy"},
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.label, "Desk copy")
        self.assertFalse(record.file)

    def test_rename_rejects_blank_name_and_non_managers(self):
        record = self._record_with_file()
        response = self.client.post(reverse("rename-document-record", args=[record.id]), {"name": "   "})
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.label, "")
        self.assertTrue(record.file.name.endswith("manifest.pdf"))

        self.owner_membership.role = "agent"
        self.owner_membership.can_manage_documents = False
        self.owner_membership.save()
        response = self.client.post(
            reverse("rename-document-record", args=[record.id]),
            {"name": "Should Not Stick"},
        )
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.label, "")
        record.file.delete(save=False)

    def test_rename_does_not_overwrite_another_file_in_the_folder(self):
        from django.core.files.base import ContentFile
        from core.models import SpaceDocumentRecord

        first = self._record_with_file()
        self.client.post(reverse("rename-document-record", args=[first.id]), {"name": "Shared Name"})
        first.refresh_from_db()
        second = SpaceDocumentRecord(
            space=self.space, organization=self.org, document_type=self.doc_type, added_by=self.owner,
        )
        second.file.save("other.pdf", ContentFile(b"%PDF-other"), save=False)
        second.save()
        self.client.post(reverse("rename-document-record", args=[second.id]), {"name": "Shared Name"})
        second.refresh_from_db()
        self.assertEqual(second.label, "Shared Name 2")
        self.assertTrue(second.file.name.endswith("/Shared Name 2.pdf"), second.file.name)
        self.assertNotEqual(second.file.name, first.file.name)
        with first.file.open("rb") as saved:
            self.assertTrue(saved.read().startswith(b"%PDF-1.4"))
        with second.file.open("rb") as saved:
            self.assertEqual(saved.read(), b"%PDF-other")
        first.file.delete(save=False)
        second.file.delete(save=False)


class MotorclubTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Motor Org", city="NYC")
        self.owner = User.objects.create_user(username="mcowner", password="password123")
        self.owner_membership = OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner,
            organization=self.org,
            is_active=True,
            role="owner",
            can_view_spaces=True,
        )
        self.space = Space.objects.create(
            organization=self.org,
            key="motorclub",
            label="Motor Club",
            description="Roadside assistance",
        )
        self.owner_membership.accessible_spaces.add(self.space)
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Road",
            last_name="Runner",
        )
        self.client = TestClient()
        self.client.login(username="mcowner", password="password123")

    def test_spaces_home_creates_motorclub_space(self):
        response = self.client.get(reverse("spaces-home"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Space.objects.filter(organization=self.org, key="motorclub").exists())

    def test_motorclub_space_renders(self):
        response = self.client.get(reverse("inventory-detail", args=[self.space.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Motor Club")

    def test_add_membership_and_profit_split(self):
        from core.models import MotorclubConfig, MotorclubMembership
        from core.motorclub_crm import split_profits_for_tier

        config = MotorclubConfig.objects.create(organization=self.org, tier_50_provider_take=Decimal("28.00"))
        provider, psb = split_profits_for_tier(50, config)
        self.assertEqual(provider, Decimal("28.00"))
        self.assertEqual(psb, Decimal("22.00"))

        response = self.client.post(reverse("add-motorclub-membership", args=[self.space.id]), {
            "client_id": self.client_obj.id,
            "tier": "50",
            "channel": "insurance_client",
            "status": "active",
        })
        self.assertEqual(response.status_code, 302)
        membership = MotorclubMembership.objects.get(client=self.client_obj)
        self.assertEqual(membership.tier, 50)
        self.assertTrue(membership.membership_number.startswith("MC-"))

    def test_client_profile_hides_motorclub_without_membership(self):
        response = self.client.get(reverse("client-detail", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Active Roadside Plan")
        self.assertNotContains(response, "Motor Club history on file")

    def test_client_profile_shows_motorclub_card(self):
        from datetime import date

        from core.models import MotorclubMembership

        MotorclubMembership.objects.create(
            organization=self.org,
            space=self.space,
            client=self.client_obj,
            tier=75,
            channel="direct",
            status="active",
            start_date=date(2026, 1, 15),
            end_date=date(2027, 1, 15),
            provider_profit=Decimal("42.00"),
            psb_profit=Decimal("33.00"),
            added_by=self.owner,
        )
        response = self.client.get(reverse("client-detail", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Motor Club")
        self.assertContains(response, "cpp-motorclub-icon")
        self.assertContains(response, "$75")
        self.assertContains(response, "Jan 15, 2026")
        self.assertNotContains(response, "PSB profit")

    def test_client_profile_finds_motorclub_via_insurance_policy_link(self):
        from datetime import date

        from core.models import InsuranceCompany, InsurancePolicy, MotorclubMembership

        other_client = Client.objects.create(
            organization=self.org,
            first_name="Road",
            last_name="Runner",
        )
        company = InsuranceCompany.objects.create(organization=self.org, name="Geico")
        policy = InsurancePolicy.objects.create(
            organization=self.org,
            client=self.client_obj,
            policy_number="POL-MC-LINK",
            insurance_company=company,
            premium=Decimal("1000.00"),
            commission_rate=Decimal("10.00"),
            stage="bound",
            status="active",
            added_by=self.owner,
            start_date="2026-05-01",
            end_date="2026-11-01",
        )
        MotorclubMembership.objects.create(
            organization=self.org,
            space=self.space,
            client=other_client,
            insurance_policy=policy,
            tier=50,
            channel="insurance_client",
            status="active",
            start_date=date(2026, 2, 1),
            end_date=date(2027, 2, 1),
            provider_profit=Decimal("28.00"),
            psb_profit=Decimal("22.00"),
            added_by=self.owner,
        )

        response = self.client.get(reverse("client-detail", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cpp-motorclub-icon")
        self.assertContains(response, "$50")
        self.assertContains(response, "Active Roadside Plan")

    def test_client_profile_finds_motorclub_via_matching_ssn(self):
        from datetime import date

        from core.models import MotorclubMembership

        self.client_obj.ssn = "123-45-6789"
        self.client_obj.save()
        duplicate_client = Client.objects.create(
            organization=self.org,
            first_name="Road",
            last_name="Runner",
            ssn="123-45-6789",
        )
        MotorclubMembership.objects.create(
            organization=self.org,
            space=self.space,
            client=duplicate_client,
            tier=35,
            channel="direct",
            status="active",
            start_date=date(2026, 3, 1),
            end_date=date(2027, 3, 1),
            provider_profit=Decimal("20.00"),
            psb_profit=Decimal("15.00"),
            added_by=self.owner,
        )

        response = self.client.get(reverse("client-detail", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cpp-motorclub-icon")
        self.assertContains(response, "$35")

    def test_add_membership_from_client_syncs_to_crm(self):
        from core.models import MotorclubMembership

        response = self.client.post(
            reverse("add-motorclub-membership-client", args=[self.client_obj.id]),
            {
                "tier": "35",
                "channel": "direct",
                "status": "active",
                "start_date": "2026-06-01",
                "end_date": "2027-06-01",
            },
        )
        self.assertEqual(response.status_code, 302)
        membership = MotorclubMembership.objects.get(client=self.client_obj)
        self.assertEqual(membership.tier, 35)
        self.assertEqual(str(membership.start_date), "2026-06-01")
        self.assertIn("tab=members", response.url)

        crm_response = self.client.get(reverse("inventory-detail", args=[self.space.id]) + "?tab=members")
        self.assertContains(crm_response, self.client_obj.name)
        self.assertContains(crm_response, "Delete")


class UnearnedCommissionCalculationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Org", city="NYC")
        self.user = User.objects.create_user(username="agent", password="password123")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user, organization=self.org, is_active=True, role="owner",
        )
        self.company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        self.client_obj = Client.objects.create(
            organization=self.org, first_name="Jane", last_name="Smith",
        )

    def _create_policy(self, **kwargs):
        defaults = {
            "organization": self.org,
            "client": self.client_obj,
            "policy_number": "POL-UNEARNED-CALC",
            "insurance_company": self.company,
            "premium": Decimal("1000.00"),
            "broker_fee": Decimal("0.00"),
            "commission_rate": Decimal("12.00"),
            "stage": "bound",
            "status": "inactive",
            "added_by": self.user,
            "start_date": "2026-05-01",
            "end_date": "2026-11-01",
            "insurance_period_months": 6,
            "inactive_date": "2026-06-08",
        }
        defaults.update(kwargs)
        return InsurancePolicy.objects.create(**defaults)

    def test_mid_term_cancellation_prorates_unearned(self):
        policy = self._create_policy()
        self.assertEqual(policy.commission_amount, Decimal("120.00"))
        term_days = (policy.end_date - policy.start_date).days
        remaining_days = (policy.end_date - policy.inactive_date).days
        expected = (Decimal("120.00") * Decimal(remaining_days) / Decimal(term_days)).quantize(
            Decimal("0.01")
        )
        self.assertEqual(policy.unearned_commission, expected)
        self.assertLess(policy.unearned_commission, policy.commission_amount)

    def test_longer_end_date_not_capped_by_insurance_period_months(self):
        """Regression: 12-month term with 6-month period must not return full commission."""
        policy = self._create_policy(
            end_date="2027-05-01",
            insurance_period_months=6,
        )
        term_days = (policy.end_date - policy.start_date).days
        remaining_days = (policy.end_date - policy.inactive_date).days
        expected = (Decimal("120.00") * Decimal(remaining_days) / Decimal(term_days)).quantize(
            Decimal("0.01")
        )
        self.assertEqual(policy.unearned_commission, expected)
        self.assertLess(policy.unearned_commission, Decimal("120.00"))

    def test_cancel_on_effective_date_returns_full_commission(self):
        policy = self._create_policy(inactive_date="2026-05-01")
        self.assertEqual(policy.unearned_commission, Decimal("120.00"))

    def test_cancel_before_effective_date_returns_full_commission(self):
        policy = self._create_policy(inactive_date="2026-04-15")
        self.assertEqual(policy.unearned_commission, Decimal("120.00"))

    def test_cancel_on_or_after_expiration_returns_zero(self):
        policy = self._create_policy(inactive_date="2026-11-01")
        self.assertEqual(policy.unearned_commission, Decimal("0.00"))
        policy = self._create_policy(
            policy_number="POL-UNEARNED-LATE",
            inactive_date="2026-12-01",
        )
        self.assertEqual(policy.unearned_commission, Decimal("0.00"))

    def test_inactive_without_cancellation_date_has_zero_unearned(self):
        policy = self._create_policy(inactive_date=None)
        self.assertEqual(policy.unearned_commission, Decimal("0.00"))

    def test_calculate_unearned_commission_unit_cases(self):
        from datetime import date
        from core.insurance_commissions import calculate_unearned_commission

        commission = Decimal("100.00")
        start = date(2026, 5, 1)
        end = date(2026, 11, 1)

        self.assertEqual(
            calculate_unearned_commission(commission, start, end, date(2026, 5, 1)),
            Decimal("100.00"),
        )
        self.assertEqual(
            calculate_unearned_commission(commission, start, end, date(2026, 11, 1)),
            Decimal("0.00"),
        )
        self.assertEqual(
            calculate_unearned_commission(commission, start, end, None),
            Decimal("0.00"),
        )
        self.assertEqual(
            calculate_unearned_commission(Decimal("0"), start, end, date(2026, 6, 1)),
            Decimal("0.00"),
        )

        term_days = (end - start).days
        remaining_days = (end - date(2026, 6, 8)).days
        expected = (commission * Decimal(remaining_days) / Decimal(term_days)).quantize(
            Decimal("0.01")
        )
        self.assertEqual(
            calculate_unearned_commission(commission, start, end, date(2026, 6, 8)),
            expected,
        )


class TransactionDateMetricsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="metricsuser", password="password123")
        self.org = Organization.objects.create(name="Metrics Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=self.org,
            is_active=True,
            role="owner",
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            last_name="Doe",
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="VINMETRICS1234567",
            vehicle_number="VEH-M1",
        )

    def test_backdated_transaction_counts_on_transaction_date_not_today(self):
        today = date(2026, 6, 8)
        backdate = date(2026, 6, 4)
        month_start = today.replace(day=1)
        year_start = today.replace(month=1, day=1)

        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=backdate,
            processing_fee=Decimal("25.00"),
        )

        scope_qs = ServiceRecord.objects.filter(organization=self.org)
        cards = build_service_cards(scope_qs, [self.org], today, month_start, year_start)
        reg_card = next(c for c in cards if c["key"] == "vehicle_registration")

        self.assertEqual(reg_card["daily_count"], 0)
        self.assertEqual(reg_card["monthly_count"], 1)
        self.assertEqual(reg_card["yearly_count"], 1)
        self.assertEqual(reg_card["total_count"], 1)


class FinanceBiTransactionDateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="financeuser", password="password123")
        self.org = Organization.objects.create(name="Finance Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=self.org,
            is_active=True,
            role="owner",
            can_view_reports=True,
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Pat",
            last_name="Lee",
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="VINFINANCE1234567",
            vehicle_number="VEH-F1",
        )
        self.http = TestClient()
        self.http.login(username="financeuser", password="password123")

    def test_yearly_report_pdf_uses_transaction_date(self):
        today = date(2026, 6, 8)
        backdate = date(2026, 6, 4)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=backdate,
            service_fee=Decimal("100.00"),
            processing_fee=Decimal("25.00"),
        )

        with self.settings(CELERY_TASK_ALWAYS_EAGER=True):
            from unittest.mock import patch

            with patch("core.views.timezone.localdate", return_value=today):
                response = self.http.get(reverse("yearly-report-pdf"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_custom_range_report_pdf_uses_transaction_date(self):
        backdate = date(2026, 6, 4)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=backdate,
            service_fee=Decimal("80.00"),
            processing_fee=Decimal("20.00"),
        )

        response = self.http.get(
            reverse("custom-pdf"),
            {"from": "2026-06-04", "to": "2026-06-04"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_daily_payment_cards_bucket_cash_by_transaction_date(self):
        tx_date = date(2026, 6, 4)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=tx_date,
            payment_method="cash",
            paid_amount=Decimal("150.00"),
            service_fee=Decimal("150.00"),
        )
        scope = ServiceRecord.objects.filter(organization=self.org)
        cards, total = build_daily_payment_cards(scope, tx_date)
        cash_card = next(c for c in cards if c["key"] == "cash")
        self.assertEqual(cash_card["total"], Decimal("150.00"))
        self.assertEqual(total, Decimal("150.00"))

    def test_daily_payment_cards_ignore_insurance_daily_transactions(self):
        from core.finance_hub_metrics import build_insurance_daily_payment_cards
        from core.models import DailyPaymentTransaction

        tx_date = date(2026, 6, 4)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=tx_date,
            payment_method="cash",
            paid_amount=Decimal("100.00"),
            service_fee=Decimal("100.00"),
        )
        DailyPaymentTransaction.objects.create(
            organization=self.org,
            client=self.client_obj,
            transaction_date=tx_date,
            amount=Decimal("250.00"),
            payment_type="new_business",
            payment_method="cash",
            recorded_by=self.user,
        )
        scope = ServiceRecord.objects.filter(organization=self.org)
        dmv_cards, dmv_total = build_daily_payment_cards(scope, tx_date)
        self.assertEqual(dmv_total, Decimal("100.00"))

        ins_cards, ins_total = build_insurance_daily_payment_cards([self.org.id], tx_date)
        self.assertEqual(ins_total, Decimal("250.00"))
        cash_card = next(c for c in ins_cards if c["key"] == "cash")
        self.assertEqual(cash_card["total"], Decimal("250.00"))

    def test_finance_hub_page_loads_successfully(self):
        response = self.http.get(reverse("finance-hub"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Owner's Strategic Audit")

    def test_finance_hub_crm_tab_lists_transactions_with_pagination(self):
        for idx in range(16):
            ServiceRecord.objects.create(
                organization=self.org,
                handled_by=self.user,
                vehicle=self.vehicle,
                service_type="vehicle_registration",
                transaction_date=date(2026, 6, 1 + (idx % 5)),
                service_fee=Decimal("100.00") + idx,
                receipt_number=f"RCPT-CRM-{idx:04d}-{self.org.id}",
            )

        response = self.http.get(reverse("finance-hub"), {"tab": "crm"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Transaction CRM")
        self.assertContains(response, "Showing")
        self.assertContains(response, "16")

        page_two = self.http.get(reverse("finance-hub"), {"tab": "crm", "page": 2})
        self.assertEqual(page_two.status_code, 200)
        self.assertContains(page_two, "Previous")

    def test_finance_hub_crm_filters_by_transaction_date(self):
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=date(2026, 5, 10),
            service_fee=Decimal("50.00"),
            receipt_number=f"RCPT-MAY-{self.org.id}",
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="title_only",
            transaction_date=date(2026, 6, 10),
            service_fee=Decimal("75.00"),
            receipt_number=f"RCPT-JUN-{self.org.id}",
        )

        response = self.http.get(
            reverse("finance-hub"),
            {
                "tab": "crm",
                "date_from": "2026-06-01",
                "date_to": "2026-06-30",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Title Only")
        self.assertContains(response, "2026-06-10")
        self.assertNotContains(response, "RCPT-MAY")

    def test_finance_hub_crm_shows_excel_export_for_the_open_filters(self):
        response = self.http.get(reverse("finance-hub"), {"tab": "crm"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Export Excel")
        self.assertContains(response, 'name="export" value="xlsx"')
        self.assertContains(response, "data-rm-loader-skip")

    def test_finance_hub_crm_excel_export_keeps_applied_filters(self):
        from io import BytesIO

        from openpyxl import load_workbook

        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=date(2026, 5, 10),
            service_fee=Decimal("50.00"),
            dmv_fee=Decimal("10.00"),
            receipt_number=f"RCPT-MAY-{self.org.id}",
            client_name="May Client",
        )
        june = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="title_only",
            transaction_date=date(2026, 6, 10),
            dmv_fee=Decimal("20.00"),
            processing_fee=Decimal("5.00"),
            payment_method="zelle",
            receipt_number=f"RCPT-JUN-{self.org.id}",
            client_name="June Client",
        )
        other_org = Organization.objects.create(name="Other Finance Org", city="NYC")
        other_user = User.objects.create_user(username="otherfinance", password="password123")
        other_client = Client.objects.create(
            organization=other_org,
            first_name="Other",
            last_name="Client",
        )
        other_vehicle = Vehicle.objects.create(
            client=other_client,
            vin="VINOTHER123456789",
            vehicle_number="VEH-O1",
        )
        ServiceRecord.objects.create(
            organization=other_org,
            handled_by=other_user,
            vehicle=other_vehicle,
            service_type="title_only",
            transaction_date=date(2026, 6, 12),
            service_fee=Decimal("90.00"),
            receipt_number=f"RCPT-OTHER-{other_org.id}",
            client_name="Other Client",
        )

        response = self.http.get(
            reverse("finance-hub"),
            {
                "tab": "crm",
                "date_from": "2026-06-01",
                "date_to": "2026-06-30",
                "service_type": "title_only",
                "export": "xlsx",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        self.assertIn("finance-transactions.xlsx", response["Content-Disposition"])

        sheet = load_workbook(BytesIO(response.content)).active
        rows = list(sheet.iter_rows(values_only=True))
        self.assertEqual(rows[0][0], "Transaction Date")
        self.assertIn("Total", rows[0])
        receipts = [row[1] for row in rows[1:]]
        self.assertEqual(receipts, [june.receipt_number])
        total_idx = rows[0].index("Total")
        dmv_idx = rows[0].index("DMV Fee")
        self.assertEqual(rows[1][total_idx], 25)
        self.assertEqual(rows[1][dmv_idx], 20)
        self.assertEqual(rows[1][0], "2026-06-10")
        self.assertEqual(rows[1][rows[0].index("Payment Method")], "Zelle")

    def test_finance_hub_crm_excel_export_respects_search(self):
        from io import BytesIO

        from openpyxl import load_workbook

        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=date(2026, 6, 2),
            service_fee=Decimal("40.00"),
            receipt_number=f"RCPT-PAT-{self.org.id}",
            client_name="Pat Lee",
        )
        sam_client = Client.objects.create(
            organization=self.org,
            first_name="Sam",
            last_name="Jones",
        )
        sam_vehicle = Vehicle.objects.create(
            client=sam_client,
            vin="VINSAMJONES123456",
            vehicle_number="VEH-SAM",
        )
        sam = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=sam_vehicle,
            service_type="vehicle_registration",
            transaction_date=date(2026, 6, 3),
            service_fee=Decimal("80.00"),
            receipt_number=f"RCPT-SAM-{self.org.id}",
            client_name="Sam Jones",
        )
        response = self.http.get(
            reverse("finance-hub"),
            {"tab": "crm", "q": "Sam Jones", "export": "xlsx"},
        )
        sheet = load_workbook(BytesIO(response.content)).active
        receipts = [row[1] for row in sheet.iter_rows(min_row=2, values_only=True)]
        self.assertEqual(receipts, [sam.receipt_number])

    def test_finance_hub_crm_excel_export_requires_finance_access(self):
        agent = User.objects.create_user(username="nofinance", password="password123")
        OrganizationMembership.objects.create(
            user=agent,
            organization=self.org,
            is_active=True,
            role="agent",
            can_view_reports=False,
        )
        client = TestClient()
        client.login(username="nofinance", password="password123")
        response = client.get(reverse("finance-hub"), {"tab": "crm", "export": "xlsx"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("dashboard"), response["Location"])

    def test_finance_hub_daily_intake_not_cleared_by_unrelated_date_filters(self):
        tx_date = date(2026, 6, 8)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=tx_date,
            payment_method="cash",
            paid_amount=Decimal("200.00"),
            service_fee=Decimal("200.00"),
        )
        response = self.http.get(
            reverse("finance-hub"),
            {
                "date_from": "2026-01-01",
                "date_to": "2026-06-01",
                "daily_date": tx_date.strftime("%Y-%m-%d"),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "$200.00")

    def test_finance_hub_month_goal_uses_transaction_date_when_filters_applied(self):
        today = date(2026, 6, 8)
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_date=date(2026, 6, 4),
            processing_fee=Decimal("40.00"),
        )
        filtered = ServiceRecord.objects.filter(
            organization=self.org,
            transaction_date__lte=date(2026, 6, 1),
        )
        forecast = build_month_goal_forecast(filtered, today)
        self.assertEqual(forecast["mtd_revenue"], Decimal("0.00"))

        unfiltered = ServiceRecord.objects.filter(organization=self.org)
        forecast_all = build_month_goal_forecast(unfiltered, today)
        self.assertEqual(forecast_all["mtd_revenue"], Decimal("40.00"))


class ClientSearchAjaxTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="searchuser", password="password123")
        self.org = Organization.objects.create(name="Search Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user, organization=self.org, is_active=True, role="owner"
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="John",
            last_name="Smith",
            middle_name="Michael",
            driver_license="DL123456",
            source="walk-in",
        )
        self.http = TestClient()
        self.http.login(username="searchuser", password="password123")

    def test_dashboard_search_matches_full_name(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "John Smith"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)

    def test_dashboard_search_matches_last_first_format(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "Smith, John"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)

    def test_dashboard_search_matches_first_middle_last(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "John Michael Smith"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)

    def test_dashboard_search_matches_driver_license(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "DL123456"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)

    def test_dashboard_search_matches_first_name_only(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "John"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)

    def test_dashboard_search_matches_last_name_only(self):
        response = self.http.get(reverse("client-search-ajax"), {"q": "Smith"})
        self.assertEqual(response.status_code, 200)
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("John Michael Smith", names)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class ClientProfileReferralTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="profileuser", password="password123")
        self.org = Organization.objects.create(name="Profile Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user, organization=self.org, is_active=True, role="owner"
        )
        self.partner = Referral.objects.create(
            organization=self.org, name="Metro Dealer", category="dealer"
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Jane",
            middle_name="Ann",
            last_name="Doe",
            driver_license="DL999",
            source="dealer",
            referral=self.partner,
            gender="female",
            phone_number="5551234567",
        )
        self.http = TestClient()
        self.http.login(username="profileuser", password="password123")

    def test_client_profile_shows_full_name_and_clickable_referral(self):
        response = self.http.get(reverse("client-detail", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jane Ann Doe")
        self.assertContains(response, reverse("referral-profile", args=[self.partner.id]))
        self.assertContains(response, "Metro Dealer")

    def test_all_clients_search_by_driver_license(self):
        response = self.http.get(reverse("all-clients"), {"q": "DL999"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jane Ann Doe")

    def test_all_clients_search_by_partial_name(self):
        response = self.http.get(reverse("all-clients"), {"q": "Ann"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jane Ann Doe")

    def test_case_insensitive_duplicate_name_blocked(self):
        Client.objects.create(
            organization=self.org,
            first_name="bob",
            last_name="builder",
            gender="male",
            phone_number="5550000001",
        )
        form = ClientForm(
            {
                "organization": self.org.id,
                "source": "walk_in",
                "first_name": "Bob",
                "last_name": "Builder",
                "gender": "male",
                "phone_number": "5550000002",
                "state": "NY",
            },
            organizations=Organization.objects.filter(id=self.org.id),
        )
        self.assertFalse(form.is_valid())

    def test_case_insensitive_duplicate_referral_name_blocked(self):
        form = ClientForm(
            {
                "organization": self.org.id,
                "source": "dealer",
                "first_name": "New",
                "last_name": "Person",
                "gender": "male",
                "phone_number": "5550000003",
                "state": "NY",
                "referral_select": "new",
                "referral_name": "metro dealer",
                "referral_category": "dealer",
            },
            organizations=Organization.objects.filter(id=self.org.id),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("referral_name", form.errors)

    def test_edit_client_preserves_referral_when_source_unchanged(self):
        form = ClientForm(
            {
                "organization": self.org.id,
                "source": "walk_in",
                "first_name": "Jane",
                "middle_name": "Ann",
                "last_name": "Doe",
                "gender": "female",
                "phone_number": "5551234567",
                "state": "NY",
                "referral_select": "",
            },
            instance=self.client_obj,
            organizations=Organization.objects.filter(id=self.org.id),
        )
        self.assertTrue(form.is_valid())
        client = form.save(commit=False)
        apply_client_referral_from_form(client, form, is_edit=True)
        self.assertEqual(client.referral_id, self.partner.id)

    def test_edit_client_updates_referral_when_selected(self):
        other = Referral.objects.create(
            organization=self.org, name="Other Partner", category="broker"
        )
        form = ClientForm(
            {
                "organization": self.org.id,
                "source": "referral",
                "first_name": "Jane",
                "middle_name": "Ann",
                "last_name": "Doe",
                "gender": "female",
                "phone_number": "5551234567",
                "state": "NY",
                "referral_select": str(other.id),
            },
            instance=self.client_obj,
            organizations=Organization.objects.filter(id=self.org.id),
        )
        self.assertTrue(form.is_valid())
        client = form.save(commit=False)
        apply_client_referral_from_form(client, form, is_edit=True)
        self.assertEqual(client.referral_id, other.id)

    def test_full_display_name_property(self):
        self.assertEqual(self.client_obj.full_display_name, "Jane Ann Doe")

    def test_edit_client_page_shows_saved_referral(self):
        response = self.http.get(reverse("edit-client", args=[self.client_obj.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Metro Dealer")
        self.assertContains(response, 'data-has-referral="true"')
        self.assertContains(response, str(self.partner.id))


class ReferralFeeProfitTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Fee Org", city="NYC")
        self.owner = User.objects.create_user(username="feeowner", password="password123")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.owner, organization=self.org, is_active=True, role="owner"
        )
        self.partner = Referral.objects.create(
            organization=self.org,
            name="Fee Partner",
            category="dealer",
            referral_fee=Decimal("15.00"),
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Sam",
            last_name="Client",
            driver_license="DLFEE1",
            source="dealer",
            referral=self.partner,
            gender="male",
            phone_number="5550001111",
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="1HGBH41JXMN109186",
            vehicle_number="V001",
        )
        self.http = TestClient()
        self.http.login(username="feeowner", password="password123")

    def test_service_record_snapshots_referral_commission_on_save(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            processing_fee=Decimal("50.00"),
            status="completed",
        )
        self.assertEqual(record.referral_commission, Decimal("15.00"))
        self.assertEqual(record.net_profit, Decimal("35.00"))

    def test_commission_capped_at_processing_fee(self):
        self.partner.referral_fee = Decimal("100.00")
        self.partner.save()
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            processing_fee=Decimal("40.00"),
            status="completed",
        )
        self.assertEqual(record.referral_commission, Decimal("40.00"))
        self.assertEqual(record.net_profit, Decimal("0.00"))

    def test_update_referral_fee_recomputes_linked_records(self):
        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            processing_fee=Decimal("60.00"),
            status="completed",
        )
        self.assertEqual(record.referral_commission, Decimal("15.00"))

        response = self.http.post(
            reverse("referral-profile", args=[self.partner.id]),
            {"update_referral_fee": "1", "referral_fee": "20.00"},
        )
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.referral_fee, Decimal("20.00"))
        self.assertEqual(record.referral_commission, Decimal("20.00"))

    def test_referral_profile_shows_profit_metrics(self):
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            processing_fee=Decimal("60.00"),
            dmv_fee=Decimal("10.00"),
            status="completed",
        )
        response = self.http.get(reverse("referral-profile", args=[self.partner.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["gross_processing"], Decimal("60.00"))
        self.assertEqual(response.context["referral_earnings"], Decimal("15.00"))
        self.assertEqual(response.context["net_psb_profit"], Decimal("45.00"))
        self.assertContains(response, "Referral Earnings")
        self.assertContains(response, "Net PSB Profit")

    def test_agent_with_referral_access_cannot_update_referral_fee(self):
        agent = User.objects.create_user(username="feeagent", password="password123")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=agent,
            organization=self.org,
            is_active=True,
            role="agent",
            can_manage_referrals=True,
        )
        agent_client = TestClient()
        agent_client.login(username="feeagent", password="password123")

        response = agent_client.get(reverse("referral-profile", args=[self.partner.id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="update_referral_fee"')
        self.assertContains(response, "Only PSB owners and managers can edit referral fees.")

        response = agent_client.post(
            reverse("referral-profile", args=[self.partner.id]),
            {"update_referral_fee": "1", "referral_fee": "25.00"},
        )
        self.assertEqual(response.status_code, 302)
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.referral_fee, Decimal("15.00"))


class ClientSearchQueryTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Query Org", city="NYC")
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Alpha",
            last_name="Beta",
            middle_name="Gamma",
            driver_license="XYZ789",
        )

    def test_build_full_client_search_q_matches_dl(self):
        qs = Client.objects.filter(build_full_client_search_q("XYZ789"))
        self.assertEqual(qs.count(), 1)

    def test_build_client_name_search_q_matches_single_token(self):
        qs = Client.objects.filter(build_client_name_search_q("Gamma"))
        self.assertEqual(qs.count(), 1)

    def test_build_client_name_search_q_matches_full_name_any_case(self):
        qs = Client.objects.filter(build_client_name_search_q("alpha beta"))
        self.assertEqual(qs.count(), 1)
        qs = Client.objects.filter(build_client_name_search_q("ALPHA BETA"))
        self.assertEqual(qs.count(), 1)


class ServiceReceiptPaymentHistoryTests(TestCase):
    def setUp(self):
        from io import BytesIO
        from pypdf import PdfReader

        self.PdfReader = PdfReader
        self.BytesIO = BytesIO
        self.user = User.objects.create_user(username="payuser", password="password123")
        self.org = Organization.objects.create(name="Pay Org", city="NYC")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user, organization=self.org, is_active=True, role="owner"
        )
        self.client_obj = Client.objects.create(
            organization=self.org,
            first_name="Pay",
            last_name="Client",
            gender="male",
            phone_number="5551112222",
        )
        self.vehicle = Vehicle.objects.create(
            client=self.client_obj,
            vin="1HGBH41JXMN109186",
            vehicle_number="VEH-PAY-001",
        )
        self.http = TestClient()
        self.http.login(username="payuser", password="password123")

    def _pdf_text(self, record):
        response = self.http.get(reverse("service-receipt-pdf", args=[record.id]))
        self.assertEqual(response.status_code, 200)
        return "".join(
            page.extract_text() or ""
            for page in self.PdfReader(self.BytesIO(response.content)).pages
        )

    def test_receipt_shows_table_before_hub_payment_without_ledger_rows(self):
        from core.service_payments import log_balance_payment

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("40.00"),
            payment_method="cash",
        )
        pdf_text = self._pdf_text(record)
        self.assertIn("PAYMENT HISTORY", pdf_text)
        self.assertIn("Total Paid", pdf_text)
        self.assertIn("Outstanding Balance", pdf_text)
        self.assertIn("Cash", pdf_text)
        self.assertIn("Initial payment", pdf_text)

        log_balance_payment(
            record,
            Decimal("10.00"),
            "cash",
            payment_date="2026-06-15",
            recorded_by=self.user,
            notes="Payment via Outstanding Balances",
        )
        record.paid_amount = Decimal("50.00")
        record.save()
        pdf_text = self._pdf_text(record)
        self.assertIn("PAYMENT HISTORY", pdf_text)
        self.assertIn("Initial payment", pdf_text)
        self.assertIn("Cash", pdf_text)

    def test_partial_payment_adds_row_to_receipt(self):
        from core.models import ServiceRecordPayment
        from core.service_payments import log_balance_payment

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("25.00"),
            payment_method="cash",
            transaction_date=date(2026, 6, 2),
        )
        log_balance_payment(
            record,
            Decimal("50.00"),
            "zelle",
            payment_date="2026-06-15",
            recorded_by=self.user,
            notes="Payment via Outstanding Balances",
        )
        record.paid_amount = Decimal("75.00")
        record.save()
        self.assertEqual(ServiceRecordPayment.objects.filter(service_record=record).count(), 2)
        pdf_text = self._pdf_text(record)
        self.assertIn("Jun 02, 2026", pdf_text)
        self.assertIn("Jun 15, 2026", pdf_text)
        self.assertIn("Initial payment", pdf_text)
        self.assertIn("Cash", pdf_text)
        self.assertIn("Zelle", pdf_text)
        self.assertIn("Total Paid", pdf_text)

    def test_mark_balance_paid_creates_payment_entry(self):
        from core.models import ServiceRecordPayment

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("80.00"),
            paid_amount=Decimal("0.00"),
        )
        response = self.http.post(
            reverse("mark-balance-paid", args=[record.id]),
            {
                "payment_amount": "30.00",
                "payment_method": "checks",
                "payment_date": "2026-06-20",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        record.refresh_from_db()
        self.assertEqual(record.paid_amount, Decimal("30.00"))
        entry = ServiceRecordPayment.objects.filter(
            service_record=record,
            entry_type=ServiceRecordPayment.ENTRY_PAYMENT,
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.payment_method, "checks")
        self.assertEqual(entry.amount, Decimal("30.00"))
        self.assertEqual(str(entry.payment_date), "2026-06-20")

    def test_total_paid_not_double_counted_with_opening_and_duplicate_payment(self):
        from core.models import ServiceRecordPayment
        from core.service_payments import (
            compute_ledger_rows,
            log_balance_payment,
            total_paid_for_receipt,
        )

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("430.75"),
            paid_amount=Decimal("200.00"),
            payment_method="cash",
        )
        ServiceRecordPayment.objects.create(
            service_record=record,
            entry_type=ServiceRecordPayment.ENTRY_PAYMENT,
            amount=Decimal("200.00"),
            payment_date=record.transaction_date,
            notes="Initial payment",
        )
        log_balance_payment(
            record,
            Decimal("230.75"),
            "cash",
            recorded_by=self.user,
            notes="Payment via Outstanding Balances",
        )
        record.paid_amount = Decimal("430.75")
        record.save()
        ServiceRecordPayment.objects.create(
            service_record=record,
            entry_type=ServiceRecordPayment.ENTRY_PAYMENT,
            amount=Decimal("200.00"),
            payment_date=record.transaction_date,
            notes="Initial payment",
        )
        self.assertEqual(total_paid_for_receipt(record), Decimal("430.75"))
        rows = compute_ledger_rows(record)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].description, "Cash — Initial payment")
        self.assertEqual(rows[0].line_total, Decimal("430.75"))
        self.assertEqual(rows[0].line_paid, Decimal("200.00"))
        self.assertEqual(rows[0].balance_after, Decimal("230.75"))
        self.assertEqual(rows[1].line_paid, Decimal("230.75"))
        self.assertEqual(rows[1].balance_after, Decimal("0.00"))

    def test_running_outstanding_decreases_with_each_payment(self):
        from core.service_payments import compute_ledger_rows, log_balance_payment

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("25.00"),
            transaction_date=date(2026, 6, 2),
        )
        log_balance_payment(
            record,
            Decimal("50.00"),
            "zelle",
            payment_date="2026-06-15",
            recorded_by=self.user,
            notes="Payment via Outstanding Balances",
        )
        record.paid_amount = Decimal("75.00")
        record.save()
        rows = compute_ledger_rows(record)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].balance_after, Decimal("75.00"))
        self.assertEqual(rows[1].balance_after, Decimal("25.00"))

    def test_edit_clears_ledger_without_hub_payments(self):
        from core.service_payments import record_opening_ledger_entry, reset_ledger_after_edit

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("25.00"),
        )
        record_opening_ledger_entry(record, recorded_by=self.user)
        self.assertEqual(record.payment_entries.count(), 1)
        reset_ledger_after_edit(record)
        self.assertEqual(record.payment_entries.count(), 0)

    def test_edit_preserves_ledger_after_hub_payment(self):
        from core.service_payments import log_balance_payment, reset_ledger_after_edit

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("25.00"),
        )
        log_balance_payment(
            record,
            Decimal("10.00"),
            "cash",
            notes="Payment via Outstanding Balances",
            recorded_by=self.user,
        )
        record.paid_amount = Decimal("35.00")
        record.save()
        count_before = record.payment_entries.count()
        reset_ledger_after_edit(record)
        self.assertEqual(record.payment_entries.count(), count_before)

    def test_legacy_initial_payment_row_becomes_opening_with_outstanding(self):
        """Legacy Initial payment rows are converted when the first hub payment is logged."""
        from core.models import ServiceRecordPayment
        from core.service_payments import compute_ledger_rows, log_balance_payment

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("861.50"),
            paid_amount=Decimal("420.50"),
            payment_method="cash",
            transaction_date=date(2026, 6, 2),
        )
        ServiceRecordPayment.objects.create(
            service_record=record,
            entry_type=ServiceRecordPayment.ENTRY_PAYMENT,
            amount=Decimal("420.50"),
            payment_method="cash",
            payment_date=date(2026, 6, 2),
            notes="Initial payment",
        )
        log_balance_payment(
            record,
            Decimal("50.00"),
            "cash",
            payment_date="2026-06-15",
            recorded_by=self.user,
            notes="Payment via Outstanding Balances",
        )
        record.paid_amount = Decimal("470.50")
        record.save()
        rows = compute_ledger_rows(record)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].description, "Cash — Initial payment")
        self.assertEqual(rows[0].line_total, Decimal("861.50"))
        self.assertEqual(rows[0].line_paid, Decimal("420.50"))
        self.assertEqual(rows[0].balance_after, Decimal("441.00"))
        self.assertFalse(
            record.payment_entries.filter(
                entry_type=ServiceRecordPayment.ENTRY_PAYMENT,
                notes="Initial payment",
            ).exists()
        )

    def test_split_payment_breaks_opening_into_method_rows(self):
        from core.service_payments import compute_ledger_rows

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="walk_in",
            processing_fee=Decimal("100.00"),
            service_fee=Decimal("100.00"),
            paid_amount=Decimal("100.00"),
            payment_method="cash",
            payment_method_2="zelle",
            paid_amount_2=Decimal("40.00"),
        )
        rows = compute_ledger_rows(record)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].description, "Cash — Initial payment")
        self.assertEqual(rows[0].line_total, Decimal("100.00"))
        self.assertEqual(rows[0].line_paid, Decimal("60.00"))
        self.assertEqual(rows[0].balance_after, Decimal("40.00"))
        self.assertEqual(rows[1].description, "Zelle — Initial payment")
        self.assertIsNone(rows[1].line_total)
        self.assertEqual(rows[1].line_paid, Decimal("40.00"))
        self.assertEqual(rows[1].balance_after, Decimal("0.00"))

    def test_overpayment_shows_negative_outstanding_on_receipt(self):
        from core.service_payments import receipt_outstanding_balance

        record = ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.user,
            vehicle=self.vehicle,
            service_type="vehicle_registration",
            transaction_type="transmittal",
            processing_fee=Decimal("100.00"),
            paid_amount=Decimal("120.00"),
            payment_method="cash",
        )
        record.refresh_from_db()
        self.assertEqual(record.referral_balance, Decimal("-20.00"))
        self.assertEqual(receipt_outstanding_balance(record), Decimal("-20.00"))

        pdf_text = self._pdf_text(record)
        self.assertIn("PAYMENT HISTORY", pdf_text)
        self.assertIn("$-20.00", pdf_text.replace(" ", ""))


class DmvDocumentsStateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="dmvstateuser", password="password123")
        self.http_client = TestClient()
        self.http_client.login(username="dmvstateuser", password="password123")

    def test_normalize_state_code(self):
        from core.us_states import normalize_state_code

        self.assertEqual(normalize_state_code("NY"), "NY")
        self.assertEqual(normalize_state_code("new york"), "NY")
        self.assertEqual(normalize_state_code("CT"), "CT")
        self.assertEqual(normalize_state_code("Connecticut"), "CT")
        self.assertEqual(normalize_state_code("Penn"), "PA")
        self.assertEqual(normalize_state_code(""), "NY")
        self.assertEqual(normalize_state_code("invalid"), "NY")

    def test_organization_save_normalizes_state(self):
        from core.us_states import normalize_state_code

        org = Organization.objects.create(name="State Test PSB", city="Hartford", state="Connecticut")
        org.refresh_from_db()
        self.assertEqual(org.state, "CT")
        self.assertEqual(normalize_state_code(org.state), "CT")

    def test_state_catalog_sizes(self):
        from core.dmv_documents import get_dmv_documents_for_state

        self.assertGreater(len(get_dmv_documents_for_state("NY")), 20)
        self.assertGreater(len(get_dmv_documents_for_state("CT")), 8)
        self.assertGreater(len(get_dmv_documents_for_state("PA")), 8)
        self.assertGreater(len(get_dmv_documents_for_state("NJ")), 8)
        self.assertGreater(len(get_dmv_documents_for_state("TX")), 5)

    def test_ct_catalog_includes_h13b(self):
        from core.dmv_documents import get_dmv_documents_for_state

        codes = {doc.code for doc in get_dmv_documents_for_state("CT")}
        self.assertIn("H-13B", codes)

    def test_prefill_only_for_ny(self):
        from core.dmv_documents import get_prefill_slugs_for_state

        self.assertIn("mv82", get_prefill_slugs_for_state("NY"))
        self.assertEqual(get_prefill_slugs_for_state("CT"), frozenset())

    def test_build_hub_uses_state_catalog(self):
        from core.dmv_documents import build_vehicle_document_hub

        ny_hub = build_vehicle_document_hub(documents=[], state_code="NY")
        ct_hub = build_vehicle_document_hub(documents=[], state_code="CT")
        ny_codes = {item["code"] for cat in ny_hub for item in cat["items"]}
        ct_codes = {item["code"] for cat in ct_hub for item in cat["items"]}
        self.assertIn("MV-82", ny_codes)
        self.assertIn("H-13B", ct_codes)
        self.assertNotIn("MV-82", ct_codes)

    def test_get_state_label(self):
        from core.us_states import get_state_label

        self.assertEqual(get_state_label("NJ"), "New Jersey")

    def test_vehicle_detail_uses_psb_state_for_dmv_hub(self):
        org = Organization.objects.create(name="CT Motor PSB", city="Hartford", state="CT")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=org,
            is_active=True,
            role=OrganizationMembership.Role.OWNER,
        )
        client = Client.objects.create(organization=org, first_name="Jane", last_name="Doe")
        vehicle = Vehicle.objects.create(client=client, vin="1HGBH41JXMN109186", year=2020, make="Honda", model="Civic")

        response = self.http_client.get(reverse("vehicle-detail", args=[vehicle.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Connecticut DMV Documents")
        self.assertContains(response, "H-13B")
        self.assertNotContains(response, "MV-82")

    def test_ny_dtf_blank_urls_use_tax_department_path(self):
        from core.dmv_documents import get_dmv_documents_for_state

        dtf_docs = {
            doc.code: doc.dmv_url
            for doc in get_dmv_documents_for_state("NY")
            if doc.code.startswith("DTF-")
        }
        self.assertIn("DTF-802", dtf_docs)
        self.assertIn("/pdf/current_forms/st/dtf802.pdf", dtf_docs["DTF-802"])
        self.assertIn("/pdf/current_forms/st/dtf803.pdf", dtf_docs["DTF-803"])

    def test_prefill_template_paths_resolve_for_ny_forms(self):
        from core.dmv_documents import get_prefill_slugs_for_state, slug_has_prefill_template

        for slug in get_prefill_slugs_for_state("NY"):
            self.assertTrue(slug_has_prefill_template(slug, "NY"), slug)

    def test_ny_prefill_templates_use_current_official_revisions(self):
        from pathlib import Path
        from pypdf import PdfReader

        from core.dmv_documents import get_document_by_slug, get_prefill_template_path

        expected_revisions = {
            "mv82": "2/26",
            "mv82b": "8/24",
            "dtf802": "5/15",
            "dtf803": "4/14",
        }
        for slug, revision in expected_revisions.items():
            document = get_document_by_slug("NY", slug)
            self.assertEqual(document.revision, revision, slug)
            template_path = Path(get_prefill_template_path(slug, "NY"))
            text = "\n".join(page.extract_text() or "" for page in PdfReader(str(template_path)).pages)
            self.assertIn(revision, text, slug)

    def test_mv82_prefill_leaves_section_three_empty(self):
        from core.views import _build_acroform_prefill_fields

        fields = _build_acroform_prefill_fields(
            "mv82",
            {
                "driver_license": "A123",
                "dob_m": "01",
                "dob_d": "02",
                "dob_y": "1980",
                "street_address": "1 MAIN ST",
                "city": "ALBANY",
                "state": "NY",
                "zip_code": "12207",
                "name_full": "DOE, JANE",
                "year": "2020",
                "make": "HONDA",
                "vin": "1HGBH41JXMN109186",
                "plate_number": "ABC1234",
                "axles": "2",
                "odometer": "100",
                "mgw": "3500",
                "co_registrant_name": "",
                "co_registrant_nys_id": "",
            },
        )

        self.assertIn("NAME OF PRIMARY REGISTRANT Last First Middle or Business Name", fields)
        self.assertNotIn("NAME OF PRIMARY OWNER Last First Middle or Business Name", fields)
        self.assertNotIn("PRIMARY OWNER NYS License Number", fields)
        self.assertNotIn("THE ADDRESS WHERE PRIMARY OWNER GETS MAIL", fields)

    def test_hub_prefill_flag_requires_local_template(self):
        from core.dmv_documents import build_vehicle_document_hub

        hub = build_vehicle_document_hub(documents=[], state_code="NY")
        mv82 = next(
            item for cat in hub for item in cat["items"] if item["code"] == "MV-82"
        )
        self.assertTrue(mv82["prefill"])

    def test_generate_dmv_form_vehicle_returns_matching_form_filename(self):
        org = Organization.objects.create(name="NY DMV PSB", city="Albany", state="NY")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=org,
            is_active=True,
            role=OrganizationMembership.Role.OWNER,
        )
        client = Client.objects.create(
            organization=org,
            first_name="John",
            last_name="Smith",
            driver_license="123456789",
        )
        vehicle = Vehicle.objects.create(
            client=client,
            vin="1HGBH41JXMN109186",
            year=2020,
            make="Honda",
            model="Civic",
        )

        for slug, label in (("dtf802", "DTF-802"), ("mv82", "MV-82")):
            response = self.http_client.get(
                reverse("generate-dmv-form-vehicle", args=[slug, vehicle.id])
            )
            self.assertEqual(response.status_code, 200, slug)
            self.assertEqual(response["Content-Type"], "application/pdf")
            disposition = response["Content-Disposition"]
            self.assertIn(label, disposition, slug)
            if slug == "dtf802":
                self.assertNotIn("MV-82", disposition)

    def test_generate_mv82_populates_name_year_and_phone_area_code_once(self):
        import io

        from pypdf import PdfReader

        org = Organization.objects.create(name="MV82 Field PSB", city="Albany", state="NY")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=org,
            is_active=True,
            role=OrganizationMembership.Role.OWNER,
        )
        client = Client.objects.create(
            organization=org,
            first_name="John",
            last_name="Smith",
            driver_license="123456789",
            phone_number="5185550100",
        )
        vehicle = Vehicle.objects.create(
            client=client,
            vin="1HGBH41JXMN109186",
            year=2020,
            make="Honda",
            model="Civic",
        )

        response = self.http_client.get(
            reverse("generate-dmv-form-vehicle", args=["mv82", vehicle.id])
        )
        self.assertEqual(response.status_code, 200)

        reader = PdfReader(io.BytesIO(response.content))
        values = {}
        for page in reader.pages:
            for annotation in page.get("/Annots", []):
                widget = annotation.get_object()
                parent = widget.get("/Parent")
                field = parent.get_object() if parent else widget
                field_name = field.get("/T") or widget.get("/T")
                if field_name:
                    values[field_name] = field.get("/V") or widget.get("/V")

        self.assertEqual(
            values["NAME OF PRIMARY REGISTRANT Last First Middle or Business Name"].strip(),
            "SMITH, JOHN",
        )
        self.assertEqual(values["VEHICLE DESCRIPTION Year"], "2020")
        self.assertEqual(values["PRIMARY REGISTRANT Area Code"], "518")
        self.assertEqual(
            values["PRIMARY REGISTRANT TELEPHONE or MOBILE PHONE NUMBER"],
            "5550100",
        )
        self.assertIn("NAME OF PRIMARY OWNER Last First Middle or Business Name", values)
        self.assertIn(
            values["NAME OF PRIMARY OWNER Last First Middle or Business Name"],
            (None, ""),
        )

    def test_missing_prefill_template_redirects_to_official_blank(self):
        from unittest.mock import patch

        from core.dmv_documents import get_document_by_slug

        org = Organization.objects.create(name="NY Redirect PSB", city="Albany", state="NY")
        OrganizationMembership.objects.create(
            can_use_insurance=True,
            user=self.user,
            organization=org,
            is_active=True,
            role=OrganizationMembership.Role.OWNER,
        )
        client = Client.objects.create(organization=org, first_name="A", last_name="B")
        vehicle = Vehicle.objects.create(client=client, vin="2HGFG12877H541002", year=2019, make="Acura", model="TL")

        doc = get_document_by_slug("NY", "dtf802")
        with patch("core.views.get_prefill_template_path", return_value=None):
            response = self.http_client.get(
                reverse("generate-dmv-form-vehicle", args=["dtf802", vehicle.id])
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, doc.dmv_url)

