"""Terminal client for the shared service and local server entry point."""
import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4


class NoRedirect(HTTPRedirectHandler):
    """Keep the bearer credential on the API origin configured by the operator."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parser():
    root = argparse.ArgumentParser(prog="voice-agent", description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="serve the local API and agent worker")
    serve.add_argument("--data", default=".voice-agent")
    serve.add_argument("--config", default=os.environ.get("VOICE_AGENT_CONFIG"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    tui = sub.add_parser("tui", help="enter the interactive terminal")
    tui.add_argument("--session")
    tui.add_argument("--timezone", default="UTC")
    sub.add_parser("tools", help="discover authorized external tools")
    sub.add_parser("list", help="list your sessions")
    start = sub.add_parser("start", help="open an agent session")
    start.add_argument("--timezone", default="UTC")
    start.add_argument("--command-id")
    for name in ("show", "turn", "approve", "cancel", "end", "events"):
        cmd = sub.add_parser(name)
        cmd.add_argument("session")
        if name == "events":
            cmd.add_argument("--after", type=int, default=0)
        if name == "turn":
            cmd.add_argument("text")
        if name in {"turn", "approve", "cancel", "end"}:
            cmd.add_argument("--revision", type=int, required=True)
            cmd.add_argument("--command-id")
    return root


def client_request(args):
    name = args.command
    path = "/sessions"
    body = None
    if name == "tools":
        path = "/tools"
    elif name == "start":
        body = {"timezone": args.timezone}
    elif name != "list":
        path += "/" + quote(args.session, safe="")
        if name == "events":
            path += f"/events?after={args.after}"
        elif name == "turn":
            path += "/turns"
            body = {"text": args.text, "revision": args.revision}
        elif name == "end":
            path += "/end"
            body = {"revision": args.revision}
        elif name in {"approve", "cancel"}:
            path += "/decisions"
            body = {"action": name, "revision": args.revision}
    if body is not None:
        body["command_id"] = args.command_id or uuid4().hex
    return path, body


def main(argv=None):
    args = parser().parse_args(argv)
    token = os.environ.get("VOICE_AGENT_TOKEN", "")
    if not token:
        sys.exit("Set VOICE_AGENT_TOKEN to a random credential shared by server and client.")
    if args.command == "serve":
        import uvicorn
        from voice_agent.main import create_service

        app = create_service(args.data, args.config)
        uvicorn.run(app, host=args.host, port=args.port, ws_max_size=65536, ws_max_queue=8)
        return
    base = os.environ.get("VOICE_AGENT_URL", "http://127.0.0.1:8765").rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}):
        sys.exit("Use HTTPS for a remote server or HTTP on loopback.")
    def request_json(path, body=None):
        payload = json.dumps(body).encode() if body is not None else None
        request = Request(base + path, data=payload, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with build_opener(NoRedirect()).open(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')}") from exc
        except (URLError, TimeoutError) as exc:
            hint = f" Retry with --command-id {body['command_id']}." if body else ""
            raise RuntimeError(f"Service unavailable: {exc}.{hint}") from exc

    try:
        if args.command == "tui":
            from voice_agent.presentation.cli.terminal import run_terminal
            run_terminal(request_json, args.session, args.timezone)
        else:
            print(json.dumps(request_json(*client_request(args)), ensure_ascii=True, indent=2))
    except RuntimeError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
