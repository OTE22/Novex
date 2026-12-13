"""Run Novex or connect to its shared agent service."""
import argparse
import json
import os
import sys
from http.client import IncompleteRead
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from .local_launch import LOCAL_URL, client_settings, ensure_local_service, launch_root, open_in_browser, public_url, show_link


class NoRedirect(HTTPRedirectHandler):
    """Keep the bearer credential on the API origin configured by the operator."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parser():
    prog = "voice-agent" if Path(sys.argv[0]).stem.lower() == "voice-agent" else "novex"
    root = argparse.ArgumentParser(prog=prog, description=__doc__ + " Run without arguments to open the terminal.")
    sub = root.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="serve the local API and agent worker")
    serve.add_argument("--data", help="override the service data directory (default NOVEX_HOME/data)")
    serve.add_argument("--config", help="override the profile (default NOVEX_HOME/config.json)")
    migrate = sub.add_parser("migrate-home", help="preview or copy legacy checkout data into the Novex home")
    migrate.add_argument("checkout", type=Path)
    migrate.add_argument("--apply", action="store_true", help="copy verified data after stopping the service and worker")
    where = sub.add_parser("home", help="show the shared home and the private storage path for a project")
    where.add_argument("project", nargs="?", type=Path, default=Path.cwd())
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-access-log", action="store_true", help="omit routine HTTP requests from the service log")
    tui = sub.add_parser("tui", help="enter the interactive terminal")
    tui.add_argument("--session")
    tui.add_argument("--timezone", default="UTC")
    tui.add_argument("--no-share", action="store_true",
                     help="do not share the launch folder for read-only browsing in a new local session")
    resume = sub.add_parser("resume", help="open an existing session in the interactive terminal")
    resume.add_argument("session", help=f"session ID from {prog} list")
    web = sub.add_parser("web", help="open the web workspace already signed in (single-use link)")
    web.add_argument("session", nargs="?", help="session ID to open")
    web.add_argument("--print", action="store_true", help="print the two-minute sign-in link instead of opening it")
    web.add_argument("--qr", action="store_true", help="print the sign-in link as a QR code to scan with a phone")
    sub.add_parser("tools", help="discover authorized external tools")
    knowledge = sub.add_parser("knowledge", help="manage compiled knowledge for the current project")
    knowledge.add_argument("action", nargs="?", default="status", choices=(
        "status", "init", "ingest", "jobs", "cancel", "retry", "search", "inspect", "read", "related",
        "remember", "resolve", "gaps", "share", "delete", "convert", "rebuild-index", "rebuild", "explain"))
    knowledge.add_argument("arguments", nargs="*")
    knowledge.add_argument("--command-id")
    knowledge.set_defaults(timezone="UTC", timeout=120)
    skills = sub.add_parser("skills", help="list loaded skills; add, scan or remove skills in the Novex home")
    skills.add_argument("action", nargs="?", choices=["add", "scan", "remove", "path"],
                        help="add/scan: a folder or GitHub URL, checked with SkillSpector first; remove: a skill name")
    skills.add_argument("source", nargs="?")
    skills.add_argument("--accept-caution", action="store_true",
                        help="also install skills SkillSpector rates medium risk (21-50) after you read the findings")
    skills.add_argument("--replace", action="store_true", help="update a skill that is already installed")
    skills.add_argument("--project", action="store_true",
                        help="use this folder's .novex/skills instead of the Novex home (applies to this project only)")
    init = sub.add_parser("init", help="create the Novex home (~/.novex): token, profile, data folder and bundled skills")
    init.add_argument("--project", action="store_true",
                      help="instead, create this folder's .novex folder: skills/ and settings.json")
    models = sub.add_parser("models", help="list providers or discover models and published prices")
    models.add_argument("provider", nargs="?", default="")
    models.add_argument("--search", default="", help="filter a provider catalog by ID or display name")
    model = sub.add_parser("model", help="show or select the service-wide primary model")
    model.add_argument("selection", nargs="?", help="provider/model-id or configured model name")
    listing = sub.add_parser("list", aliases=["agents"], help="list your sessions")
    listing.add_argument("--archived", action="store_true")
    sub.add_parser("doctor", help="check service liveness and readiness")
    debug = sub.add_parser("debug", help="show the service configuration or model catalog")
    debug.add_argument("section", nargs="?", choices=["models"])
    features = sub.add_parser("features", help="show configured service features")
    features.add_argument("section", nargs="?", choices=["list"])
    mcp = sub.add_parser("mcp", help="show discovered MCP tools, servers and grants")
    mcp.add_argument("operation", nargs="?", choices=["list", "get"])
    mcp.add_argument("server", nargs="?")
    apply = sub.add_parser("apply", aliases=["a"], help="apply a unified Git patch from the latest session answer")
    apply.add_argument("session")
    apply.add_argument("--check", action="store_true", help="validate the patch without changing the checkout")
    help_cmd = sub.add_parser("help", help="show command help")
    help_cmd.add_argument("topic", nargs="?")
    completion = sub.add_parser("completion", help=f"print shell completion for {prog} command names")
    completion.add_argument("shell", choices=["powershell", "bash", "zsh", "fish"])
    execute = sub.add_parser("exec", aliases=["e"], help="run a prompt in a new session and wait for its outcome")
    execute.add_argument("prompt")
    execute.add_argument("arguments", nargs="*", help="exec resume|fork ID PROMPT, or exec review [PATH]")
    execute.add_argument("--revision", type=int, help="observed source revision for exec resume or fork")
    review = sub.add_parser("review", help="review a local Git diff in a fresh session")
    review.add_argument("path", nargs="?", default="")
    sandbox = sub.add_parser("sandbox", help="propose a Python file to an approved MCP sandbox worker")
    sandbox.add_argument("server", help="configured MCP server name")
    sandbox.add_argument("file", type=Path)
    for cmd in (execute, review, sandbox):
        cmd.add_argument("--command-id", help="stable retry key for this run")
        cmd.add_argument("--timezone", default="UTC")
        cmd.add_argument("--timeout", type=float, default=120)
    for name in ("fork", "archive", "unarchive", "delete"):
        cmd = sub.add_parser(name, help=f"{name} an idle session")
        cmd.add_argument("session")
        cmd.add_argument("--revision", type=int, required=True)
        cmd.add_argument("--command-id")
        if name == "delete":
            cmd.add_argument("--confirm-id", required=True, help="repeat the exact session ID to confirm erasure")
    start = sub.add_parser("start", help="open an agent session")
    start.add_argument("--timezone", default="UTC")
    start.add_argument("--command-id")
    for name in ("show", "turn", "approve", "skip", "cancel", "reconcile", "end", "compact", "events"):
        cmd = sub.add_parser(name, aliases=["queue"] if name == "turn" else [])
        cmd.add_argument("session")
        if name == "events":
            cmd.add_argument("--after", type=int, default=0)
        if name == "turn":
            cmd.add_argument("text")
        if name in {"turn", "approve", "skip", "cancel", "reconcile", "end", "compact"}:
            cmd.add_argument("--revision", type=int, required=True)
            cmd.add_argument("--command-id")
    return root


def read_response(request, retryable):
    """Repeat an interrupted command once with the identical serialized payload and key."""
    for attempt in range(2):
        try:
            with build_opener(NoRedirect()).open(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as exc:
            if attempt or not retryable or exc.code not in {502, 503, 504}:
                raise
            exc.close()
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, json.JSONDecodeError):
            if attempt or not retryable:
                raise
        sleep(0.2)


def client_request(args):
    name = {"queue": "turn", "agents": "list", "mcp": "tools"}.get(args.command, args.command)
    path = "/sessions"
    body = None
    if name in {"tools", "skills"}:
        path = "/" + name
    elif name in {"debug", "features"}:
        path = "/configuration"
    elif name == "list" and args.archived:
        path += "?archived=true"
    elif name == "start":
        body = {"timezone": args.timezone}
    elif name != "list":
        path += "/" + quote(args.session, safe="")
        if name == "events":
            path += f"/events?after={args.after}"
        elif name in {"fork", "archive", "unarchive", "delete"}:
            if name == "delete" and args.confirm_id != args.session:
                raise RuntimeError("--confirm-id must match the session ID.")
            path += "/manage"
            body = {"action": name, "revision": args.revision}
        elif name == "turn":
            path += "/turns"
            body = {"text": args.text, "revision": args.revision}
        elif name in {"end", "compact"}:
            path += "/" + name
            body = {"revision": args.revision}
        elif name in {"approve", "skip", "cancel", "reconcile"}:
            path += "/decisions"
            body = {"action": name, "revision": args.revision}
    if body is not None:
        body["command_id"] = args.command_id or uuid4().hex
    return path, body


def execute_prompt(request, args):
    """Submit once and follow the original turn until completion, approval or timeout."""
    from .workspace import working_diff
    if not 0 < args.timeout <= 86400:
        raise RuntimeError("Choose a timeout between zero and 86400 seconds.")
    operation = args.command
    source_path = None
    scope = getattr(args, "path", "")
    if operation == "knowledge":
        prompt = " ".join(["/knowledge", args.action, *args.arguments])
    elif operation in {"exec", "e"} and args.prompt in {"resume", "fork"} and args.arguments:
        if len(args.arguments) != 2 or args.revision is None:
            raise ValueError("Use exec resume|fork ID PROMPT --revision N.")
        operation = args.prompt
        source_path = "/sessions/" + quote(args.arguments[0], safe="")
        prompt = args.arguments[1]
    elif operation in {"exec", "e"} and args.prompt == "review":
        if len(args.arguments) > 1:
            raise ValueError("Use exec review [PATH].")
        operation = "review"
        scope = args.arguments[0] if args.arguments else ""
    elif operation in {"exec", "e"}:
        prompt = " ".join([args.prompt, *args.arguments])
    if operation == "review":
        diff = working_diff(Path.cwd(), scope)
        if not diff:
            raise RuntimeError("No working-tree changes.")
        prompt = "Review this Git diff and report issues:\n" + diff
    elif args.command == "sandbox":
        tool = args.server + "__run_python"
        grants = {t["name"]: t["policy"] for t in request("/tools")}
        if grants.get(tool) != "confirm":
            raise RuntimeError("Configure the worker's run_python tool with a confirm grant.")
        with args.file.open("rb") as source:
            encoded = source.read(8001)
        if len(encoded) > 8000:
            raise ValueError("Sandbox source exceeds 8000 bytes.")
        prompt = "/tool " + tool + " " + json.dumps({"source": encoded.decode("utf-8-sig")}, ensure_ascii=False)
    if not prompt.strip() or len(prompt) > 2000:
        raise RuntimeError("The prompt or selected diff must fit in a 2000-character turn.")
    run_key = args.command_id or uuid4().hex
    key = sha256(run_key.encode()).hexdigest()
    try:
        if operation == "resume":
            path, revision = source_path, args.revision
        else:
            if operation == "fork":
                session = request(source_path + "/manage", {"action": "fork", "revision": args.revision, "command_id": "exec-start-" + key})
            else:
                session = request("/sessions", {"command_id": "exec-start-" + key, "timezone": args.timezone})
            path, revision = "/sessions/" + session["id"], session["revision"]
        if operation == "knowledge":
            shared = request(path + "/turns", {"command_id": "exec-scope-" + key, "revision": revision,
                                               "text": "/repo " + str(Path.cwd())})
            revision = shared["revision"]
        state = request(path + "/turns", {"command_id": "exec-turn-" + key, "revision": revision, "text": prompt})
    except RuntimeError as exc:
        raise RuntimeError(f"{str(exc).split(' Retry with --command-id')[0]} Run key: {run_key}") from exc
    deadline = monotonic() + args.timeout
    active = {"queued", "approved", "executing"}
    while state["status"] in active:
        if monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {path}. Retry with --command-id {run_key}.")
        try:
            events = request(path + f"/events?after={state['sequence']}")
        except RuntimeError as exc:
            raise RuntimeError(f"{exc} Retry with --command-id {run_key}.") from exc
        if not events:
            sleep(0.2)
        for event in events:
            if event["kind"] == "turn_submitted":
                raise RuntimeError(f"A later turn superseded this run in {path}.")
            state = event["state"]
            if state["status"] not in active:
                break
    if "learning_result" in state and state["learning_result"]["revision"] == state["revision"]:
        from .feedback import format_result
        print(format_result(state["learning_result"]))
        return
    if operation == "knowledge":
        from .render import wiki_display
        from .terminal import terminal_text
        if state["status"] == "awaiting_approval":
            print(json.dumps(state["pending"], indent=2))
            print("Review and decide with novex resume " + state["id"])
        else:
            print(terminal_text(wiki_display(state)))
    else:
        print(json.dumps(state, ensure_ascii=True, indent=2))
    if state["status"] != "done":
        raise SystemExit(2 if state["status"] == "awaiting_approval" else 1)


def main(argv=None):
    root = parser()
    arguments = sys.argv[1:] if argv is None else argv
    args = root.parse_args(arguments or ["tui"])
    if args.command == "help":
        if args.topic:
            root.parse_args([args.topic, "--help"])
        root.print_help()
        return
    if args.command == "completion":
        names = next(action.choices for action in root._actions if isinstance(action, argparse._SubParsersAction))
        words = " ".join(names)
        if args.shell == "bash":
            print(f"complete -W '{words}' {root.prog}")
        elif args.shell == "zsh":
            print(f"#compdef {root.prog}\n_arguments '1:command:({words})'")
        elif args.shell == "fish":
            print(f"complete -c {root.prog} -n '__fish_use_subcommand' -a '{words}'")
        else:
            print(f"Register-ArgumentCompleter -Native -CommandName {root.prog} -ScriptBlock {{ param($wordToComplete) "
                  f"'{words}'.Split(' ') | Where-Object {{ $_.StartsWith($wordToComplete) }} }}")
        return
    if args.command == "home":
        from voice_agent.home import novex_home, project_home
        print(f"Novex home: {novex_home()}\nProject storage: {project_home(args.project)}")
        return
    if args.command == "migrate-home":
        from voice_agent.infrastructure.home_migration import migrate_home
        try:
            print(json.dumps(migrate_home(args.checkout, apply=args.apply), indent=2))
        except (ValueError, RuntimeError, OSError) as exc:
            sys.exit(f"Migration stopped: {exc}")
        return
    if args.command == "init" and args.project:
        from .setup import init_project
        folder, created = init_project(Path.cwd())
        print(f"Project folder: {folder}")
        print("Created: " + ", ".join(created) if created else "Everything was already in place.")
        print("Add skills with: novex skills add SOURCE --project. They apply to chats that share this folder.")
        return
    if args.command == "init":
        from .setup import init_home
        home, created = init_home()
        print(f"Novex home: {home}")
        print("Created: " + ", ".join(created) if created else "Everything was already in place.")
        print(f"Add your model provider's API key to {home / '.env'}, then run: novex web")
        return
    if args.command == "skills" and (args.action or args.project):
        from .setup import skills_command
        raise SystemExit(skills_command(args))
    checkout = launch_root()
    base, token = client_settings(checkout)
    if args.command == "serve":
        from voice_agent.home import service_environment
        token = service_environment(checkout).get("VOICE_AGENT_TOKEN")
    if not token:
        sys.exit("Run `novex init` once, or set VOICE_AGENT_TOKEN to a random credential shared by server and client.")
    if args.command == "serve":
        import uvicorn
        from voice_agent.main import create_service

        app = create_service(args.data, args.config)
        # A tunnel such as cloudflared connects from loopback; trust only its forwarded scheme and client address.
        uvicorn.run(app, host=args.host, port=args.port, ws_max_size=65536, ws_max_queue=8,
                    access_log=not args.no_access_log, proxy_headers=True, forwarded_allow_ips="127.0.0.1")
        return
    url = urlsplit(base)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}):
        sys.exit("Use HTTPS for a remote server or HTTP on loopback.")
    def request_json(path, body=None, *, method=None):
        payload = json.dumps(body).encode() if body is not None else None
        request = Request(base + path, data=payload, method=method, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            return read_response(request, bool(body and body.get("command_id") and path.startswith("/sessions")))
        except HTTPError as exc:
            if path.startswith("/configuration/providers/") and path.endswith("/key"):
                if exc.code == 404:
                    raise RuntimeError("Provider key setup is unavailable. Restart the updated Novex service and reopen /models.") from None
                raise RuntimeError(f"HTTP {exc.code}: Could not save the API key. Check your operator access and key format.") from None
            raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')}") from exc
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, json.JSONDecodeError) as exc:
            hint = f" Retry with --command-id {body['command_id']}." if body and "command_id" in body else ""
            raise RuntimeError(f"Service unavailable: {exc}.{hint}") from exc

    request_json.base = base
    try:
        # With VOICE_AGENT_PUBLIC_URL, sign-in links open on the operator's domain instead of loopback.
        request_json.public = public_url(checkout) if base == LOCAL_URL else None
        if args.command == "web":
            if base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            url, opened = open_in_browser(request_json, base, args.session, not (args.print or args.qr),
                                          request_json.public)
            print(show_link(url, opened, request_json.public, args.qr))
        elif args.command in {"tui", "resume"}:
            from voice_agent.presentation.cli.terminal import run_terminal
            if not arguments and base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            # Like a coding assistant, a new local session starts with the launch folder shared read-only.
            # The service resolves the path on its own computer, so only a loopback service receives it.
            share = (Path.cwd() if args.command == "tui" and base == LOCAL_URL
                     and not getattr(args, "no_share", False) else None)
            run_terminal(request_json, args.session, getattr(args, "timezone", "UTC"), share)
        elif args.command == "knowledge":
            if base != LOCAL_URL:
                raise RuntimeError("Use a local service for project knowledge.")
            if checkout:
                ensure_local_service(checkout)
            execute_prompt(request_json, args)
        elif args.command in {"exec", "e", "review", "sandbox"}:
            execute_prompt(request_json, args)
        elif args.command == "models":
            from .inspection import model_catalog_path
            print(json.dumps(request_json(model_catalog_path(args.provider, args.search)), indent=2))
        elif args.command == "model":
            profile = (request_json("/configuration/model", {"model": args.selection})
                       if args.selection else request_json("/configuration"))
            print(json.dumps({"model": profile.get("model"), "fallbacks": profile.get("fallbacks", [])}, indent=2))
        elif args.command == "doctor":
            report = {kind: request_json("/health/" + kind) for kind in ("live", "ready")}
            if request_json.public:
                from .public_checks import check_public
                report["public"] = {"origin": request_json.public, **check_public(request_json.public)}
            print(json.dumps(report, indent=2))
            if request_json.public and not all(item["ok"] for key, item in report["public"].items() if key != "origin"):
                raise SystemExit(1)
        elif args.command in {"apply", "a"}:
            from .workspace import apply_response
            apply_response(Path.cwd(), request_json("/sessions/" + quote(args.session, safe="")), args.check)
            print("Patch checks passed." if args.check else "Patch applied.")
        elif args.command == "mcp" and args.operation:
            servers = request_json("/configuration").get("servers", [])
            if args.operation == "get":
                if args.server not in servers:
                    raise ValueError("Choose a configured server from mcp list.")
                print(json.dumps([t for t in request_json("/tools") if t["name"].startswith(args.server + "__")], indent=2))
            elif args.server:
                raise ValueError("Use mcp list or mcp get NAME.")
            else:
                print(json.dumps(servers, indent=2))
        elif args.command == "debug" and args.section == "models":
            profile = request_json("/configuration")
            print(json.dumps({"primary": profile.get("model"), "fallbacks": profile.get("fallbacks", [])}, indent=2))
        else:
            print(json.dumps(request_json(*client_request(args)), ensure_ascii=True, indent=2))
    except (RuntimeError, ValueError, OSError, SubprocessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
