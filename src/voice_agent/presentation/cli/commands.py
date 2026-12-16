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
    from .cli_guide import COMMAND_ID, INTRO, REVISION, SESSION, TIMEOUT, TIMEZONE, Formatter, details, overview
    prog = "voice-agent" if Path(sys.argv[0]).stem.lower() == "voice-agent" else "novex"
    root = argparse.ArgumentParser(prog=prog, description=INTRO.format(prog=prog), epilog=overview(prog),
                                   formatter_class=Formatter)
    sub = root.add_subparsers(dest="command", required=True, metavar="COMMAND",
                              title="commands", help=f"one of the commands below; `{prog} help COMMAND` explains it")

    def command(name):
        # No help= keeps argparse's flat list out; the grouped overview in the epilog replaces it.
        return sub.add_parser(name, **details(name, prog))

    session_help, revision_help = SESSION.format(prog=prog), REVISION.format(prog=prog)
    serve = command("serve")
    serve.add_argument("--data", help="override the service data directory (default NOVEX_HOME/data)")
    serve.add_argument("--config", help="override the profile (default NOVEX_HOME/config.json)")
    serve.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1, this computer only)")
    serve.add_argument("--port", type=int, default=8765, help="port to listen on (default 8765)")
    serve.add_argument("--no-access-log", action="store_true", help="omit routine HTTP requests from the service log")
    migrate = command("migrate-home")
    migrate.add_argument("checkout", type=Path, metavar="CHECKOUT", help="folder of the old Novex checkout to copy from")
    migrate.add_argument("--apply", action="store_true", help="copy verified data after stopping the service and worker")
    where = command("home")
    where.add_argument("project", nargs="?", type=Path, default=Path.cwd(), metavar="PROJECT",
                       help="project folder to look up (default: the current folder)")
    tui = command("tui")
    tui.add_argument("--timezone", default="UTC", help=TIMEZONE)
    tui.add_argument("--no-share", action="store_true",
                     help="do not share the launch folder for read-only browsing in a new local session")
    tui.add_argument("--demo", action="store_true",
                     help="preview the interface with a scripted task; needs no service, model or network")
    tui.add_argument("--fast", action="store_true", help="with --demo, play without delays or prompts")
    tui.add_argument("--theme", choices=("dark", "light", "plain"), help="with --demo, the color theme to preview")
    config_cmd = command("config")
    config_cmd.add_argument("operation", nargs="?", default="explain", choices=("explain",), metavar="OPERATION",
                            help="explain (default): each setting, its value and the file it came from")
    config_cmd.add_argument("--config", help="profile file (default NOVEX_HOME/config.json)")
    trust_cmd = command("trust")
    trust_cmd.add_argument("folder", nargs="?", default=".", metavar="FOLDER", help="project folder (default: here)")
    trust_cmd.add_argument("--remove", action="store_true", help="stop trusting the folder")
    rules_cmd = command("rules")
    rules_cmd.add_argument("operation", choices=("check",), metavar="OPERATION",
                           help="check: show how the call would be decided, without running it")
    rules_cmd.add_argument("tool", metavar="TOOL", help="tool name, e.g. repo__shell")
    rules_cmd.add_argument("arguments", nargs="?", default="{}", metavar="JSON", help="the call's arguments")
    rules_cmd.add_argument("--mode", default="manual", choices=("manual", "accept-edits", "auto", "plan"),
                           help="the session's permission mode (default manual)")
    rules_cmd.add_argument("--folder", help="shared folder whose .novex/settings.json applies (default: here)")
    rules_cmd.add_argument("--config", help="profile file (default NOVEX_HOME/config.json)")
    rules_cmd.add_argument("--hooks", action="store_true", help="also run the configured tool.before hooks")
    command("app-server")
    protocol_cmd = command("protocol")
    protocol_cmd.add_argument("operation", choices=("schema",), metavar="OPERATION",
                              help="schema: write novex-protocol.schema.json")
    protocol_cmd.add_argument("--out", default=".", help="folder to write the schema to")
    acp = command("acp")
    acp.add_argument("--timezone", default="UTC", help=TIMEZONE)
    resume = command("resume")
    resume.add_argument("session", metavar="SESSION", help=session_help)
    web = command("web")
    web.add_argument("session", nargs="?", metavar="SESSION", help="session ID to open (default: the session list)")
    web.add_argument("--print", action="store_true", help="print the five-minute sign-in link instead of opening it")
    web.add_argument("--qr", action="store_true", help="print the sign-in link as a QR code to scan with a phone")
    command("tools")
    knowledge = command("knowledge")
    knowledge.add_argument("action", nargs="?", default="status", metavar="ACTION", choices=(
        "status", "init", "ingest", "jobs", "cancel", "retry", "search", "inspect", "read", "related",
        "remember", "resolve", "gaps", "share", "delete", "convert", "rebuild-index", "rebuild", "explain"),
        help="what to do (default status); the list is in the description above")
    knowledge.add_argument("arguments", nargs="*", metavar="ARGUMENT",
                           help="the action's input: a path for ingest, words for search, a note ID for read")
    knowledge.add_argument("--command-id", help=COMMAND_ID)
    knowledge.set_defaults(timezone="UTC", timeout=120)
    skills = command("skills")
    skills.add_argument("action", nargs="?", choices=["add", "scan", "remove", "path"],
                        help="add/scan: install or only check a skill; remove: uninstall; path: show the skills folder")
    skills.add_argument("source", nargs="?", metavar="SOURCE",
                        help="for add/scan: a local folder or GitHub URL; for remove: the skill name")
    skills.add_argument("--accept-caution", action="store_true",
                        help="also install skills SkillSpector rates medium risk (21-50) after you read the findings")
    skills.add_argument("--replace", action="store_true", help="update a skill that is already installed")
    skills.add_argument("--project", action="store_true",
                        help="use this folder's .novex/skills instead of the Novex home (applies to this project only)")
    init = command("init")
    init.add_argument("--project", action="store_true",
                      help="instead, create this folder's .novex folder: skills/ and settings.json")
    models = command("models")
    models.add_argument("provider", nargs="?", default="", metavar="PROVIDER",
                        help="provider name from the plain `models` list, e.g. openrouter or nvidia")
    models.add_argument("--search", default="", help="filter a provider catalog by ID or display name")
    model = command("model")
    model.add_argument("selection", nargs="?", metavar="SELECTION",
                       help="PROVIDER/MODEL-ID (from `models PROVIDER`) or a configured model name")
    listing = command("list")
    listing.add_argument("--archived", action="store_true", help="list archived sessions instead")
    command("doctor")
    debug = command("debug")
    debug.add_argument("section", nargs="?", choices=["models"], help="models: print only the model chain")
    mcp = command("mcp")
    mcp.add_argument("operation", nargs="?", metavar="OPERATION", choices=["list", "tools", "add", "allow", "test", "remove"],
                     help="what to do (default list); see the description above")
    mcp.add_argument("server", nargs="?", metavar="NAME",
                     help="your short label for the server, e.g. github; its tools become NAME__tool")
    mcp.add_argument("url", nargs="?", metavar="URL", help="with add: the server's Streamable HTTP URL")
    mcp.add_argument("--allow", help="tools to allow, separated by commas, or all (default: you are asked)")
    mcp.add_argument("--read", help="allowed tools that run without asking (for tools that only read)")
    mcp.add_argument("--confirm", help="allowed tools that ask for your approval each time")
    mcp.add_argument("--token-env", metavar="VARIABLE",
                     help="read the token from this environment variable on the service instead of saving it")
    mcp.add_argument("--token-stdin", action="store_true", help="read the token from standard input (for scripts)")
    mcp.add_argument("--no-token", action="store_true", help="the server needs no token")
    cases = command("cases")
    cases.add_argument("operation", nargs="?", default="list", choices=["list", "run", "remove"],
                       help="list (default), run or remove")
    cases.add_argument("case", nargs="?", metavar="ID", help="with remove: the case ID from `cases list`")
    apply = command("apply")
    apply.add_argument("session", metavar="SESSION", help=session_help)
    apply.add_argument("--check", action="store_true", help="validate the patch without changing the checkout")
    help_cmd = command("help")
    help_cmd.add_argument("topic", nargs="?", metavar="COMMAND", help="the command to explain")
    completion = command("completion")
    completion.add_argument("shell", choices=["powershell", "bash", "zsh", "fish"], help="your shell")
    execute = command("exec")
    execute.add_argument("prompt", metavar="PROMPT", help="what to ask, in quotes; or resume, fork or review (see the forms above)")
    execute.add_argument("arguments", nargs="*", metavar="ARGUMENT",
                         help="for resume/fork: SESSION and PROMPT; for review: an optional PATH")
    execute.add_argument("--revision", type=int, help="with resume or fork: " + revision_help)
    review = command("review")
    review.add_argument("path", nargs="?", default="", metavar="PATH", help="review only this file or folder (default: everything)")
    sandbox = command("sandbox")
    sandbox.add_argument("server", metavar="SERVER", help="configured MCP server name that offers run_python")
    sandbox.add_argument("file", type=Path, metavar="FILE", help="the Python file to run")
    for cmd in (execute, review, sandbox):
        cmd.add_argument("--command-id", help=COMMAND_ID)
        cmd.add_argument("--timezone", default="UTC", help=TIMEZONE)
        cmd.add_argument("--timeout", type=float, default=120, help=TIMEOUT)
    for name in ("fork", "archive", "unarchive", "delete"):
        cmd = command(name)
        cmd.add_argument("session", metavar="SESSION", help=session_help)
        cmd.add_argument("--revision", type=int, required=True, help=revision_help)
        cmd.add_argument("--command-id", help=COMMAND_ID)
        if name == "delete":
            cmd.add_argument("--confirm-id", required=True, help="repeat the exact session ID to confirm erasure")
    start = command("start")
    start.add_argument("--timezone", default="UTC", help=TIMEZONE)
    start.add_argument("--command-id", help=COMMAND_ID)
    for name in ("show", "turn", "approve", "skip", "cancel", "reconcile", "end", "compact", "events"):
        cmd = command(name)
        cmd.add_argument("session", metavar="SESSION", help=session_help)
        if name == "events":
            cmd.add_argument("--after", type=int, default=0,
                             help="only events after this number (default 0, all events)")
        if name == "turn":
            cmd.add_argument("text", metavar="TEXT", help="your message, in quotes")
        if name in {"turn", "approve", "skip", "cancel", "reconcile", "end", "compact"}:
            cmd.add_argument("--revision", type=int, required=True, help=revision_help)
            cmd.add_argument("--command-id", help=COMMAND_ID)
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
    name = args.command
    path = "/sessions"
    body = None
    if name in {"tools", "skills"}:
        path = "/" + name
    elif name == "debug":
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
    elif operation == "exec" and args.prompt in {"resume", "fork"} and args.arguments:
        if len(args.arguments) != 2 or args.revision is None:
            raise ValueError("Use exec resume|fork ID PROMPT --revision N.")
        operation = args.prompt
        source_path = "/sessions/" + quote(args.arguments[0], safe="")
        prompt = args.arguments[1]
    elif operation == "exec" and args.prompt == "review":
        if len(args.arguments) > 1:
            raise ValueError("Use exec review [PATH].")
        operation = "review"
        scope = args.arguments[0] if args.arguments else ""
    elif operation == "exec":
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
    from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS
    if not prompt.strip() or len(prompt) > MAX_TURN_CHARACTERS:
        raise RuntimeError(f"The prompt or selected diff must fit in a {MAX_TURN_CHARACTERS}-character turn.")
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


# Each command has one name. A former second name points to it instead of running the same action.
def service_client(base, token):
    """A JSON client for the Novex service that keeps the bearer token on its origin and retries safely."""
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

    return request_json


RENAMED = {"agents": "list", "a": "apply", "e": "exec", "queue": "turn", "features": "debug"}


def main(argv=None):
    root = parser()
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] in RENAMED:
        sys.exit(f"novex {arguments[0]} is now novex {RENAMED[arguments[0]]}.")
    args = root.parse_args(arguments or ["tui"])
    if args.command == "tui" and args.demo:
        from voice_agent.presentation.cli.demo import run_demo
        from voice_agent.presentation.cli.preferences import settings
        sys.exit(run_demo(args.theme or settings("display").get("theme"), args.fast))
    if args.command == "help":
        topics = next(action.choices for action in root._actions if isinstance(action, argparse._SubParsersAction))
        topic = RENAMED.get(args.topic, args.topic)
        if topic and topic not in topics:
            sys.exit(f"Unknown command {args.topic}. Run `{root.prog} help` to see every command.")
        (topics[topic] if topic else root).print_help()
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
    if args.command in {"config", "trust", "rules", "protocol"}:
        from voice_agent.presentation.cli import policy
        try:
            if args.command == "config":
                print(policy.config_explain(args.config))
            elif args.command == "trust":
                print(policy.trust(args.folder, args.remove))
            elif args.command == "rules":
                print(policy.rules_check(args.tool, args.arguments, args.folder, args.mode, args.config, args.hooks))
            else:
                print(policy.protocol_schema(args.out))
        except (ValueError, OSError) as exc:
            sys.exit(str(exc))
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
    request_json = service_client(base, token)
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
            from voice_agent.presentation.protocol.client import ThreadFeed, connect as open_protocol, release
            # Session changes arrive over the protocol WebSocket; the terminal polls if it cannot connect.
            feed = ThreadFeed(lambda: open_protocol(base, token, "novex-tui", release()))
            run_terminal(request_json, getattr(args, "session", None), getattr(args, "timezone", "UTC"), share,
                         feed=feed)
        elif args.command == "app-server":
            from voice_agent.presentation.cli.policy import app_server
            if base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            app_server(request_json)
        elif args.command == "acp":
            from voice_agent.presentation.acp.agent import run as run_acp
            if base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            # Only a service on this computer can be given the editor's folder or read files for diffs.
            from voice_agent.presentation.acp.agent import release
            from voice_agent.presentation.protocol.client import connect as open_protocol

            def connect():
                return open_protocol(base, token, "novex-acp", release())
            run_acp(connect, local=urlsplit(base).hostname in {"localhost", "127.0.0.1", "::1"},
                    timezone=args.timezone, upload=request_json)
        elif args.command == "knowledge":
            if base != LOCAL_URL:
                raise RuntimeError("Use a local service for project knowledge.")
            if checkout:
                ensure_local_service(checkout)
            execute_prompt(request_json, args)
        elif args.command in {"exec", "review", "sandbox"}:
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
        elif args.command == "apply":
            from .workspace import apply_response
            apply_response(Path.cwd(), request_json("/sessions/" + quote(args.session, safe="")), args.check)
            print("Patch checks passed." if args.check else "Patch applied.")
        elif args.command == "cases":
            from .inspection import run_cases_command
            if base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            run_cases_command(request_json, args.operation, args.case)
        elif args.command == "mcp":
            from .mcp_setup import run_mcp
            if base == LOCAL_URL and checkout:
                ensure_local_service(checkout)
            if args.url and args.operation != "add":
                raise ValueError("Only novex mcp add takes a URL.")
            run_mcp(request_json, args)
        elif args.command == "debug" and args.section == "models":
            profile = request_json("/configuration")
            print(json.dumps({"primary": profile.get("model"), "fallbacks": profile.get("fallbacks", [])}, indent=2))
        else:
            print(json.dumps(request_json(*client_request(args)), ensure_ascii=True, indent=2))
    except (RuntimeError, ValueError, OSError, SubprocessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
