"""Check, from outside, what the operator's public address exposes."""
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _Stop(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _probe(url):
    """Return (status, redirect host or None) for an unauthenticated GET, never following redirects."""
    request = Request(url, headers={"User-Agent": "novex-doctor"})
    try:
        with build_opener(_Stop()).open(request, timeout=15) as response:
            return response.status, None
    except HTTPError as exc:
        location = exc.headers.get("Location") or ""
        return exc.code, (urlsplit(location).hostname or "") if exc.code in {301, 302, 303, 307, 308} else None
    except (URLError, TimeoutError, OSError) as exc:
        return None, str(getattr(exc, "reason", exc))


def check_public(origin):
    """Report reachability, the Access gate, hidden API docs, the API's own sign-in and the webhook path.

    Each entry is {"ok": bool, "detail": str}. An access gate in front of the site is fine for pages
    and the API, but the webhook paths must reach Novex, which verifies the platform's signature itself.
    """
    def gate(status, host):
        return status in {301, 302, 303, 307, 308} and host and host.endswith("cloudflareaccess.com")

    report = {}
    status, extra = _probe(origin + "/health/live")
    gated = gate(status, extra)
    report["reachable"] = ({"ok": True, "detail": "Cloudflare Access asks for a login first."} if gated else
                           {"ok": status == 200, "detail": "The service answers." if status == 200 else
                            f"No answer from the service (status {status}, {extra or 'no detail'}). Check the tunnel."})
    status, extra = _probe(origin + "/openapi.json")
    report["api_docs_hidden"] = {"ok": status == 404 or gate(status, extra),
                                 "detail": "API docs are not served publicly." if status == 404 or gate(status, extra)
                                 else f"API docs answered with {status}. Restart the updated service."}
    status, extra = _probe(origin + "/sessions")
    report["api_requires_sign_in"] = {"ok": status == 401 or gate(status, extra),
                                      "detail": "The API refuses requests without a token." if status == 401 or gate(status, extra)
                                      else f"The API answered {status} without a token."}
    status, extra = _probe(origin + "/hooks/whatsapp?hub.mode=subscribe&hub.verify_token=novex-doctor-probe&hub.challenge=1")
    if gate(status, extra):
        report["webhook"] = {"ok": False, "detail": "Cloudflare Access blocks /hooks/whatsapp. Add a Bypass "
                             "application for /hooks/whatsapp and /hooks/telegram."}
    elif status == 403:
        report["webhook"] = {"ok": True, "detail": "The webhook reaches Novex and refuses a wrong verify token."}
    elif status == 404:
        report["webhook"] = {"ok": True, "detail": "No WhatsApp channel is configured, so the path is closed."}
    else:
        report["webhook"] = {"ok": False, "detail": f"Unexpected answer from the webhook path ({status}, {extra or 'no detail'})."}
    return report
