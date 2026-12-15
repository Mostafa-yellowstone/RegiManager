"""Owner settings for automatic Progressive personal-auto quotes."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods

from .http import deny_access
from .insurance_quote_permissions import can_manage_quote_distribution, membership_for_org
from .insurance_quote_pipeline_views import _active_org
from .quote_automation_models import QuoteAutomationAudit
from .quote_automation_policy import AUTOMATIC_INTEGRATIONS, apply_policy_change, approve_coverage_template, policy_for
from .quote_engine import runner_queue


_COVERAGE_INPUTS = ("bi_pd", "med_pay", "obel", "snapshot", "coverage_type", "deductible_comp", "deductible_collision")


def _posted_coverage(request) -> dict:
    return {key: (request.POST.get(key) or "").strip() for key in _COVERAGE_INPUTS}


def _settings_page(request, org, policy, coverage=None):
    from .insurance_area_views import _render_page

    stored = policy.coverage_template if isinstance(policy.coverage_template, dict) else {}
    shown = coverage if coverage is not None else {key: stored.get(key, "") for key in _COVERAGE_INPUTS}

    def extra(organization, membership):
        current = policy if organization.id == org.id else policy_for(organization)
        progressive = current.carriers.filter(carrier_key="progressive", line_of_business="auto").first()
        return {
            "organization": organization,
            "policy": current,
            "progressive_enabled": bool(progressive and progressive.enabled),
            "integrations": AUTOMATIC_INTEGRATIONS,
            "runner_available": runner_queue.runner_online(organization),
            "audits": QuoteAutomationAudit.objects.filter(organization=organization).select_related("actor")[:12],
            "coverage": shown,
        }

    return _render_page(request, "automation", "core/quote_automation_settings.html", extra=extra, label="Settings")


@login_required
@require_http_methods(["GET", "POST"])
def quote_automation_settings(request):
    org = _active_org(request)
    if org is None:
        deny_access("Organization required.")
    membership = membership_for_org(request.user, org)
    if not can_manage_quote_distribution(request.user, org, membership=membership):
        deny_access("Owner or manager access required.")
    if request.method == "POST":
        posted = _posted_coverage(request)
        if any(posted.values()):
            template = {key: posted[key] for key in ("bi_pd", "med_pay", "obel", "snapshot")}
            if posted["coverage_type"]:
                template["coverage_type"] = posted["coverage_type"]
            if posted["deductible_comp"]:
                template["deductible_comp"] = posted["deductible_comp"]
            if posted["deductible_collision"]:
                template["deductible_collision"] = posted["deductible_collision"]
            try:
                approve_coverage_template(org, request.user, template)
            except ValueError as exc:
                messages.error(request, str(exc))
                return _settings_page(request, org, policy_for(org), posted)
        apply_policy_change(
            org,
            request.user,
            enabled=request.POST.get("enabled") == "1",
            progressive_auto=request.POST.get("progressive_auto") == "1",
        )
        messages.success(request, "Quote automation settings saved.")
        return redirect("quote-automation-settings")
    return _settings_page(request, org, policy_for(org))
