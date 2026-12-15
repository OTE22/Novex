"""Content-free Web Push: VAPID-signed wake-ups sent only to the browser vendors' push services."""
import base64
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

# The browser vendors' push services. Novex sends to nothing else, so a registered address cannot point
# the service at an internal or arbitrary server.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", ".push.services.mozilla.com", ".push.apple.com",
              ".notify.windows.com")
MAX_ENDPOINT = 1024


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def push_endpoint(value):
    """The endpoint when it is an https URL on a known push service, else a ValueError."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ENDPOINT or not value.isascii():
        raise ValueError("Push address is missing or too long.")
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("Push address must be a plain https URL.")
    if not any(host == name or (name.startswith(".") and host.endswith(name)) for name in PUSH_HOSTS):
        raise ValueError("Push address is not on a known browser push service.")
    return value


class WebPush:
    """Signs and sends empty Web Push messages (RFC 8030 with VAPID, RFC 8292) to registered devices.

    The message carries no data: it only wakes the page's service worker, which then asks this service
    what is waiting. File names and changes never pass through the push service. The signing key is
    created once in ``folder`` and kept readable by the owner only."""

    def __init__(self, folder, subject, client=None):
        self.folder = Path(folder)
        self.subject = subject
        self.client = client or httpx.Client(timeout=5, follow_redirects=False)
        self.key = self._load_key()

    def _load_key(self):
        path = self.folder / "vapid.pem"
        if path.exists():
            return serialization.load_pem_private_key(path.read_bytes(), password=None)
        key = ec.generate_private_key(ec.SECP256R1())
        self.folder.mkdir(parents=True, exist_ok=True)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(pem)
        return key

    @property
    def public_key(self):
        """The application server key a browser subscribes with (uncompressed P-256 point, base64url)."""
        return b64url(self.key.public_key().public_bytes(serialization.Encoding.X962,
                                                         serialization.PublicFormat.UncompressedPoint))

    def token(self, endpoint, now=None):
        """The VAPID JWT for ``endpoint``'s push service, valid for 12 hours."""
        parts = urlsplit(endpoint)
        claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int((now or time.time()) + 12 * 3600),
                  "sub": self.subject}
        return jwt.encode(claims, self.key, algorithm="ES256", headers={"typ": "JWT"})

    def wake(self, endpoint):
        """Send one empty, urgent message. Returns False when the service says the address is gone."""
        endpoint = push_endpoint(endpoint)
        headers = {"Authorization": f"vapid t={self.token(endpoint)}, k={self.public_key}", "TTL": "300",
                   "Urgency": "high", "Content-Length": "0"}
        try:
            response = self.client.post(endpoint, headers=headers, content=b"")
        except httpx.HTTPError as exc:
            logging.getLogger(__name__).warning("Push delivery failed (%s)", type(exc).__name__)
            return True
        if response.status_code in (404, 410):
            return False
        if response.status_code >= 300:
            logging.getLogger(__name__).warning("Push service answered %s", response.status_code)
        return True
