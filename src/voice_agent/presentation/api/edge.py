"""The service's internet edge: accepted hosts, remote-request marking, hidden API docs, security headers,
per-client limits on failed sign-ins and a size limit on remote request bodies (larger for signed-in chat
messages, which may carry images)."""
import re
from time import monotonic

from voice_agent.config import LOOPBACK_HOSTS

DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
# Proxies such as cloudflared add these; a local client normally sends none of them.
FORWARD_HEADERS = (b"cf-connecting-ip", b"x-forwarded-for", b"forwarded", b"x-real-ip")
PAGE_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
               "media-src 'self' blob:; connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'none'; "
               "frame-ancestors 'none'; form-action 'self'")


# Remote API requests carry short JSON; audio uses the WebSocket. Anything larger is refused.
REMOTE_BODY_BYTES = 1024 * 1024
# A chat message may carry four 2 MiB images, base64-encoded, so a signed-in turn gets more room.
TURN_BODY_BYTES = 12 * 1024 * 1024
TURN_PATH = re.compile(r"/sessions/[^/]+/turns")
SESSION_COOKIE = b"novex_session="


def client_address(scope, headers):
    """The address failures are counted against: the proxy-reported client, else the socket peer.

    The service listens on loopback, so forwarding headers come from the operator's own tunnel; cloudflared
    sets cf-connecting-ip and Cloudflare overwrites any value a client sends.
    """
    for name in (b"cf-connecting-ip", b"x-real-ip"):
        if headers.get(name):
            return headers[name].decode("latin-1").strip()[:64]
    forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    client = scope.get("client")
    return client[0] if client else "unknown"


class FailureLimiter:
    """Counts failed sign-ins per client address: a burst of ten, then one more try every six seconds.

    Only the failing client is slowed, so someone guessing tokens cannot lock the operator out.
    """

    def __init__(self, burst=10, refill_seconds=6.0, clock=monotonic, size=4096):
        self.burst, self.refill, self.clock, self.size = burst, refill_seconds, clock, size
        self.left = {}

    def _level(self, key, now):
        left, then = self.left.get(key, (self.burst, now))
        return min(self.burst, left + (now - then) / self.refill)

    def blocked(self, key):
        return self._level(key, self.clock()) < 1

    def failed(self, key):
        now = self.clock()
        if key not in self.left and len(self.left) >= self.size:
            # Forget clients that have fully recovered; if every slot is busy, drop the oldest entry.
            self.left = {k: v for k, v in self.left.items() if self._level(k, now) < self.burst}
            if len(self.left) >= self.size:
                self.left.pop(next(iter(self.left)))
        self.left[key] = (self._level(key, now) - 1, now)


def host_name(value):
    """The host name of a Host header, without its port; IPv6 brackets are removed."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else ""
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


class EdgeGuard:
    """ASGI middleware that decides what an internet request may reach before the API sees it.

    A request is remote when it names the public host or a proxy forwarded it. Remote requests are
    marked in ``scope["state"]["remote"]`` so turns they start never run actions unattended, and they
    cannot read the API docs. With ``restrict_hosts`` only loopback names and the public origin's host
    are served, which blocks DNS rebinding. Every HTTP response gets security headers; HTML pages also
    get a content security policy, and HTTPS responses get HSTS.
    """

    def __init__(self, app, public_host=None, restrict_hosts=False, limiter=None):
        self.app = app
        self.failures = limiter or FailureLimiter()
        self.public = public_host
        self.allowed = LOOPBACK_HOSTS | ({public_host} if public_host else set())
        self.restrict = restrict_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        host = host_name(headers.get(b"host", b"").decode("latin-1"))
        if self.restrict and host not in self.allowed:
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await self._plain(send, 421, b"Unknown host.")
        remote = (self.public is not None and host == self.public) or any(name in headers for name in FORWARD_HEADERS)
        scope.setdefault("state", {})["remote"] = remote
        path = scope.get("path", "")
        if remote and path in DOCS_PATHS:
            return await self._plain(send, 404, b"Not Found")
        client = client_address(scope, headers)
        if self.failures.blocked(client):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await self._plain(send, 429, b"Too many failed sign-in attempts. Wait a minute.",
                                     [(b"retry-after", b"60")])
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)
        secure = scope.get("scheme") == "https"
        # A 401 counts only when the request tried to sign in, so a signed-out page load is not a failure.
        attempted = (b"authorization" in headers or SESSION_COOKIE in headers.get(b"cookie", b"")
                     or path == "/auth/login")
        if remote:
            limit = (TURN_BODY_BYTES if attempted and scope.get("method") == "POST" and TURN_PATH.fullmatch(path)
                     else REMOTE_BODY_BYTES)
            try:
                declared = int(headers.get(b"content-length", b"0"))
            except ValueError:
                return await self._plain(send, 400, b"Invalid Content-Length.")
            if declared > limit:
                return await self._plain(send, 413, b"Request body too large.")
            receive = self._bounded(receive, limit)

        async def guarded(message):
            if message["type"] == "http.response.start":
                if message["status"] == 401 and attempted:
                    self.failures.failed(client)
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                         (b"referrer-policy", b"same-origin"),
                         (b"permissions-policy", b"camera=(), geolocation=(), microphone=(self)")]
                content_type = dict(message.get("headers", [])).get(b"content-type", b"")
                if content_type.startswith(b"text/html") and path not in DOCS_PATHS:
                    extra.append((b"content-security-policy", PAGE_POLICY.encode()))
                if secure:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                message = {**message, "headers": [*message.get("headers", []),
                                                  *((k, v) for k, v in extra if k not in present)]}
            await send(message)

        await self.app(scope, receive, guarded)

    @staticmethod
    def _bounded(receive, limit):
        """Stop reading a chunked body past the limit; the app then sees the client as disconnected."""
        seen = 0

        async def bounded():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    return {"type": "http.disconnect"}
            return message
        return bounded

    @staticmethod
    async def _plain(send, status, body, headers=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                                *headers]})
        await send({"type": "http.response.body", "body": body})
