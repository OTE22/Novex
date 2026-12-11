"""The service's internet edge: accepted hosts, remote-request marking, hidden API docs and security headers."""
from voice_agent.config import LOOPBACK_HOSTS

DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
# Proxies such as cloudflared add these; a local client normally sends none of them.
FORWARD_HEADERS = (b"cf-connecting-ip", b"x-forwarded-for", b"forwarded", b"x-real-ip")
PAGE_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
               "media-src 'self' blob:; connect-src 'self'; font-src 'self' data:; object-src 'none'; base-uri 'none'; "
               "frame-ancestors 'none'; form-action 'self'")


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

    def __init__(self, app, public_host=None, restrict_hosts=False):
        self.app = app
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
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)
        secure = scope.get("scheme") == "https"

        async def guarded(message):
            if message["type"] == "http.response.start":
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
    async def _plain(send, status, body):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
