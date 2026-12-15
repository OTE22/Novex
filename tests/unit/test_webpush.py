"""Content-free Web Push: VAPID tokens, the push-service allowlist and addresses that are gone."""
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from voice_agent.infrastructure.notifications.webpush import WebPush, b64url, push_endpoint

FCM = "https://fcm.googleapis.com/fcm/send/abc123"


class Recorder:
    def __init__(self, status=201):
        self.status, self.sent = status, []

    def post(self, url, headers, content):
        self.sent.append((url, headers, content))
        return type("Response", (), {"status_code": self.status})()


def test_the_vapid_token_is_signed_for_the_push_service_and_verifies_with_the_public_key(tmp_path):
    push = WebPush(tmp_path / "push", "https://novex.example.com", Recorder())
    point = __import__("base64").urlsafe_b64decode(push.public_key + "=" * (-len(push.public_key) % 4))
    assert len(point) == 65 and point[0] == 4
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    claims = jwt.decode(push.token(FCM), public, algorithms=["ES256"], audience="https://fcm.googleapis.com")
    assert claims["sub"] == "https://novex.example.com"
    assert jwt.get_unverified_header(push.token(FCM))["typ"] == "JWT"
    # The key is created once and reused, so subscribed devices keep working after a restart.
    again = WebPush(tmp_path / "push", "https://novex.example.com", Recorder())
    assert again.public_key == push.public_key
    assert serialization.load_pem_private_key((tmp_path / "push" / "vapid.pem").read_bytes(), None)


def test_a_wake_up_carries_no_content_and_a_gone_address_is_reported(tmp_path):
    sender = Recorder()
    push = WebPush(tmp_path, "https://novex.example.com", sender)
    assert push.wake(FCM) is True
    url, headers, body = sender.sent[0]
    assert url == FCM and body == b"" and headers["TTL"] == "300" and headers["Urgency"] == "high"
    assert headers["Authorization"].startswith("vapid t=") and headers["Authorization"].endswith("k=" + push.public_key)
    for status in (404, 410):
        assert WebPush(tmp_path, "s", Recorder(status)).wake(FCM) is False
    assert WebPush(tmp_path, "s", Recorder(500)).wake(FCM) is True


@pytest.mark.parametrize("endpoint", [
    FCM, "https://updates.push.services.mozilla.com/wpush/v2/x", "https://web.push.apple.com/QH", 
    "https://wns2-db5p.notify.windows.com/w/?token=x"])
def test_known_push_services_are_accepted(endpoint):
    assert push_endpoint(endpoint) == endpoint


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://localhost/x", "https://evil.example/x",
    "https://fcm.googleapis.com.evil.example/x", "https://evilpush.apple.com/x", "https://u:p@fcm.googleapis.com/x",
    "https://fcm.googleapis.com:8443/x", "", "https://fcm.googleapis.com/" + "a" * 1100, None])
def test_any_other_address_is_refused_so_the_service_cannot_be_pointed_elsewhere(endpoint):
    with pytest.raises(ValueError):
        push_endpoint(endpoint)
    with pytest.raises(ValueError):
        WebPush.__new__(WebPush).wake(endpoint)
