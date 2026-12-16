"""HQ/Office visibility switches and organization-scoped news."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from core.models import Organization, OrganizationMembership, SiteNews, SiteNewsRead

User = get_user_model()


def _nav_labels(response):
    return [item["label"] for item in response.context["portal_nav"]]


class HqOfficeVisibilityTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Visible Org", city="Brooklyn", state="NY")
        self.owner = User.objects.create_user(username="area_owner", password="pass")
        self.agent = User.objects.create_user(username="area_agent", password="pass")
        OrganizationMembership.objects.create(
            user=self.owner,
            organization=self.org,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )
        OrganizationMembership.objects.create(
            user=self.agent,
            organization=self.org,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
        )

    def _login(self, username):
        client = Client()
        client.login(username=username, password="pass")
        session = client.session
        session["active_org_id"] = self.org.id
        session.save()
        return client

    def test_visible_office_and_hq_stay_in_nav_and_open_for_the_owner(self):
        self.assertTrue(self.org.show_hq)
        self.assertTrue(self.org.show_office)
        owner = self._login("area_owner")
        page = owner.get(reverse("site-news-list"))
        self.assertEqual(page.status_code, 200)
        labels = _nav_labels(page)
        self.assertIn("HQ", labels)
        self.assertIn("Office", labels)
        self.assertEqual(owner.get(reverse("hq-home")).status_code, 200)
        self.assertEqual(owner.get(reverse("hq-office")).status_code, 200)

    def test_hidden_office_and_hq_are_absent_from_nav_and_closed_to_staff(self):
        self.org.show_hq = False
        self.org.show_office = False
        self.org.save(update_fields=["show_hq", "show_office"])

        owner = self._login("area_owner")
        owner_page = owner.get(reverse("site-news-list"))
        self.assertEqual(owner_page.status_code, 200)
        labels = _nav_labels(owner_page)
        self.assertNotIn("HQ", labels)
        self.assertNotIn("Office", labels)
        self.assertNotContains(owner_page, reverse("hq-home"))
        self.assertNotContains(owner_page, reverse("hq-office"))

        agent = self._login("area_agent")
        agent_page = agent.get(reverse("site-news-list"))
        self.assertEqual(agent_page.status_code, 200)
        agent_labels = _nav_labels(agent_page)
        self.assertNotIn("HQ", agent_labels)
        self.assertNotIn("Office", agent_labels)
        self.assertEqual(agent.get(reverse("hq-home")).status_code, 403)
        self.assertEqual(agent.get(reverse("hq-office")).status_code, 403)
        self.assertEqual(agent.post(reverse("hq-ask-agent", args=[1]), {"message": "hello"}).status_code, 403)
        self.assertEqual(owner.get(reverse("hq-home")).status_code, 403)
        self.assertEqual(owner.get(reverse("hq-office")).status_code, 403)

    def test_admin_visibility_switches_stay_reachable_when_areas_are_hidden(self):
        self.org.show_hq = False
        self.org.show_office = False
        self.org.save(update_fields=["show_hq", "show_office"])
        User.objects.create_superuser("area_admin", "area-admin@example.com", "pass")
        admin = self._login("area_admin")
        form = admin.get(reverse("admin:core_organization_change", args=[self.org.id]))
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, 'name="show_hq"')
        self.assertContains(form, 'name="show_office"')
        self.assertEqual(admin.get(reverse("hq-home")).status_code, 200)
        self.assertEqual(admin.get(reverse("hq-office")).status_code, 200)


class OrganizationNewsScopeTests(TestCase):
    def setUp(self):
        self.org_a = Organization.objects.create(name="News A", city="NYC", state="NY")
        self.org_b = Organization.objects.create(name="News B", city="LA", state="CA")
        self.owner_a = User.objects.create_user(username="news_owner_a", password="pass")
        self.staff_b = User.objects.create_user(username="news_staff_b", password="pass")
        self.client_b = User.objects.create_user(username="news_client_b", password="pass")
        OrganizationMembership.objects.create(
            user=self.owner_a,
            organization=self.org_a,
            role=OrganizationMembership.Role.OWNER,
            is_active=True,
        )
        OrganizationMembership.objects.create(
            user=self.staff_b,
            organization=self.org_b,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
            can_manage_news=True,
        )
        OrganizationMembership.objects.create(
            user=self.client_b,
            organization=self.org_b,
            role=OrganizationMembership.Role.AGENT,
            is_active=True,
        )
        self.secret = SiteNews.objects.create(
            organization=self.org_a,
            title="Org A private bulletin",
            content="Only organization A may read this sentence.",
            is_active=True,
            published_by=self.owner_a,
        )
        self.local = SiteNews.objects.create(
            organization=self.org_b,
            title="Org B floor note",
            content="Organization B staff and clients see this.",
            is_active=True,
        )

    def _login(self, username, organization):
        client = Client()
        client.login(username=username, password="pass")
        session = client.session
        session["active_org_id"] = organization.id
        session.save()
        return client

    def test_news_from_org_a_is_invisible_to_org_b(self):
        staff = self._login("news_staff_b", self.org_b)
        latest = staff.get(reverse("get-latest-news"))
        self.assertEqual(latest.status_code, 200)
        body = latest.json()
        self.assertEqual(body["id"], self.local.id)
        self.assertEqual(body["title"], "Org B floor note")
        self.assertNotIn("Org A private bulletin", latest.content.decode())

        page = staff.get(reverse("site-news-list"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Org B floor note")
        self.assertNotContains(page, "Org A private bulletin")
        self.assertNotContains(page, "Only organization A may read this sentence.")
        titles = [item.title for item in page.context["news_items"]]
        self.assertEqual(titles, ["Org B floor note"])

        missing = staff.post(reverse("mark-site-news-read"), {"news_id": self.secret.id})
        self.assertEqual(missing.status_code, 404)
        self.assertFalse(SiteNewsRead.objects.filter(user=self.staff_b, news=self.secret).exists())

        staff.post(
            reverse("site-news-list"),
            {
                "action": "edit",
                "news_id": self.secret.id,
                "title": "Stolen title",
                "content": "Stolen body",
                "is_active": "on",
            },
        )
        self.secret.refresh_from_db()
        self.assertEqual(self.secret.title, "Org A private bulletin")
        self.assertEqual(self.secret.organization_id, self.org_a.id)

        client_user = self._login("news_client_b", self.org_b)
        client_latest = client_user.get(reverse("get-latest-news"))
        self.assertEqual(client_latest.json()["id"], self.local.id)
        self.assertNotIn(self.secret.title, client_latest.content.decode())
        client_page = client_user.get(reverse("site-news-list"))
        self.assertContains(client_page, "Org B floor note")
        self.assertNotContains(client_page, "Org A private bulletin")

        public = self.client.get(reverse("home"))
        self.assertNotContains(public, "Org A private bulletin")
        self.assertNotContains(public, "Only organization A may read this sentence.")

    def test_new_post_belongs_to_the_active_organization_only(self):
        owner = self._login("news_owner_a", self.org_a)
        owner.post(
            reverse("site-news-list"),
            {"title": "Posted for A", "content": "Scoped body", "is_active": "on"},
        )
        created = SiteNews.objects.get(title="Posted for A")
        self.assertEqual(created.organization_id, self.org_a.id)
        other = self._login("news_staff_b", self.org_b)
        page = other.get(reverse("site-news-list"))
        self.assertNotContains(page, "Posted for A")
