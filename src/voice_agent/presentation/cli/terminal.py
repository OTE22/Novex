"""Interactive terminal client with cross-channel updates and revision-bound commands."""
import json
import sys
from subprocess import SubprocessError
from threading import Event, Lock, Thread
from uuid import uuid4

from prompt_toolkit.patch_stdout import patch_stdout
from voice_agent import DEFAULT_AGENT_NAME

from .inspection import HELP as INSPECTION_HELP, inspect_command
from .editor import editor_command, make_editor
from .model_picker import select_model
from .preferences import settings
from .sandbox_jobs import job_turn, recorded_jobs
from .workspace import TerminalWorkspace, working_diff


DEFERRED = {
    "/ide": "Requires a connected editor context provider.",
    "/setup-default-sandbox": "Configures the Codex Windows sandbox.",
    "/plugins": "Requires the Codex plugin registry.",
    "/hooks": "Requires a trusted lifecycle-hook runtime.",
    "/import": "Requires a supported external project and history importer.",
    "/logout": "Codex manages its own account credentials. This client uses VOICE_AGENT_TOKEN.",
    "/fast": "Requires a provider service-tier catalog.",
    "/daybreak": "Requires an eligible Codex account.",
    "/app": "Requires the Codex desktop session protocol.",
}


COMMANDS = {
    "/help [codex]": "List terminal commands. Add codex to include deferred integrations.",
    "/new, /clear": "Start a fresh session. The previous session stays available.",
    "/sessions": "List your sessions.",
    "/resume [ID]": "List your sessions or switch to one by ID.",
    "/status": "Show the session status and any pending action.",
    "/history": "Show the recorded conversation and tool calls.",
    "/usage, /stats": "Show session turns, context size and usage reported for the main agent.",
    "/model [NAME]": "Show the primary model or select provider/model-id. Browse with /models.",
    "/agents [ID]": "List or switch between conversations served by this agent.",
    "/rename NAME": "Rename an idle session.",
    "/archive, /unarchive": "Hide or restore an idle session. Use /sessions archived to list it.",
    "/delete": "Permanently erase this idle session after confirming its ID.",
    "/fork, /side, /btw": "Branch the current transcript and switch to the new session.",
    "/plan [PROMPT | on | off]": "Plan with tools disabled, or restore normal execution.",
    "/goal [TEXT | pause | resume | clear]": "Inspect or change the persistent session objective.",
    "/permissions [configured | read-only]": "Inspect or restrict this session's tool grants.",
    "/raw": "Toggle plain answer output for this terminal.",
    "/presets [save NAME TEXT | run NAME | remove NAME]": "Manage client-local prompt presets.",
    "/theme [plain | light | dark]": "Choose the terminal status color.",
    "/statusline [FIELDS]": "Select status, revision and session fields, separated by spaces.",
    "/title TEXT": "Set the local terminal window title.",
    "/tui [inline | fullscreen]": "Use normal or alternate-screen output on the next interactive launch.",
    "/vim [on | off], /keymap": "Use Vim editing or bind keyboard shortcuts.",
    "/pets, /pet [cat | dog | off]": "Choose a terminal companion for the session status line.",
    "/ps [JOB_ID]": "List session sandbox job IDs or query one through MCP.",
    "/stop JOB_ID, /clean JOB_ID": "Propose cancellation of a recorded job for approval.",
    **INSPECTION_HELP,
    "/tools": "List available tools and their approval policies.",
    "/tool NAME [JSON]": "Submit an explicit tool call through the harness.",
    "/skills": "List loaded skills.",
    "/compact": "Compact completed exchanges for future prompts.",
    "/approve": "Approve the proposal at the observed revision.",
    "/cancel": "Cancel the current task if its state permits.",
    "/end": "End the session and leave the terminal.",
    "/exit, /quit": "Leave the terminal. The session stays available.",
}


def terminal_text(value):
    """Render remote text without letting control characters act on the terminal."""
    return "".join(c if c.isprintable() or c in "\n\t" else ascii(c)[1:-1] for c in str(value))


def session_path(session_id):
    if not session_id.isascii() or not session_id.isalnum():
        raise RuntimeError("Invalid session ID.")
    return "/sessions/" + session_id


def print_history(state):
    if not state["history"]:
        print("No messages yet.")
    for message in state["history"]:
        print(f"[{message['role']}]", terminal_text(message.get("content") or ""))
        for call in message.get("tool_calls", []):
            print("  tool call", json.dumps(call["function"], ensure_ascii=True))


def run_terminal(request, session_id, timezone):
    def new_session(zone):
        return request("/sessions", {"timezone": zone, "command_id": uuid4().hex})

    name = terminal_text(request("/configuration").get("name") or DEFAULT_AGENT_NAME)
    state = request(session_path(session_id)) if session_id else new_session(timezone)
    print(name, "· Session", state["id"], "  Type / for commands")
    stopped = Event()
    lock = Lock()
    workspace = TerminalWorkspace()
    raw = False
    prefs = settings("display")
    tty = sys.stdout.isatty()
    def configured_editor():
        return make_editor(prefs, COMMANDS) if tty and sys.stdin.isatty() else None

    editor = configured_editor()
    fullscreen = tty and prefs.get("tui") == "fullscreen"
    if fullscreen:
        print("\033[?1049h", end="", flush=True)

    def output(value):
        print(terminal_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)))

    def display(current):
        fields = {"status": f"[{current['status']}]", "revision": f"revision {current['revision']}", "session": current["id"]}
        prefix = "" if raw else " ".join(fields[f] for f in prefs.get("statusline", "status revision").split() if f in fields) + "   "
        if not raw:
            prefix = {"cat": "(=^.^=) ", "dog": "U^o^U "}.get(prefs.get("pet"), "") + prefix
        colors = {"dark": "\033[96m", "light": "\033[34m"}
        if tty and prefix and prefs.get("theme") in colors:
            prefix = colors[prefs["theme"]] + prefix + "\033[0m"
        print(prefix + terminal_text(current["message"]), flush=True)
        if current["pending"]:
            print(json.dumps(current["pending"], ensure_ascii=True, indent=2), flush=True)

    def observe(current, kind=None):
        nonlocal state
        with lock:
            if current["id"] == state["id"] and current["sequence"] > state["sequence"]:
                if kind == "context_compacted":
                    count = current["compaction"]["through"]
                    if count > state.get("compaction", {}).get("through", 0):
                        print(f"Context compacted through message {count}.", flush=True)
                    else:
                        print("No further compaction needed for completed turns.", flush=True)
                else:
                    display(current)
                state = current

    def follow():
        nonlocal state
        while not stopped.wait(0.4):
            with lock:
                if state["status"] == "deleted":
                    continue
                path = session_path(state["id"])
                cursor = state["sequence"]
            try:
                for event in request(path + f"/events?after={cursor}"):
                    observe(event["state"], event["kind"])
            except RuntimeError as exc:
                if str(exc).startswith("HTTP 404:"):
                    with lock:
                        if path == session_path(state["id"]):
                            state = {**state, "status": "deleted", "pending": None, "history": [],
                                     "message": "Session removed. Use /new or /resume."}
                            display(state)
                    continue
                # Retry the same cursor after a brief service outage.
                stopped.wait(1)

    display(state)
    reader = Thread(target=follow, daemon=True)
    reader.start()
    try:
        while True:
            # Bind typed approvals to the proposal visible when input began.
            with lock:
                revision = state["revision"]
                path = session_path(state["id"])
                zone = state["timezone"]
            try:
                if editor:
                    with patch_stdout():
                        text = editor.prompt("> ").strip()
                else:
                    text = input("> ").strip()
                parts = text.split(maxsplit=1)
                command = parts[0] if parts else ""
                arg = parts[1].strip() if len(parts) > 1 else ""
                if text in {"/exit", "/quit"}:
                    break
                if text in {"/", "/help", "/help codex"}:
                    for command, description in COMMANDS.items():
                        print(f"{command:20} {description}")
                    if text == "/help codex":
                        print("Deferred integrations")
                        for name, reason in DEFERRED.items():
                            print(f"{name:20} {reason}")
                    continue
                if command in DEFERRED:
                    print(f"{command} is deferred. {DEFERRED[command]}", file=sys.stderr)
                    continue
                if text in {"/sessions", "/resume", "/agents", "/sessions archived"}:
                    for item in request("/sessions?archived=true" if arg else "/sessions"):
                        print(item["id"], terminal_text(item.get("name", "")), item["status"], "revision", item["revision"])
                    continue
                body = {"command_id": uuid4().hex, "revision": revision}
                def manage(action, value=""):
                    return request(path + "/manage", {**body, "action": action, "value": value})

                if text in {"/new", "/clear", "/fork"} or command in {"/side", "/btw", "/resume", "/agents"}:
                    if command in {"/resume", "/agents"}:
                        selected = request(session_path(arg))
                    elif command in {"/fork", "/side", "/btw"}:
                        selected = manage("fork")
                    else:
                        selected = new_session(zone)
                        if text == "/clear" and sys.stdout.isatty():
                            print("\033[2J\033[H", end="")
                    with lock:
                        if selected["id"] != state["id"] or selected["sequence"] >= state["sequence"]:
                            state = selected
                        print("Session", state["id"])
                        display(state)
                    if command in {"/side", "/btw"} and arg:
                        observe(request(session_path(selected["id"]) + "/turns",
                                        {"command_id": uuid4().hex, "revision": selected["revision"], "text": arg}))
                    continue
                if command in {"/rename", "/archive", "/unarchive", "/plan", "/goal", "/permissions", "/delete"}:
                    action = command[1:]
                    if not arg and action in {"permissions", "goal"}:
                        snap = request(path)
                        if action == "goal":
                            output(snap.get("goal") or "No goal set.")
                        else:
                            output({"mode": "read-only" if snap.get("read_only") else "configured",
                                    "plan_mode": bool(snap.get("plan_mode"))})
                    elif action == "delete":
                        if arg or input(f"Type {state['id']} to delete this session: ").strip() != state["id"]:
                            print("Deletion cancelled.")
                            continue
                        manage("delete")
                        print("Session deleted.")
                        break
                    elif action in {"archive", "unarchive"} and arg:
                        print(f"Usage: {command}", file=sys.stderr)
                    else:
                        updated = manage(action, arg)
                        observe(updated)
                        print(f"{command} accepted at revision {updated['revision']}.")
                    continue
                if text == "/raw":
                    raw = not raw
                    print("Raw output", "on" if raw else "off")
                    continue
                if command in {"/vim", "/keymap"}:
                    output(editor_command(command, arg))
                    prefs = settings("display")
                    editor = configured_editor()
                    continue
                if command in {"/pet", "/pets"}:
                    if arg:
                        if arg not in {"cat", "dog", "off"}:
                            raise ValueError("Choose cat, dog or off.")
                        prefs = settings("display", "pet", arg)
                    print("Terminal pet:", prefs.get("pet", "off"), "(cat, dog, off)")
                    continue
                if command in {"/theme", "/tui", "/statusline"}:
                    setting = command[1:]
                    choices = {"theme": ("plain", "light", "dark"), "tui": ("inline", "fullscreen"),
                               "statusline": ("status", "revision", "session")}[setting]
                    if arg:
                        values = arg.split() if setting == "statusline" else [arg]
                        if not all(v in choices for v in values):
                            raise ValueError("Available choices: " + ", ".join(choices))
                        prefs = settings("display", setting, " ".join(values))
                    output(prefs.get(setting, "status revision" if setting == "statusline" else choices[0]))
                    continue
                if command == "/title" and arg:
                    if not arg.isprintable() or len(arg) > 120:
                        raise ValueError("Use a printable title of up to 120 characters.")
                    if tty:
                        print("\033]2;" + arg + "\007", end="", flush=True)
                    else:
                        print("A terminal window is required to set its title.")
                    continue
                if command == "/presets":
                    op, _, rest = arg.partition(" ")
                    name, _, prompt = rest.partition(" ")
                    if not arg:
                        output(settings("presets"))
                        continue
                    if not name or len(name) > 80 or not name.isprintable():
                        raise ValueError("Supply a preset name.")
                    if op == "save" and prompt and len(prompt) <= 2000 and not prompt.startswith("/"):
                        settings("presets", name, prompt)
                        print("Preset saved.")
                        continue
                    if op == "remove" and not prompt:
                        settings("presets", name, remove=True)
                        print("Preset removed.")
                        continue
                    if op != "run" or prompt or name not in (presets := settings("presets")):
                        raise ValueError("Use /presets save NAME TEXT, run NAME or remove NAME.")
                    text = presets[name]
                    command = ""
                if text == "/models" and editor:
                    with patch_stdout():
                        select_model(request, output)
                    continue
                if command.startswith("/") and inspect_command(command, arg, path, request, workspace, output):
                    continue
                if not text or text == "/status":
                    with lock:
                        display(state)
                    continue
                if text == "/tools":
                    for tool in request("/tools"):
                        print(tool["name"], tool["policy"], terminal_text(tool["description"]))
                    continue
                if text == "/skills":
                    names = request("/skills")
                    print(terminal_text("\n".join(names)) or "No skills loaded. Configure skills_dir on the server.")
                    continue
                if text in {"/history", "/usage", "/stats"}:
                    snapshot = request(path)
                    if text == "/history":
                        print_history(snapshot)
                    else:
                        print("User turns:", sum(m["role"] == "user" for m in snapshot["history"]))
                        print("Last model context (characters):", snapshot.get("context_characters", "unreported"))
                        usage = snapshot.get("usage")
                        print("Reported usage:", json.dumps(usage) if usage else "unreported")
                    continue
                if command == "/model":
                    profile = request("/configuration/model", {"model": arg}) if arg else request("/configuration")
                    print("Model:", terminal_text(profile.get("model") or "unconfigured"))
                    print("Fallbacks:", terminal_text(", ".join(profile.get("fallbacks", [])) or "none"))
                    continue
                if text == "/compact":
                    observe(request(path + "/compact", body), "context_compacted")
                    continue
                if text == "/end":
                    observe(request(path + "/end", body))
                    break
                if text in {"/approve", "/cancel"}:
                    observe(request(path + "/decisions", {**body, "action": text[1:]}))
                else:
                    if command in {"/ps", "/stop", "/clean"}:
                        jobs = recorded_jobs(request(path))
                        if command == "/ps" and not arg:
                            output(jobs or "No background sandbox jobs recorded.")
                            continue
                        handle = arg or (next(iter(jobs)) if len(jobs) == 1 else "")
                        text = job_turn(jobs, handle, cancel=command != "/ps", tools=request("/tools"))
                        command = "/tool"
                    elif command == "/review":
                        diff = working_diff(workspace.root(state["id"]), arg)
                        if not diff:
                            print("No working-tree changes.")
                            continue
                        text = "Review this Git diff and report issues:\n" + diff
                    elif text.startswith("//"):
                        text = text[1:]
                    elif text.startswith("/") and not text.startswith("/tool "):
                        print("Unknown command or arguments. Use /help, or // to send a literal slash.", file=sys.stderr)
                        continue
                    sid = path.rsplit("/", 1)[-1]
                    if command == "/tool":
                        payload = text
                    else:
                        payload = workspace.compose(sid, text)
                    observe(request(path + "/turns", {**body, "text": payload}))
                    if command != "/tool":
                        workspace.mentions.pop(sid, None)
            except (RuntimeError, OSError, ValueError, SubprocessError) as exc:
                print(terminal_text(exc), file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        stopped.set()
        reader.join(timeout=2)
        if fullscreen:
            print("\033[?1049l", end="", flush=True)
