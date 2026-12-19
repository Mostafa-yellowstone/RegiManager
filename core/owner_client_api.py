"""Read-only client intelligence for Pulse owners.

Search covers every office the signed-in user owns. A client-supplied
organization id is never treated as permission.
"""

from __future__ import annotations

from django.db.models import Q
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .client_search import build_full_client_search_q, score_client_match
from .models import Client, InsurancePolicy, OrganizationMembership, ServiceRecord
from .policies import active_memberships_qs


def owner_organization_ids(user) -> list[int]:
    return list(
        active_memberships_qs(user)
        .filter(
            role=OrganizationMembership.Role.OWNER,
            organization__is_active=True,
        )
        .values_list("organization_id", flat=True)
    )


class OwnerClientSearchView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def get(self, request):
        org_ids = owner_organization_ids(request.user)
        if not org_ids:
            return Response({"detail": "Owner access required."}, status=status.HTTP_403_FORBIDDEN)

        query = " ".join((request.query_params.get("q") or "").split())
        try:
            page = max(int(request.query_params.get("page") or 1), 1)
            page_size = min(max(int(request.query_params.get("page_size") or 20), 1), 25)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid page."}, status=status.HTTP_400_BAD_REQUEST)

        office_raw = (request.query_params.get("office_id") or "").strip()
        office_id = int(office_raw) if office_raw.isdigit() and int(office_raw) in org_ids else None

        if len(query) < 2:
            return Response({"query": query, "count": 0, "page": page, "results": []})

        text_q = build_full_client_search_q(query)
        policy_ids = list(
            InsurancePolicy.objects.filter(organization_id__in=org_ids, policy_number__icontains=query)
            .values_list("client_id", flat=True)[:200]
        )
        record_ids = list(
            ServiceRecord.objects.filter(organization_id__in=org_ids)
            .filter(Q(receipt_number__icontains=query) | Q(case_id__icontains=query))
            .values_list("vehicle__client_id", flat=True)[:200]
        )
        clients = Client.objects.filter(organization_id__in=org_ids).filter(
            text_q | Q(pk__in=policy_ids) | Q(pk__in=[pk for pk in record_ids if pk])
        )
        if office_id:
            clients = clients.filter(organization_id=office_id)
        candidates = list(clients.select_related("organization").distinct()[:200])
        ranked = sorted(candidates, key=lambda client: score_client_match(client, query), reverse=True)
        start = (page - 1) * page_size
        page_rows = ranked[start : start + page_size]
        return Response(
            {
                "query": query,
                "count": len(ranked),
                "page": page,
                "results": [_client_card(client) for client in page_rows],
            }
        )


class OwnerClientDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def get(self, request, client_id: int):
        org_ids = owner_organization_ids(request.user)
        client = (
            Client.objects.filter(pk=client_id, organization_id__in=org_ids)
            .select_related("organization")
            .first()
        )
        if not client:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        policies = list(
            InsurancePolicy.objects.filter(client=client, organization_id__in=org_ids)
            .select_related("insurance_company")
            .order_by("-id")[:40]
        )
        records = list(
            ServiceRecord.objects.filter(organization_id=client.organization_id)
            .filter(Q(vehicle__client=client) | Q(client_name__iexact=client.name))
            .order_by("-transaction_date", "-id")[:40]
        )
        return Response(
            {
                "client": _client_card(client),
                "policies": [
                    {
                        "id": policy.id,
                        "policy_number": policy.policy_number,
                        "stage": policy.stage,
                        "status": policy.status,
                        "company": policy.insurance_company.name if policy.insurance_company_id else "",
                        "premium": str(policy.premium or "0"),
                        "commission": str(policy.commission or "0"),
                        "broker_fee": str(policy.broker_fee or "0"),
                    }
                    for policy in policies
                ],
                "dmv_records": [
                    {
                        "id": record.id,
                        "receipt_number": record.receipt_number,
                        "service_type": record.service_type,
                        "status": record.status,
                        "transaction_date": record.transaction_date.isoformat() if record.transaction_date else None,
                        "processing_fee": str(record.processing_fee or "0"),
                        "service_fee": str(record.service_fee or "0"),
                    }
                    for record in records
                ],
            }
        )


def _client_card(client: Client) -> dict:
    return {
        "id": client.id,
        "name": client.full_display_name or client.name,
        "office_id": client.organization_id,
        "office_name": client.organization.name,
        "phone": client.phone_number,
        "email": client.email,
        "business_name": client.business_name,
        "is_commercial": bool(client.is_commercial),
    }
