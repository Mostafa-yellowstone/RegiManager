"""One navigation list for the active workspace. Each module appears once."""
from __future__ import annotations

from django.urls import reverse


def build_portal_nav(request, flags: dict) -> list[dict]:
    path = request.path or ""
    match = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
    items: list[dict] = []

    def add(key: str, label: str, url_name: str):
        url = reverse(url_name)
        if any(item["key"] == key or item["url"] == url for item in items):
            return
        if key == "insurance":
            active = path.startswith("/insurance/")
        elif key == "spaces":
            active = path.startswith("/dashboard/spaces/") or path.startswith("/inventory/")
        else:
            active = match == url_name
        items.append({"key": key, "label": label, "url": url, "active": active})

    agent = bool(flags.get("show_agent_portal_nav"))
    psb = bool(flags.get("nav_has_psb"))
    if agent and psb:
        add("home", "Home", "agent-portal-home")
        add("operations", "Operations", "dashboard")
    elif agent:
        add("home", "Home", "agent-portal-home")
    if agent:
        add("tasks", "Tasks", "agent-portal-tasks-board")
    elif psb or flags.get("user_organizations"):
        add("home", "Home", "dashboard")
    if flags.get("nav_has_insurance"):
        add("insurance", "Insurance", "insurance-home")
    add("clients", "Clients", "all-clients")
    if psb and flags.get("automation_enabled"):
        add("automation", "Automation", "upcoming-expirations")
    if psb and flags.get("can_view_finance_bi"):
        add("finance", "Finance", "finance-hub")
    if flags.get("nav_has_insurance"):
        add("reports", "Reports", "insurance-reports")
    if psb and flags.get("can_view_partners"):
        add("partners", "Partners", "all-referrals")
    if psb and flags.get("can_view_spaces"):
        add("spaces", "Spaces", "spaces-home")
    if flags.get("user_nav_role") == "PSB Owner":
        # Missing flags keep the previous nav: owners see both areas.
        if flags.get("show_hq", True):
            add("hq", "HQ", "hq-home")
        if flags.get("show_office", True):
            add("office", "Office", "hq-office")
    if flags.get("can_manage_email_marketing"):
        add("email", "Email", "email-marketing-home")
    add("news", "News", "site-news-list")
    return items
