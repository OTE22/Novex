"""Browser sign-in for the web workspace: one-time links and signed HttpOnly session cookies."""
import base64
import hashlib
import hmac
import json
import re
import secrets
from threading import Lock
from time import time

COOKIE = "novex_session"
SESSION_SECONDS = 30 * 24 * 3600
# Long enough to carry a link from the computer to a phone; opening it only shows a confirmation.
LINK_SECONDS = 300
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class BrowserSessions:
    """Issue and verify browser credentials derived from the service's actor tokens.

    A signed value names its actor, whether it is read-only, its purpose and its expiry.
    Each signing key is derived from the actor's own token, so rotating VOICE_AGENT_TOKEN
    signs every browser out without a session table. Sign-in links expire after five
    minutes and are accepted once per process. Opening a link only checks it; the browser's confirmation
    redeems it, so a link preview or prefetch cannot use it up. The token itself never reaches the page.
    """

    def __init__(self, credentials, viewer=None):
        self.secrets = dict(credentials)
        self.viewer = viewer
        self.used = {}
        self.lock = Lock()

    def _key(self, actor, readonly, purpose):
        token = self.viewer if readonly else self.secrets.get(actor)
        if not token:
            return None
        return hmac.new(token.encode(), b"novex-browser-" + purpose.encode(), hashlib.sha256).digest()

    def match(self, supplied):
        """Return (actor, readonly) for a pasted operator or viewer token, else None."""
        if not supplied or not supplied.isascii():
            return None
        for actor, token in self.secrets.items():
            if hmac.compare_digest(supplied, token):
                return actor, False
        if self.viewer and "local" in self.secrets and hmac.compare_digest(supplied, self.viewer):
            return "local", True
        return None

    def issue(self, actor, readonly, purpose="session", lifetime=SESSION_SECONDS):
        key = self._key(actor, readonly, purpose)
        if key is None:
            raise ValueError("Unknown actor.")
        body = _encode(json.dumps({"a": actor, "r": bool(readonly), "e": int(time()) + lifetime,
                                   "n": secrets.token_urlsafe(12)}, separators=(",", ":")).encode())
        return body + "." + _encode(hmac.new(key, body.encode(), hashlib.sha256).digest())

    def verify(self, value, purpose="session"):
        """Return (actor, readonly, claims) for a valid unexpired value, else None."""
        try:
            body, signature = (value or "").split(".", 1)
            claims = json.loads(_decode(body))
            actor, readonly = claims["a"], bool(claims["r"])
            key = self._key(actor, readonly, purpose)
            if key is None or not isinstance(claims["e"], int) or claims["e"] < time():
                return None
            expected = _encode(hmac.new(key, body.encode(), hashlib.sha256).digest())
            return (actor, readonly, claims) if hmac.compare_digest(signature, expected) else None
        except (ValueError, KeyError, TypeError):
            return None

    def usable(self, code):
        """Whether a sign-in link is valid, unexpired and not yet used, without using it up."""
        checked = self.verify(code, "link")
        if not checked:
            return False
        with self.lock:
            return checked[2]["n"] not in self.used

    def redeem(self, code):
        """Accept a sign-in link once; return (actor, readonly) or None."""
        checked = self.verify(code, "link")
        if not checked:
            return None
        actor, readonly, claims = checked
        now = time()
        with self.lock:
            self.used = {nonce: end for nonce, end in self.used.items() if end >= now}
            if claims["n"] in self.used:
                return None
            self.used[claims["n"]] = claims["e"]
        return actor, readonly


def same_origin(headers, base_url):
    """Accept a cookie-authenticated change only from the page's own origin."""
    origin = headers.get("origin")
    return bool(origin) and origin.rstrip("/") == str(base_url).rstrip("/")
