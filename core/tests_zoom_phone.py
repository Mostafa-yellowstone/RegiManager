"""Zoom Phone posts the finished call back onto the office file."""

import hashlib
import hmac
import json
import time

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import Organization, OrganizationMembership, ServiceRecord
from core.voice_models import PhoneCall
from core.zoom_phone import validation_token

User = get_user_model()
SECRET = "zoom-test-secret"


def _signed_post(client, payload, secret=SECRET, timestamp=None, signature=None):
    body = json.dumps(payload).encode()
    stamp = str(int(time.time())) if timestamp is None else timestamp
    if signature is None:
        digest = hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
        signature = "v0=" + digest
    return client.post(
        reverse("zoom-phone-webhook"),
        data=body,
        content_type="application/json",
        HTTP_X_ZM_REQUEST_TIMESTAMP=stamp,
        HTTP_X_ZM_SIGNATURE=signature,
    )


@override_settings(
    SECURE_SSL_REDIRECT=False,
    ZOOM_WEBHOOK_SECRET_TOKEN=SECRET,
    VOICE_ORGANIZATION_ID="",
    VOICE_AGENT_API_KEY="unused",
)
class ZoomPhoneWebhookTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Zoom Org", city="Brooklyn", state="NY")
        user = User.objects.create_user(username="zoom_owner", password="pass")
        OrganizationMembership.objects.create(
            user=user, organization=self.org, role=OrganizationMembership.Role.OWNER, is_active=True
        )
        self.call = PhoneCall.objects.create(
            organization=self.org,
            zoom_call_id="voice-session-1",
            caller_number="+17186230134",
            caller_digits="7186230134",
            outcome=PhoneCall.Outcome.HANDED_OFF,
        )

    def test_validation_returns_the_hmac(self):
        response = _signed_post(
            self.client,
            {"event": "endpoint.url_validation", "payload": {"plainToken": "plain-1"}},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["plainToken"], "plain-1")
        self.assertEqual(response.json()["encryptedToken"], validation_token(SECRET, "plain-1"))

    def test_bad_signature_and_stale_timestamp_are_refused(self):
        bad = _signed_post(
            self.client,
            {"event": "phone.callee_call_element_completed", "payload": {}},
            signature="v0=nope",
        )
        self.assertEqual(bad.status_code, 401)
        stale = _signed_post(
            self.client,
            {"event": "phone.callee_call_element_completed", "payload": {}},
            timestamp="1000",
        )
        self.assertEqual(stale.status_code, 401)

    def test_finished_call_attaches_to_the_open_file_and_keeps_the_handoff(self):
        response = _signed_post(
            self.client,
            {
                "event": "phone.callee_call_element_completed",
                "payload": {
                    "object": {
                        "call_elements": [
                            {
                                "call_id": "zoom-call-9",
                                "caller_did_number": "+1 (718) 623-0134",
                                "result": "answered",
                                "talk_time": 86,
                                "recording_id": "rec-9",
                                "caller_email": "hidden@example.com",
                            }
                        ]
                    }
                },
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["call_ids"], [self.call.id])
        self.call.refresh_from_db()
        self.assertEqual(self.call.zoom_log_id, "zoom-call-9")
        self.assertEqual(self.call.zoom_call_id, "voice-session-1")
        self.assertEqual(self.call.duration_seconds, 86)
        self.assertEqual(self.call.recording_id, "rec-9")
        self.assertEqual(self.call.zoom_result, "answered")
        self.assertEqual(self.call.outcome, PhoneCall.Outcome.HANDED_OFF)
        self.assertIsNotNone(self.call.ended_at)
        self.assertNotIn("hidden@example.com", json.dumps(self.call.collected))
        self.assertEqual(ServiceRecord.objects.count(), 0)
        self.assertEqual(PhoneCall.objects.count(), 1)


@override_settings(SECURE_SSL_REDIRECT=False, ZOOM_WEBHOOK_SECRET_TOKEN="")
class ZoomPhoneLockedTests(TestCase):
    def test_empty_secret_refuses_the_endpoint(self):
        response = _signed_post(self.client, {"event": "endpoint.url_validation", "payload": {}}, secret="")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "zoom webhook secret is not configured")
