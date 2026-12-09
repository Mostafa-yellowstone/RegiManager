"""HQ organization foundation: fifteen divisions, human placements, inactive roles."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from core.hq_catalog import DEPARTMENTS, ROLES
from core.hq_models import (
    HqAgentTurn,
    HqDepartment,
    HqDepartmentMembership,
    HqFoundationEvent,
    HqWorkforceMember,
    HqWorkforceRole,
)
from core.hq_services import add_department_member, assign_department_manager, initialize_hq, seat_division_agents
from core.models import AgentTask, Organization, OrganizationMembership, StaffEmployee

User = get_user_model()


class HqFoundationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="HQ Org", city="Brooklyn", state="NY")
        self.other = Organization.objects.create(name="Other Org", city="Queens", state="NY")
        self.owner = User.objects.create_user(username="hq_owner", password="pass", first_name="Amina", last_name="Owner")
        self.agent = User.objects.create_user(username="hq_agent", password="pass", first_name="Sam", last_name="Agent")
        self.outsider = User.objects.create_user(username="hq_out", password="pass")
        self.owner_membership = OrganizationMembership.objects.create(
            user=self.owner,
            organization=self.org,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )
        self.agent_membership = OrganizationMembership.objects.create(
            user=self.agent,
            organization=self.org,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
        )
        self.outsider_membership = OrganizationMembership.objects.create(
            user=self.outsider,
            organization=self.other,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )

    def test_catalog_has_fifteen_divisions_and_seventy_two_roles(self):
        self.assertEqual(len(DEPARTMENTS), 15)
        self.assertEqual(len(ROLES), 72)
        self.assertEqual([row[0] for row in DEPARTMENTS], list("ABCDEFGHIJKLMNO"))
        self.assertEqual(len({row[1] for row in ROLES}), 72)

    def test_initialize_is_idempotent_and_leaves_roles_inactive(self):
        first = initialize_hq(self.org, self.owner)
        second = initialize_hq(self.org, self.owner)
        self.assertEqual(first["departments_created"], 15)
        self.assertEqual(first["roles_created"], 72)
        self.assertEqual(second["departments_created"], 0)
        self.assertEqual(second["roles_created"], 0)
        self.assertEqual(HqDepartment.objects.filter(organization=self.org).count(), 15)
        self.assertEqual(HqWorkforceRole.objects.filter(organization=self.org, is_active=True).count(), 0)
        self.assertEqual(HqWorkforceMember.objects.filter(organization=self.org, kind=HqWorkforceMember.Kind.AI).count(), 72)
        self.assertEqual(second["agents_created"], 0)
        again = seat_division_agents(self.org, self.owner)
        self.assertEqual(again, 0)
        personal = HqDepartment.objects.get(organization=self.org, code="E")
        self.assertEqual(personal.name, "Personal Lines")
        self.assertFalse(HqDepartment.objects.filter(organization=self.other).exists())

    def test_manager_must_share_the_organization(self):
        initialize_hq(self.org, self.owner)
        department = HqDepartment.objects.get(organization=self.org, code="A")
        with self.assertRaises(ValidationError):
            assign_department_manager(department, self.outsider_membership, self.owner)
        department.refresh_from_db()
        self.assertIsNone(department.manager_membership_id)
        assign_department_manager(department, self.agent_membership, self.owner)
        department.refresh_from_db()
        self.assertEqual(department.manager_membership_id, self.agent_membership.id)

    def test_one_person_can_sit_in_two_divisions(self):
        initialize_hq(self.org, self.owner)
        sales = HqDepartment.objects.get(organization=self.org, code="B")
        personal = HqDepartment.objects.get(organization=self.org, code="E")
        add_department_member(sales, self.agent_membership, "Producer desk", self.owner)
        add_department_member(personal, self.agent_membership, "Auto clerk", self.owner)
        self.assertEqual(
            HqDepartmentMembership.objects.filter(organization_membership=self.agent_membership).count(),
            2,
        )
        self.assertEqual(HqWorkforceMember.objects.filter(kind=HqWorkforceMember.Kind.HUMAN).count(), 2)

    def test_inactive_department_rejects_a_new_person(self):
        initialize_hq(self.org, self.owner)
        marketing = HqDepartment.objects.get(organization=self.org, code="C")
        marketing.is_active = False
        marketing.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            add_department_member(marketing, self.agent_membership, "Writer", self.owner)
        self.assertFalse(HqDepartmentMembership.objects.filter(department=marketing).exists())

    def test_cross_organization_person_is_rejected(self):
        initialize_hq(self.org, self.owner)
        finance = HqDepartment.objects.get(organization=self.org, code="K")
        with self.assertRaises(ValidationError):
            add_department_member(finance, self.outsider_membership, "Bookkeeper", self.owner)

    def test_events_are_appended(self):
        initialize_hq(self.org, self.owner)
        created = HqFoundationEvent.objects.filter(organization=self.org, event_type="department_created").count()
        self.assertEqual(created, 15)
        self.assertTrue(
            HqFoundationEvent.objects.filter(organization=self.org, event_type="foundation_initialized").exists()
        )

    def test_existing_staff_records_are_untouched(self):
        initialize_hq(self.org, self.owner)
        self.assertEqual(AgentTask.objects.count(), 0)
        self.assertEqual(StaffEmployee.objects.count(), 0)

    def test_owner_page_creates_the_structure_and_hides_it_from_agents(self):
        owner_client = Client()
        owner_client.login(username="hq_owner", password="pass")
        session = owner_client.session
        session["active_org_id"] = self.org.id
        session.save()
        home = owner_client.get(reverse("hq-home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Create the fifteen divisions")
        self.assertContains(home, ">HQ<")
        posted = owner_client.post(reverse("hq-initialize"))
        self.assertRedirects(posted, reverse("hq-home"))
        self.assertEqual(HqDepartment.objects.filter(organization=self.org).count(), 15)
        again = owner_client.get(reverse("hq-home"))
        self.assertContains(again, "Executive Management")
        self.assertContains(again, "Technology &amp; Data")

        agent_client = Client()
        agent_client.login(username="hq_agent", password="pass")
        agent_session = agent_client.session
        agent_session["active_org_id"] = self.org.id
        agent_session.save()
        denied = agent_client.get(reverse("hq-home"))
        self.assertEqual(denied.status_code, 403)
        denied_post = agent_client.post(reverse("hq-initialize"))
        self.assertEqual(denied_post.status_code, 403)

    def test_owner_can_assign_a_manager_from_the_page(self):
        initialize_hq(self.org, self.owner)
        department = HqDepartment.objects.get(organization=self.org, code="G")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        response = client.post(
            reverse("hq-assign-manager", args=[department.id]),
            {"membership_id": self.agent_membership.id},
        )
        self.assertRedirects(response, reverse("hq-home"))
        department.refresh_from_db()
        self.assertEqual(department.manager_membership_id, self.agent_membership.id)
        missing = client.post(
            reverse("hq-assign-manager", args=[department.id]),
            {"membership_id": self.outsider_membership.id},
        )
        self.assertEqual(missing.status_code, 404)
        department.refresh_from_db()
        self.assertEqual(department.manager_membership_id, self.agent_membership.id)

    def test_setup_post_without_csrf_is_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        response = client.post(reverse("hq-initialize"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(HqDepartment.objects.count(), 0)

    def test_office_seats_every_role_in_its_division(self):
        owner_client = Client()
        owner_client.login(username="hq_owner", password="pass")
        session = owner_client.session
        session["active_org_id"] = self.org.id
        session.save()
        page = owner_client.get(reverse("hq-office"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            HqWorkforceMember.objects.filter(organization=self.org, kind=HqWorkforceMember.Kind.AI).count(),
            72,
        )
        quote_role = HqWorkforceRole.objects.get(organization=self.org, code="personal_auto_quote_preparation_agent")
        self.assertEqual(quote_role.department.code, "E")
        self.assertContains(page, "Personal Auto Quote Preparation Agent")
        self.assertContains(page, "E. Personal Lines")

    def test_office_lists_database_agents_and_hides_them_from_agents(self):
        initialize_hq(self.org, self.owner)
        owner_client = Client()
        owner_client.login(username="hq_owner", password="pass")
        session = owner_client.session
        session["active_org_id"] = self.org.id
        session.save()
        page = owner_client.get(reverse("hq-office"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "COO Agent")
        self.assertContains(page, "TLC Intake Clerk")
        self.assertContains(page, "CEO")
        self.assertContains(page, "Voice channel")
        self.assertContains(page, "Everyone seated")
        member = HqWorkforceMember.objects.get(organization=self.org, display_name="COO Agent")
        self.assertContains(page, f'data-agent-id="{member.id}"')
        self.assertContains(page, "Office")

        agent_client = Client()
        agent_client.login(username="hq_agent", password="pass")
        agent_session = agent_client.session
        agent_session["active_org_id"] = self.org.id
        agent_session.save()
        denied = agent_client.get(reverse("hq-office"))
        self.assertEqual(denied.status_code, 403)
        self.assertContains(page, "office-canvas")
        self.assertContains(page, "three.min.js")
        self.assertContains(page, "Full screen")
        self.assertContains(page, "Voice channel")

    def test_owner_can_ask_an_agent_for_role_work(self):
        initialize_hq(self.org, self.owner)
        from core.models import InsuranceQuoteLead

        InsuranceQuoteLead.objects.create(
            organization=self.org,
            client_name="Nour Ali",
            phone="5551112222",
            stage="new",
        )
        sales = HqWorkforceMember.objects.get(organization=self.org, display_name="Lead Qualification Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        answer = client.post(reverse("hq-ask-agent", args=[sales.id]), {"message": "How does the quote pipeline look?"})
        self.assertEqual(answer.status_code, 200)
        body = answer.json()
        self.assertEqual(body["status"], "completed")
        self.assertIn("new 1", body["response"])
        self.assertIn("Nour Ali", body["response"])
        self.assertIn("did not email", body["response"])
        self.assertEqual(HqAgentTurn.objects.filter(member=sales).count(), 1)

        blocked = client.post(
            reverse("hq-ask-agent", args=[sales.id]),
            {"message": "Please bind the policy now."},
        )
        self.assertEqual(blocked.json()["status"], "refused")
        self.assertIn("can't bind", blocked.json()["response"])

    def test_agent_files_an_office_task_from_its_engine(self):
        from unittest.mock import patch

        from core.agent_portal_models import AgentTask

        initialize_hq(self.org, self.owner)
        sales = HqWorkforceMember.objects.get(organization=self.org, display_name="Lead Qualification Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        advice = "The lead still needs a driver.\nACTION: task | Confirm the driver | Ask for the missing driver before the quote."
        with patch("core.hq_runtime.advise", return_value=advice):
            answer = client.post(reverse("hq-ask-agent", args=[sales.id]), {"message": "What should I do next?"})
        self.assertEqual(answer.status_code, 200)
        body = answer.json()["response"]
        self.assertIn("office task", body)
        self.assertNotIn("ACTION:", body)
        self.assertIn("did not email", body)
        task = AgentTask.objects.get(organization=self.org, title="Confirm the driver")
        self.assertEqual(task.assigned_to_id, self.owner_membership.id)

        outsider = HqWorkforceMember.objects.get(organization=self.org, display_name="COO Agent")
        other_client = Client()
        other_client.login(username="hq_out", password="pass")
        other_session = other_client.session
        other_session["active_org_id"] = self.other.id
        other_session.save()
        hidden = other_client.post(reverse("hq-ask-agent", args=[outsider.id]), {"message": "Report."})
        self.assertEqual(hidden.status_code, 404)

    def test_company_agent_reads_rate_from_the_newest_quote(self):
        from decimal import Decimal

        from core.hq_services import seat_company_rate_agents
        from core.insurance_desk_models import InsuranceQuoteOption
        from core.models import InsuranceCompany, InsuranceQuoteLead

        initialize_hq(self.org, self.owner)
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        lead = InsuranceQuoteLead.objects.create(
            organization=self.org,
            client_name="Nour Ali",
            phone="5551112222",
            stage="quoted",
        )
        InsuranceQuoteOption.objects.create(
            lead=lead,
            company=company,
            carrier_name="Progressive",
            term_premium=Decimal("1500.00"),
            term_months=6,
        )
        created = seat_company_rate_agents(self.org, self.owner)
        self.assertEqual(created, 1)
        agent = HqWorkforceMember.objects.get(organization=self.org, display_name="Progressive Insurance Agent")
        self.assertEqual(agent.department.code, "N")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        answer = client.post(reverse("hq-ask-agent", args=[agent.id]), {"message": "What is the rate?"})
        self.assertEqual(answer.status_code, 200)
        body = answer.json()["response"]
        self.assertIn("1500.00", body)
        self.assertIn("6 months", body)
        self.assertIn("Nour Ali", body)
        self.assertIn("do not log into the carrier", body.lower())

    def test_carrier_agent_reads_the_quote_the_person_named(self):
        from decimal import Decimal

        from core.hq_services import seat_company_rate_agents
        from core.insurance_desk_models import InsuranceQuoteOption
        from core.models import InsuranceCompany, InsuranceQuoteLead

        initialize_hq(self.org, self.owner)
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        older = InsuranceQuoteLead.objects.create(
            organization=self.org, client_name="Nour Ali", phone="5551112222", stage="quoted",
        )
        newer = InsuranceQuoteLead.objects.create(
            organization=self.org, client_name="Sam Newest", phone="5550001111", stage="quoting",
        )
        InsuranceQuoteOption.objects.create(
            lead=older, company=company, carrier_name="Progressive",
            term_premium=Decimal("1500.00"), term_months=6,
        )
        InsuranceQuoteOption.objects.create(
            lead=newer, company=company, carrier_name="Progressive",
            term_premium=Decimal("900.00"), term_months=6,
        )
        seat_company_rate_agents(self.org, self.owner)
        agent = HqWorkforceMember.objects.get(organization=self.org, display_name="Progressive Insurance Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        answer = client.post(
            reverse("hq-ask-agent", args=[agent.id]),
            {"message": "What is the Progressive rate for Nour Ali?"},
        )
        body = answer.json()["response"]
        self.assertIn("1500.00", body)
        self.assertIn("Nour Ali's quote", body)
        self.assertNotIn("900.00", body)
        self.assertNotIn("Sam Newest", body)

    def test_carrier_agent_lists_missing_file_items_without_the_license_number(self):
        from core.hq_services import seat_company_rate_agents
        from core.models import InsuranceCompany, InsuranceQuoteLead

        initialize_hq(self.org, self.owner)
        InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        InsuranceQuoteLead.objects.create(
            organization=self.org,
            client_name="Nour Ali",
            phone="5551112222",
            dl_number="D1234567",
            stage="new",
        )
        seat_company_rate_agents(self.org, self.owner)
        agent = HqWorkforceMember.objects.get(organization=self.org, display_name="Progressive Insurance Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        body = client.post(
            reverse("hq-ask-agent", args=[agent.id]),
            {"message": "What is the rate for Nour Ali?"},
        ).json()["response"]
        self.assertIn("File: missing", body)
        self.assertIn("date of birth", body)
        self.assertIn("VIN", body)
        self.assertNotIn("D1234567", body)
        self.assertNotIn("5551112222", body)

    def test_carrier_agent_stops_a_file_with_two_drivers(self):
        from core.hq_services import seat_company_rate_agents
        from core.insurance_quote_pipeline_models import InsuranceQuoteLeadDriver
        from core.models import InsuranceCompany, InsuranceQuoteLead

        initialize_hq(self.org, self.owner)
        InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        lead = InsuranceQuoteLead.objects.create(
            organization=self.org,
            client_name="Nour Ali",
            phone="5551112222",
            vin="1HGBH41JXMN109186",
            vehicle_make="Honda",
            stage="new",
        )
        InsuranceQuoteLeadDriver.objects.create(lead=lead, full_name="Sam Driver")
        seat_company_rate_agents(self.org, self.owner)
        agent = HqWorkforceMember.objects.get(organization=self.org, display_name="Progressive Insurance Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        body = client.post(
            reverse("hq-ask-agent", args=[agent.id]),
            {"message": "Can the runner quote Nour Ali?"},
        ).json()["response"]
        self.assertIn("2 drivers", body)
        self.assertIn("quotes this file by hand", body)
        self.assertNotIn("1HGBH41JXMN109186", body)

    def test_follow_up_stays_on_the_named_quote(self):
        from decimal import Decimal

        from core.hq_services import seat_company_rate_agents
        from core.insurance_desk_models import InsuranceQuoteOption
        from core.models import InsuranceCompany, InsuranceQuoteLead

        initialize_hq(self.org, self.owner)
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        older = InsuranceQuoteLead.objects.create(
            organization=self.org, client_name="Nour Ali", phone="5551112222", stage="quoted",
        )
        newer = InsuranceQuoteLead.objects.create(
            organization=self.org, client_name="Sam Newest", phone="5550001111", stage="quoting",
        )
        InsuranceQuoteOption.objects.create(
            lead=older, company=company, carrier_name="Progressive",
            term_premium=Decimal("1500.00"), term_months=6,
        )
        InsuranceQuoteOption.objects.create(
            lead=newer, company=company, carrier_name="Progressive",
            term_premium=Decimal("900.00"), term_months=6,
        )
        seat_company_rate_agents(self.org, self.owner)
        agent = HqWorkforceMember.objects.get(organization=self.org, display_name="Progressive Insurance Agent")
        client = Client()
        client.login(username="hq_owner", password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        client.post(reverse("hq-ask-agent", args=[agent.id]), {"message": "What is the rate for Nour Ali?"})
        body = client.post(
            reverse("hq-ask-agent", args=[agent.id]),
            {"message": "what about it"},
        ).json()["response"]
        self.assertIn("1500.00", body)
        self.assertNotIn("900.00", body)

    def test_only_three_starter_carriers_stay_seated(self):
        from core.hq_services import seat_company_rate_agents
        from core.models import InsuranceCompany

        initialize_hq(self.org, self.owner)
        InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        InsuranceCompany.objects.create(organization=self.org, name="National General")
        InsuranceCompany.objects.create(organization=self.org, name="NYAIP")
        extra = InsuranceCompany.objects.create(organization=self.org, name="Geico")
        department = HqDepartment.objects.get(organization=self.org, code="N")
        stale_role = HqWorkforceRole.objects.create(
            organization=self.org,
            department=department,
            code=f"carrier_rate_{extra.id}",
            title="Geico Insurance Agent",
            autonomy=HqWorkforceRole.Autonomy.SUPERVISED,
            responsibility="Old carrier seat.",
            is_active=True,
            display_order=250,
        )
        HqWorkforceMember.objects.create(
            organization=self.org,
            kind=HqWorkforceMember.Kind.AI,
            department=department,
            role=stale_role,
            display_name="Geico Insurance Agent",
            is_active=True,
        )
        created = seat_company_rate_agents(self.org, self.owner)
        self.assertEqual(created, 3)
        active = set(
            HqWorkforceMember.objects.filter(
                organization=self.org,
                role__code__startswith="carrier_rate_",
                is_active=True,
            ).values_list("display_name", flat=True)
        )
        self.assertEqual(
            active,
            {"Progressive Insurance Agent", "National General Insurance Agent", "NYAIP Insurance Agent"},
        )
        stale_role.refresh_from_db()
        self.assertFalse(stale_role.is_active)

    def test_finance_audit_splits_insurance_and_dmv(self):
        from datetime import timedelta
        from decimal import Decimal

        from django.utils import timezone

        from core.expense_models import Expense, ExpenseLabel
        from core.hq_finance import finance_audit
        from core.models import Client, DailyPaymentTransaction, InsuranceCompany, InsurancePolicy, ServiceRecord

        today = timezone.localdate()
        client = Client.objects.create(organization=self.org, first_name="Nour", last_name="Ali")
        DailyPaymentTransaction.objects.create(
            organization=self.org,
            client=client,
            transaction_date=today,
            amount=Decimal("250.00"),
            payment_type="new_business",
            payment_method="zelle",
            is_cleared=False,
        )
        ServiceRecord.objects.create(
            organization=self.org,
            handled_by=self.owner,
            client_name="Plate Client",
            service_type="vehicle_registration",
            service_fee=Decimal("80.00"),
            processing_fee=Decimal("30.00"),
            transaction_date=today,
            status="pending",
            payment_method="cash",
        )
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="P-100",
            premium=Decimal("1000.00"),
            commission_amount=Decimal("100.00"),
            commission_received=False,
            stage="bound",
            status="active",
            start_date=today,
            end_date=today + timedelta(days=180),
            bound_date=today,
        )
        label = ExpenseLabel.objects.create(organization=self.org, name="Rent")
        Expense.objects.create(organization=self.org, label=label, amount=Decimal("40.00"), expense_date=today)

        insurance = finance_audit(self.org, "What insurance payments need a review?")
        self.assertIn("Side: Insurance.", insurance)
        self.assertIn("Nour Ali", insurance)
        self.assertNotIn("DMV daily payments", insurance)

        dmv = finance_audit(self.org, "What DMV payments need a review?")
        self.assertIn("Side: DMV.", dmv)
        self.assertIn("DMV daily payments", dmv)
        self.assertNotIn("Insurance daily payments", dmv)

        commission = finance_audit(self.org, "What commission is still not collected?")
        self.assertIn("Side: Insurance.", commission)
        self.assertIn("Progressive", commission)
        self.assertIn("still not collected", commission)
        self.assertIn("100.00", commission)

        expenses = finance_audit(self.org, "What expenses do we have?")
        self.assertIn("Side: office expenses.", expenses)
        self.assertIn("Rent", expenses)
        self.assertIn("40.00", expenses)

    def test_finance_year_and_net_profit_use_the_book_formula(self):
        from datetime import date
        from decimal import Decimal

        from core.hq_finance import finance_audit
        from core.models import BankAccount, BankTransaction, Client, InsuranceCompany, InsurancePolicy

        client = Client.objects.create(organization=self.org, first_name="Year", last_name="Client")
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="Y-2026",
            premium=Decimal("2000.00"),
            commission_amount=Decimal("200.00"),
            commission_received=True,
            broker_fee=Decimal("50.00"),
            stage="bound",
            status="active",
            start_date=date(2026, 3, 1),
            end_date=date(2026, 9, 1),
            bound_date=date(2026, 3, 1),
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="Y-INACTIVE",
            premium=Decimal("800.00"),
            commission_amount=Decimal("40.00"),
            commission_received=True,
            broker_fee=Decimal("0.00"),
            stage="bound",
            status="inactive",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 7, 1),
            bound_date=date(2026, 1, 1),
            inactive_date=date(2026, 1, 1),
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="Y-2025",
            premium=Decimal("9000.00"),
            commission_amount=Decimal("999.00"),
            commission_received=True,
            broker_fee=Decimal("10.00"),
            stage="bound",
            status="active",
            start_date=date(2025, 3, 1),
            end_date=date(2025, 9, 1),
            bound_date=date(2025, 3, 1),
        )

        account = BankAccount.objects.create(organization=self.org, account_name="Insurance", balance=Decimal("0.00"))
        BankTransaction.objects.create(
            bank_account=account,
            insurance_company=company,
            transaction_type=BankTransaction.TransactionType.EXPENSE_DEBIT_TRANSFER,
            amount=Decimal("25.00"),
            category="Office",
            date=date(2026, 4, 1),
        )
        BankTransaction.objects.create(
            bank_account=account,
            insurance_company=company,
            transaction_type=BankTransaction.TransactionType.DEBIT_TRANSFER,
            amount=Decimal("70.00"),
            category="Transfer",
            date=date(2026, 4, 2),
        )

        audit = finance_audit(self.org, "I need the whole commission in 2026")
        self.assertIn("calendar year 2026", audit)
        self.assertIn(
            "Net profit = commission received $280.00 + broker fee $50.00 "
            "- returned commission on inactive policies $80.00 "
            "- Expenses + Debit Transfer $25.00 = $225.00.",
            audit,
        )
        self.assertNotIn("70.00", audit)
        self.assertNotIn("999.00", audit)

        follow = finance_audit(self.org, "what is the net profit", context="User: I need the whole commission in 2026")
        self.assertIn("calendar year 2026", follow)
        self.assertIn("$225.00", follow)

    def test_inactive_premium_stays_on_premium_and_offers_a_nearby_figure(self):
        from datetime import date
        from decimal import Decimal

        from core.hq_finance import finance_audit
        from core.models import Client, InsuranceCompany, InsurancePolicy

        client = Client.objects.create(organization=self.org, first_name="Inactive", last_name="Premium")
        company = InsuranceCompany.objects.create(organization=self.org, name="Progressive")
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="INACT-800",
            premium=Decimal("800.00"),
            stage="bound",
            status="inactive",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 7, 1),
            bound_date=date(2026, 1, 1),
            inactive_date=date(2026, 2, 1),
        )
        InsurancePolicy.objects.create(
            organization=self.org,
            client=client,
            insurance_company=company,
            policy_number="ACTIVE-2000",
            premium=Decimal("2000.00"),
            stage="bound",
            status="active",
            start_date=date(2026, 3, 1),
            end_date=date(2026, 9, 1),
            bound_date=date(2026, 3, 1),
        )

        audit = finance_audit(self.org, "I want the inactive policies premium all over the year 2026")
        self.assertIn("calendar year 2026", audit)
        self.assertIn("Answer: Inactive policy premium in this window is $800.00 on 1 policy.", audit)
        self.assertIn("Nearby:", audit)
        self.assertIn("Active policy premium", audit)
        self.assertNotIn("Insurance daily payments", audit)
