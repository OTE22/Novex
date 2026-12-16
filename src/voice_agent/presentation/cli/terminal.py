"""Interactive terminal client with cross-channel updates and revision-bound commands."""
import json
import os
import shutil
import sys
from pathlib import Path
from subprocess import SubprocessError
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.patch_stdout import patch_stdout
from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS
from voice_agent import DEFAULT_AGENT_NAME
from voice_agent.application.harness.permission_modes import MODES, NEXT_MODE, upgrade_mode

from .inspection import HELP as INSPECTION_HELP, inspect_command, preferences
from . import feedback
from voice_agent.application.harness.learning import eligible
from .activity import activity_lines, describe_call, replay_steps
from .render import Renderer, git_place, money, tokens, wiki_display
from .view import TerminalView
from .command_help import usage_lines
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


# Each action has one name. A former second name points to it instead of running the same action.
RENAMED = {
    "/clear": "/new", "/agents": "/resume ID (list them with /sessions)", "/btw": "/side", "/pets": "/pet",
    "/clean": "/stop", "/quit": "/exit", "/usage": "/cost (context size: /context)", "/stats": "/cost",
    "/debug-config": "/config", "/experimental": "/config", "/daemon": "/doctor", "/cwd": "/pwd",
    "/apps": "/mcp", "/memories": "/memory", "/feedback": "/rate (diagnostics file: /diagnostics FILE)",
}

COMMANDS = {
    **feedback.HELP,
    "/help [codex]": "List terminal commands. Add codex to include deferred integrations.",
    "/new": "Start a fresh session. The previous session stays available.",
    "/sessions [archived]": "List your sessions, or the archived ones.",
    "/reconcile": "Acknowledge a checked uncertain outcome without retrying the action.",
    "/resume ID": "Switch this terminal to another session. Find IDs with /sessions.",
    "/status": "Show the session status and any pending action.",
    "/history": "Show the recorded conversation and tool calls.",
    "/steps": "Replay tool requests, approvals, execution and results in this session.",
    "/model [NAME]": "Show the primary model or select provider/model-id. Browse with /models. "
                     "/model auto [quality|balanced|economy|local|off] routes this session.",
    "/rename NAME": "Rename an idle session.",
    "/archive": "Hide an idle session. Use /sessions archived to list it.",
    "/unarchive": "Restore an archived session.",
    "/delete": "Permanently erase this idle session after confirming its ID.",
    "/fork": "Branch the current transcript and switch to the new session.",
    "/side QUESTION": "Branch the transcript and ask a side question there, leaving this session as it is.",
    "/mode [manual | accept-edits | plan | auto]": "Show or set the permission mode. Shift+Tab cycles through the modes.",
    "/plan [PROMPT | on | off]": "Research read-only and plan without changing anything, or leave plan mode.",
    "/goal [TEXT | pause | resume | clear]": "Inspect or change the persistent session objective.",
    "/permissions [configured | read-only]": "Inspect or restrict this session's tool grants.",
    "/raw": "Toggle plain answer output for this terminal.",
    "/presets [save NAME TEXT | run NAME | remove NAME]": "Manage client-local prompt presets.",
    "/theme [dark | light | plain]": "Switch between the dark and light color themes, or turn color off.",
    "/edits": "Show this session's file edits as numbered, highlighted diffs.",
    "/attach [FILE | clear]": "Attach a PNG, JPEG or WebP image (up to 4, 2 MiB each) to your next message, or remove them.",
    "/statusline [FIELDS]": "Select status, revision and session fields, separated by spaces.",
    "/title TEXT": "Set the local terminal window title.",
    "/tui [inline | fullscreen]": "Use normal or alternate-screen output on the next interactive launch.",
    "/vim [on | off]": "Turn Vim editing on or off.",
    "/keymap [bind KEY COMMAND | unbind KEY]": "Show or change keyboard shortcuts.",
    "/pet [cat | dog | off]": "Choose a terminal companion for the session status line.",
    "/ps [JOB_ID]": "List session sandbox job IDs or query one through MCP.",
    "/stop JOB_ID": "Propose cancellation of a recorded job for approval.",
    **INSPECTION_HELP,
    "/tools [verbose]": "List available tools and their approval policies. Add verbose for their schemas.",
    "/repo [PATH | --clear]": "Share a file or folder for read-only browsing in this chat. New local chats share the launch folder.",
    "/tool NAME [JSON]": "Submit an explicit tool call through the harness.",
    "/skills [search WORDS | info NAME]": "List, search or inspect available skills.",
    "/knowledge [status | init | ingest SOURCE | jobs | retry ID | cancel ID | search WORDS | inspect | read ID | related ID | gaps | remember TITLE | TEXT | resolve ID | TEXT | convert PAGE | share ID | delete ID | rebuild-index | rebuild | explain]":
        "Inspect the local index, find skills and wiki pages, or explain the last model selection.",
    "/wiki [search WORDS | read PAGE#HEADING | links PAGE | lint | rebuild | learn | promote PAGE]":
        "Search knowledge, draft a private update or review a global promotion.",
    "/compact": "Compact completed exchanges for future prompts. Novex also compacts on its own at 85% context.",
    "/reset": "Start a clean context from a written handoff note (goal, changed files, last check, summary).",
    "/cost": "Show tokens, cost, the last model call, the context gauge and budgets.",
    "/context [explain]": "Show context size and tool schema sizes, or explain how skills, wiki and tools entered it.",
    "/web [qr]": "Open this session in the web workspace, already signed in, or show a QR code to scan with a phone.",
    "/verify [URL]": "Run the configured checks in the sandbox, or check a web page in the test browser.",
    "/checkpoints": "List the requests whose file edits can be rewound.",
    "/rewind [N]": "Restore files edited by Novex to how they were before request N (default: the latest).",
    "/memory [set LABEL TEXT | forget LABEL]": "Show what this session remembers, or save or forget a preference.",
    "/thinking [off | summary | full | last]": "Choose how model thinking is shown, or show the last thought (Ctrl+O).",
    "/budget [raise]": "Show the usage budget, or allow another budget's worth after a pause.",
    "y, a, s, n": "Answer an approval card: yes, yes and switch to the mode that allows it, skip this one, or no. Ctrl+C stops a task.",
    "/end": "End the session and leave the terminal.",
    "/exit": "Leave the terminal. The session stays available.",
}


def terminal_text(value):
    """Render remote text without letting control characters act on the terminal."""
    return "".join(c if c.isprintable() or c in "\n\t" else ascii(c)[1:-1] for c in str(value))


def friendly_error(exc):
    """Turn transport and API errors into one readable line while keeping the HTTP status."""
    text = str(exc)
    if text.startswith("Service unavailable"):
        return "The Novex service is not reachable. Run novex again to start it, or check VOICE_AGENT_URL."
    if text.startswith("HTTP "):
        code, _, body = text[5:].partition(": ")
        try:
            detail = json.loads(body).get("detail", body)
        except (ValueError, AttributeError):
            detail = body
        if isinstance(detail, list):
            detail = "; ".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail)
        if code == "409":
            return f"{detail} Nothing was changed; check the latest state and try again. (HTTP 409)"
        return f"{detail} (HTTP {code})"
    return text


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


class UnacknowledgedTurn:
    """Remember the exact body of a chat submission whose response was lost.

    Retyping the same text in the same session resends that body unchanged, so the service
    returns the original receipt instead of committing a second turn.
    """

    def __init__(self):
        self.entry = None

    def remember(self, path, body):
        self.entry = (path, dict(body))

    def replay(self, path, text):
        if self.entry and self.entry[0] == path and self.entry[1].get("text") == text:
            return self.entry[1]
        return None

    def clear(self):
        self.entry = None


def device_label():
    """A stable, non-secret label for this computer's terminal journal cursor."""
    import platform
    import re
    return ("terminal-" + re.sub(r"[^A-Za-z0-9_-]", "-", platform.node()))[:40]


def acknowledge(request, path, device, sequence):
    """Record how far this terminal has shown the journal. Older services lack the endpoint, so this is best-effort."""
    try:
        return request(f"{path}/cursor?device={device}&sequence={sequence}", method="PUT")["sequence"]
    except Exception:
        return None


def lost_response(exc):
    return str(exc).startswith("Service unavailable")


def submit_chat_text(request, path, body, unacknowledged=None):
    """Bind new text at submission and retry a worker revision race once with the same command ID."""
    replay = unacknowledged.replay(path, body["text"]) if unacknowledged else None
    if replay is not None:
        try:
            receipt = request(path + "/turns", replay)
            unacknowledged.clear()
            return receipt
        except RuntimeError as exc:
            if lost_response(exc):
                raise
            unacknowledged.clear()
            # A stale revision without a stored receipt proves the original never committed.
            if not (str(exc).startswith("HTTP 409:") and "Session changed." in str(exc)):
                raise
    elif unacknowledged:
        unacknowledged.clear()

    def send(sent):
        try:
            return request(path + "/turns", sent)
        except RuntimeError as exc:
            if unacknowledged is not None and lost_response(exc):
                unacknowledged.remember(path, sent)
            raise

    latest = request(path)
    try:
        return send({**body, "revision": latest["revision"]})
    except RuntimeError as exc:
        if not (str(exc).startswith("HTTP 409:") and "Session changed." in str(exc)):
            raise
        fresh = request(path)
        if ([m for m in fresh["history"] if m["role"] == "user"] !=
                [m for m in latest["history"] if m["role"] == "user"]):
            raise
        return send({**body, "revision": fresh["revision"]})


def share_launch_folder(request, state, folder):
    """Share the launch folder through the explicit /repo session command, unless the session already starts with it."""
    current = (state.get("shared_path") or {}).get("path")
    if current and os.path.normcase(os.path.realpath(current)) == os.path.normcase(os.path.realpath(folder)):
        return state
    try:
        return request(session_path(state["id"]) + "/turns",
                       {"command_id": uuid4().hex, "revision": state["revision"], "text": f'/repo "{folder}"'})
    except RuntimeError as exc:
        print(terminal_text(f"Launch folder not shared ({exc}). Use /repo PATH to share one."), file=sys.stderr)
        return state


# With a protocol feed, an idle session is read again at least this often (seconds).
IDLE_WAIT = 2.0

MODE_NOTES = {
    "manual": "Manual: every change and command waits for your approval.",
    "accept-edits": "Accept edits mode allows file edits and named offline checks without setup. Other commands still ask.",
    "plan": "Plan: read-only research, then a plan. Nothing is changed.",
    "auto": "Auto allows edits, offline checks and listed local tools. Scripts and sandbox execution still ask.",
}


def mode_of(state):
    """The permission mode a session snapshot is in."""
    return "plan" if state.get("plan_mode") else state.get("approval_mode") or "manual"


def upgrade_for(state, pending):
    """The mode that would approve this kind of proposal from now on, or None when only a person can."""
    return upgrade_mode(state, pending) if pending else None


def run_terminal(request, session_id, timezone, share_folder=None, feed=None):
    """The interactive terminal. ``feed`` (a protocol ThreadFeed) tells it when the session changed; without
    one, or while it is unavailable, the terminal polls the session journal instead."""
    def new_session(zone):
        return request("/sessions", {"timezone": zone, "command_id": uuid4().hex})

    profile = request("/configuration")
    name = terminal_text(profile.get("name") or DEFAULT_AGENT_NAME)
    state = request(session_path(session_id)) if session_id else new_session(timezone)
    if share_folder and not session_id:
        state = share_launch_folder(request, state, share_folder)
    journal_cursor = state["sequence"]
    device = device_label()
    if session_id:
        try:
            seen = request(session_path(session_id) + f"/cursor?device={device}")["sequence"]
        except Exception:
            seen = None
        if seen and seen < state["sequence"]:
            print(f"{state['sequence'] - seen} updates since this terminal last viewed the session.")
    acknowledged = [None]
    stopped = Event()
    lock = Lock()
    workspace = TerminalWorkspace()
    raw = False
    prefs = settings("display")
    tty = sys.stdout.isatty()
    renderer = Renderer(theme=prefs.get("theme"))
    view = TerminalView(renderer)

    def local_root():
        """The shared folder, when the service runs on this computer and the folder exists here."""
        shared = state.get("shared_path") or {}
        host = urlsplit(getattr(request, "base", "") or "").hostname
        if host not in {"localhost", "127.0.0.1", "::1"} or shared.get("kind") != "folder":
            return None
        folder = Path(shared.get("path") or "")
        return folder if folder.is_absolute() and folder.is_dir() else None

    def refresh_place():
        root = local_root()
        renderer.root = root
        renderer.place = git_place(root) if root else None

    refresh_place()
    phase_since = monotonic()
    # The proposal most recently rendered for review. Approval binds to it, not to the state when typing began.
    shown = {}
    unacknowledged = UnacknowledgedTurn()
    last_interrupt = 0.0
    # A mode chosen while a tool runs; applied by the reader once the call finishes.
    deferred = {}
    # The model call in flight as last polled, and what of its thinking has been printed.
    live = {}
    thought = {"call": None, "printed": 0, "closed": None, "text": ""}
    if tty:
        print(renderer.banner(name, state, profile, mode_of(state)))
    else:
        print(name, "· Session", state["id"], "  Type / for commands")

    def fancy():
        return tty and not raw

    def toolbar():
        with lock:
            status = state["status"]
            pending = state.get("pending") or {}
            badge = renderer.mode_badge(deferred.get("mode") or mode_of(state))
            footer = "\n" + renderer.footer(state, profile, badge)
            current_live = dict(live)
            step = state.get("steps", 0)
            elapsed = monotonic() - phase_since
            pet = {"cat": "(=^.^=) ", "dog": "U^o^U "}.get(prefs.get("pet"), "")
            if status in {"queued", "approved", "executing"}:
                phase = current_live.get("phase") if current_live.get("active") else None
                label = {"queued": "Thinking", "approved": "Starting", "executing": "Running"}[status]
                label = {"thinking": "Thinking", "responding": "Responding", "calling": "Planning the next step",
                         "waiting": "Waiting for the model"}.get(phase, label)
                if state.get("finalize_reason"):
                    label = "Writing the answer"
                detail = ""
                if status == "executing" and pending:
                    detail = "  " + terminal_text(describe_call(pending["tool"], pending["arguments"]))[:70]
                elif phase == "thinking" and thought_mode() != "off":
                    tail = " ".join(current_live.get("thinking", "").split())[-70:]
                    detail = "  " + renderer.paint(terminal_text(tail), "gray", "italic") if tail else ""
                elif state.get("fragment") and status == "queued":
                    detail = "  " + terminal_text(" ".join(state["fragment"].split())[-70:])
                line = renderer.working(label, elapsed if not current_live.get("active") else
                                        current_live.get("elapsed_ms", 0) / 1000, current_live, detail)
                # Helpers at work get a live panel; the answer being written fills the free rows above the status.
                panel = renderer.helper_panel(state, monotonic())
                writing = current_live.get("output") if current_live.get("active") else ""
                rows = shutil.get_terminal_size((100, 24)).lines - 8 - len(panel)
                shown = renderer.preview(writing, rows) if writing and rows > 2 else []
                live_area = "".join(line + "\n" for line in [*shown, *panel])
                return ANSI(f"{live_area} {pet}{line}  {renderer.paint('step ' + str(step), 'gray')}{footer}")
            if status == "awaiting_approval":
                return ANSI(f" {pet}{renderer.paint('Waiting for your approval', 'yellow', 'bold')}  ·  y yes  ·  a always  ·  s skip  ·  n no{footer}")
            shared = state.get("shared_path") or {}
            folder = f"{terminal_text(shared.get('name', ''))}  ·  " if shared else ""
            waiting = len(workspace.images.get(state["id"]) or [])
            if waiting:
                folder += f"{waiting} image{'s' if waiting > 1 else ''} attached  ·  "
            hints = (("enter", "send"), ("/", "commands"), ("esc", "interrupt"), ("shift+tab", "mode"),
                     ("ctrl+o", "last thought"), ("/theme", renderer.theme if renderer.theme != "plain" else "colors"))
            keys = "  ".join(renderer.paint(k, "accent") + " " + renderer.paint(v, "gray") for k, v in hints)
            return ANSI(f" {pet}{renderer.paint(folder, 'gray')}{keys}{footer}")

    def configured_editor():
        return make_editor(prefs, COMMANDS, toolbar) if tty and sys.stdin.isatty() else None

    editor = configured_editor()
    fullscreen = tty and prefs.get("tui") == "fullscreen"
    if fullscreen:
        print("\033[?1049h", end="", flush=True)

    def output(value):
        print(terminal_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)))

    def remember_review(current):
        pending = current.get("pending") or {}
        if current["status"] == "awaiting_approval" and pending:
            shown.update(id=pending.get("id"), revision=current["revision"])

    def display(current):
        remember_review(current)
        if fancy():
            show(current)
            return
        fields = {"status": f"[{current['status']}]", "revision": f"revision {current['revision']}", "session": current["id"]}
        prefix = "" if raw else " ".join(fields[f] for f in prefs.get("statusline", "status revision").split() if f in fields) + "   "
        if not raw:
            prefix = {"cat": "(=^.^=) ", "dog": "U^o^U "}.get(prefs.get("pet"), "") + prefix
        colors = {"dark": "\033[96m", "light": "\033[34m"}
        if tty and prefix and prefs.get("theme") in colors:
            prefix = colors[prefs["theme"]] + prefix + "\033[0m"
        print(prefix + terminal_text(current["message"] if raw else wiki_display(current)), flush=True)
        if current["pending"]:
            print(json.dumps(current["pending"], ensure_ascii=True, indent=2), flush=True)

    def show(current):
        """Render one snapshot for an interactive terminal."""
        status, message = current["status"], current.get("message") or ""
        pending = current.get("pending")
        if status == "awaiting_approval" and pending:
            view.on_approval(pending, upgrade_for(current, pending))
        elif status == "done":
            summary = renderer.turn_summary(current)
            view.on_answer(wiki_display(current), (summary + "\n") if summary else "")
            if not summary:
                print("", flush=True)
            refresh_place()
            if current.get("plan_mode"):
                print(renderer.notice("info", "Plan mode is on, so nothing was changed. Press Shift+Tab or type "
                                      "/mode accept-edits or /mode auto to carry out the plan."), flush=True)
        elif status == "failed":
            view.on_error(message)
        elif status == "uncertain":
            print(renderer.notice("warn", message + " After checking the result, use /reconcile."), flush=True)
            if current.get("pending"):
                output(current["pending"])
        elif status == "cancelled":
            print(renderer.notice("info", "Stopped."), flush=True)
        elif status == "deleted":
            print(renderer.notice("warn", message), flush=True)
        elif status in {"queued", "approved", "executing"}:
            if not editor:
                print(renderer.notice("info", message), flush=True)
        else:
            print(renderer.notice("info", message), flush=True)

    def observe(current, kind=None, *, from_journal=False):
        nonlocal state, journal_cursor, phase_since
        with lock:
            if current["id"] != state["id"]:
                return
            if from_journal:
                if current["sequence"] <= journal_cursor:
                    return
                journal_cursor = current["sequence"]
            if from_journal and fancy():
                lines = view.journal(kind, current)
                printable = [line for line in lines if line]
                if printable:
                    print("\n".join(printable), flush=True)
            else:
                lines = activity_lines(kind, current) if from_journal and not raw else []
                if lines:
                    remember_review(current)
                    in_toolbar = editor and (kind == "tool_started" or kind == "tool_requested" and current["status"] == "approved")
                    if not in_toolbar:
                        print(terminal_text("\n".join(lines)), flush=True)
            if lines and current.get("direct") and kind == "tool_completed":
                # A completed direct tool can have both a progress line and a human-readable final result.
                print(terminal_text(wiki_display(current)), flush=True)
            if current["sequence"] > state["sequence"]:
                if (current.get("compaction") or {}).get("auto") and (current.get("compaction") or {}).get("through", 0) > \
                        (state.get("compaction") or {}).get("through", 0) and fancy():
                    print(renderer.notice("info", "Context reached 85%, so earlier exchanges were compacted. "
                                          "Your current request is kept whole."), flush=True)
                if (current.get("learning_result") or {}).get("revision") == current["revision"]:
                    print(terminal_text(feedback.format_result(current["learning_result"])), flush=True)
                elif kind == "context_compacted":
                    count = current["compaction"]["through"]
                    if count > state.get("compaction", {}).get("through", 0):
                        print(f"Context compacted through message {count}.", flush=True)
                    else:
                        print("No further compaction needed for completed turns.", flush=True)
                elif not lines and kind != "speech_segment":
                    display(current)
                if (current["status"], current.get("steps")) != (state["status"], state.get("steps")):
                    phase_since = monotonic()
                state = current

    def thought_mode():
        return prefs.get("thinking", "summary")

    def track_progress(path):
        """Poll the in-flight model call; print thinking as configured and a collapsed line when it ends."""
        nonlocal live
        try:
            current = request(path + "/progress")
        except RuntimeError:
            return
        if not isinstance(current, dict) or "version" not in current:
            return
        with lock:
            live = current
        call = current.get("started_at")
        if call is None or not fancy():
            return
        mode = thought_mode()
        if thought["call"] != call:
            thought.update(call=call, printed=0, closed=None, text="")
        total = current.get("thinking_chars", 0)
        text = current.get("thinking", "")
        if total:
            # The tail holds the newest characters; earlier ones may have scrolled out of it.
            unseen = text[-(total - thought["printed"]):] if total > thought["printed"] else ""
            thought["text"] = text
            if mode == "full" and unseen:
                complete = unseen.rfind("\n")
                if complete >= 0 or not current.get("active") or current.get("phase") != "thinking":
                    chunk = unseen if complete < 0 or not current.get("active") else unseen[:complete + 1]
                    if thought["printed"] == 0:
                        print(renderer.paint("∴ Thinking…" if renderer.unicode else ":. Thinking...", "gray", "italic"), flush=True)
                    print("\n".join(renderer.thinking_lines(chunk.rstrip("\n"))), flush=True)
                    thought["printed"] += len(chunk)
        finished = total and (not current.get("active") or current.get("phase") in {"responding", "calling"})
        if finished and thought["closed"] != call and mode in {"summary", "full"}:
            thought["closed"] = call
            print(renderer.thought(current), flush=True)

    def wake():
        """Wait until the session should be read again: at once when a protocol notification arrives, else
        after the interval (short while the session works, IDLE_WAIT while it is idle, so a removed session
        or a missed notification is still noticed). Without a working feed, poll as before."""
        with lock:
            sid, busy = state["id"], state["status"] in {"queued", "approved", "executing"} or live.get("active")
            busy = busy or bool(deferred.get("mode"))
        if feed is None or feed.wait(sid, 0.4 if busy else IDLE_WAIT) is None:
            stopped.wait(0.4)

    def follow():
        nonlocal state
        offline = False
        while not stopped.is_set():
            wake()
            if stopped.is_set():
                return
            with lock:
                if state["status"] == "deleted":
                    continue
                path = session_path(state["id"])
                cursor = journal_cursor
            try:
                for event in request(path + f"/events?after={cursor}"):
                    observe(event["state"], event["kind"], from_journal=True)
                with lock:
                    shown_up_to = journal_cursor if path == session_path(state["id"]) else None
                if shown_up_to and acknowledged[0] != (path, shown_up_to):
                    acknowledge(request, path, device, shown_up_to)
                    acknowledged[0] = (path, shown_up_to)
                with lock:
                    busy = state["status"] in {"queued", "approved", "executing"}
                if busy or live.get("active"):
                    track_progress(path)
                with lock:
                    ready = deferred.get("mode") and state["status"] != "executing" and state["id"] == deferred["session"]
                if ready:
                    try:
                        set_mode(deferred["mode"], path)
                    except (RuntimeError, ValueError) as exc:
                        deferred.clear()
                        print(renderer.notice("error", friendly_error(exc)), file=sys.stderr, flush=True)
                if offline:
                    offline = False
                    if fancy():
                        print(renderer.notice("ok", "Reconnected to the Novex service."), flush=True)
            except RuntimeError as exc:
                if str(exc).startswith("Service unavailable") and not offline:
                    offline = True
                    if fancy():
                        print(renderer.notice("warn", "Lost the Novex service. Reconnecting…"), flush=True)
                if str(exc).startswith("HTTP 404:"):
                    with lock:
                        if path == session_path(state["id"]):
                            state = {**state, "status": "deleted", "pending": None, "history": [],
                                     "message": "Session removed. Use /new or /resume."}
                            display(state)
                    continue
                # Retry the same cursor after a brief service outage.
                stopped.wait(1)

    def set_mode(value, path):
        """Change the permission mode at the latest revision; while a tool runs, apply it when the call ends."""
        nonlocal state
        for attempt in range(3):
            with lock:
                current = state
                if current["status"] == "executing":
                    deferred.update(mode=value, session=current["id"])
                    return None
            try:
                updated = request(path + "/manage", {"command_id": uuid4().hex, "revision": current["revision"],
                                                     "action": "mode", "value": value})
            except RuntimeError as exc:
                if not str(exc).startswith("HTTP 409:") or attempt == 2:
                    deferred.clear()
                    raise
                fresh = request(path)
                with lock:
                    if fresh["id"] == state["id"] and fresh["sequence"] >= state["sequence"]:
                        state = fresh
                continue
            with lock:
                deferred.clear()
                if updated["id"] == state["id"] and updated["sequence"] >= state["sequence"]:
                    state = updated
            print(renderer.notice("ok", MODE_NOTES[value]) if fancy() else f"Mode: {value}", flush=True)
            return updated
        return None

    def decide(action, path):
        """Send an approval or cancellation bound to the snapshot the operator is looking at."""
        nonlocal state
        with lock:
            current = state
            pending = current.get("pending") or {}
            if action == "reconcile" and current["status"] != "uncertain":
                raise ValueError("There is no uncertain action to reconcile.")
            if action in {"approve", "skip"}:
                if current["status"] != "awaiting_approval":
                    raise ValueError("Nothing is waiting for approval.")
                if pending and shown.get("id") != pending.get("id"):
                    display(current)
                    raise ValueError("Review the proposal above, then approve it.")
            revision = current["revision"]
        try:
            observe(request(path + "/decisions", {"command_id": uuid4().hex, "revision": revision, "action": action}))
        except RuntimeError as exc:
            if not str(exc).startswith("HTTP 409:"):
                raise
            fresh = request(path)
            with lock:
                if fresh["id"] == state["id"] and fresh["sequence"] >= state["sequence"]:
                    state = fresh
                display(fresh)
            raise ValueError("The session changed before your decision arrived. Check the current state above"
                             + (" and approve again if it is still what you want." if action == "approve" else "."))

    def interrupt(path):
        """Stop the running task on Ctrl+C; a second press on an idle session leaves the terminal."""
        nonlocal last_interrupt
        with lock:
            busy = state["status"] in {"queued", "approved", "executing", "awaiting_approval"}
        if busy:
            try:
                decide("cancel", path)
                print(renderer.notice("warn", "Interrupted. Tell me what to do differently."), flush=True)
            except (RuntimeError, ValueError) as exc:
                print(renderer.notice("error", str(exc)), file=sys.stderr, flush=True)
            return False
        if monotonic() - last_interrupt < 2:
            return True
        last_interrupt = monotonic()
        print(renderer.notice("info", "Press Ctrl+C again to exit, or type /exit."), flush=True)
        return False

    if fancy() and state["status"] in {"ready", "done"} and not state.get("pending") and (
            state["status"] == "ready" or str(state.get("message", "")).startswith("Shared ")):
        print(renderer.notice("ok", state["message"]), flush=True)
    else:
        display(state)
    reader = Thread(target=follow, daemon=True)
    reader.start()
    try:
        while True:
            with lock:
                revision = state["revision"]
                path = session_path(state["id"])
                zone = state["timezone"]
                awaiting = state["status"] == "awaiting_approval"
            try:
                if editor:
                    marker = ANSI(renderer.paint(renderer.prompt, "accent", "bold") if fancy() else "> ")
                    with patch_stdout(raw=True):
                        text = editor.prompt(marker).strip()
                else:
                    text = input("> ").removeprefix("\ufeff").strip()
                parts = text.split(maxsplit=1)
                command = parts[0] if parts else ""
                arg = parts[1].strip() if len(parts) > 1 else ""
                with lock:
                    awaiting = state["status"] == "awaiting_approval"
                if awaiting and text.lower() in {"y", "yes"}:
                    text = command = "/approve"
                elif awaiting and text.lower() in {"s", "skip"}:
                    text = command = "/skip"
                elif awaiting and text.lower() in {"n", "no"}:
                    text = command = "/cancel"
                elif awaiting and text.lower() in {"a", "always"}:
                    with lock:
                        pending = state.get("pending") or {}
                        upgrade = upgrade_for(state, pending) if shown.get("id") == pending.get("id") else None
                    if not upgrade:
                        raise ValueError("No mode approves this kind of action automatically. Answer y or n.")
                    set_mode(upgrade, path)
                    text = command = "/approve"
                if command in RENAMED:
                    print(f"{command} is now {RENAMED[command]}.", file=sys.stderr)
                    continue
                if text == "/interrupt":
                    with lock:
                        running = state["status"] in {"queued", "approved", "executing", "awaiting_approval"}
                    if running:
                        interrupt(path)
                    continue
                if text in {"/web", "/web qr"}:
                    from .local_launch import LOCAL_URL, open_in_browser, show_link
                    public = getattr(request, "public", None)
                    qr = text == "/web qr"
                    url, opened = open_in_browser(request, getattr(request, "base", LOCAL_URL), state["id"],
                                                  launch=not qr, public=public)
                    print("Opened this session in your browser, signed in." if opened else show_link(url, False, public, qr))
                    continue
                if command == "/memory" and arg:
                    preferences(arg, request, output)
                    continue
                if command == "/memory":
                    memory = request(path + "/memory")
                    print(terminal_text(memory["markdown"]).rstrip())
                    files = ", ".join(memory["instructions"]) or "none (add AGENTS.md to the shared folder)"
                    print(f"Project instructions: {files}")
                    print(f"Saved preferences: {len(memory['preferences'])} (manage with /memory set LABEL TEXT or /memory forget LABEL)")
                    if memory.get("file"):
                        print(f"Memory file: {memory['file']}")
                    continue
                if command == "/context" and arg != "explain":
                    snapshot = request(path)
                    print("User turns:", sum(m["role"] == "user" for m in snapshot["history"]))
                    print("Last model context (characters):", snapshot.get("context_characters", "unreported"))
                    if report := snapshot.get("retrieval"):
                        print(f"Tool schemas: {report.get('tools_sent', 0)}/{report.get('tools_available', 0)} "
                              f"({report.get('schema_characters', 0)} characters). "
                              f"Skill instructions: {report.get('skill_characters', 0)} characters. "
                              f"Wiki matches: {report.get('wiki_candidates', 0)}. See /context explain.")
                    continue
                if command in {"/cost", "/context"}:
                    snapshot = request(path)
                    if command == "/context":
                        report = snapshot.get("retrieval")
                        if not report:
                            print("No model request measured yet.")
                        else:
                            print("Matched against your latest request by name and description. Wiki pages use local search.")
                            output({**report, "wiki_matches": snapshot.get("wiki_matches", []),
                                    "recent_reads": snapshot.get("knowledge_refs", [])})
                        continue
                    try:
                        accounts = request("/configuration/account")
                    except RuntimeError:
                        accounts = {}
                    print("\n".join(renderer.cost_report(snapshot, profile, accounts)))
                    continue
                if command == "/thinking":
                    if arg == "last":
                        if thought["text"]:
                            print("\n".join(renderer.thinking_lines(thought["text"])))
                        else:
                            print(renderer.notice("info", "No thinking has been shown in this terminal yet."))
                        continue
                    if arg:
                        if arg not in {"off", "summary", "full"}:
                            raise ValueError("Choose off, summary, full or last.")
                        prefs = settings("display", "thinking", arg)
                    print("Thinking display:", prefs.get("thinking", "summary"), "(off, summary, full)")
                    continue
                if command == "/budget":
                    if arg:
                        # Bind to the state as it is now, not as it was when the prompt opened.
                        latest = request(path)
                        updated = request(path + "/manage", {"command_id": uuid4().hex, "revision": latest["revision"],
                                                             "action": "budget", "value": arg})
                        observe(updated)
                        print(renderer.notice("ok", "Budget raised for this session. Ask Novex to continue."))
                    else:
                        snap = request(path)
                        print("\n".join(line for line in renderer.cost_report(snap, profile)
                                        if "Budget" in line or "Cost" in line or "Session" in line))
                        if not profile.get("budget"):
                            print(renderer.notice("info", "No budget is configured. Add \"budget\" to the profile, "
                                                  "for example {\"session_usd\": 1.0, \"turn_tokens\": 200000}."))
                    continue
                if command == "/mode":
                    with lock:
                        current_mode = deferred.get("mode") or mode_of(state)
                    if not arg:
                        for mode in MODES:
                            mark = "*" if mode == current_mode else " "
                            print(f" {mark} {mode:13} {MODE_NOTES[mode]}")
                        continue
                    value = NEXT_MODE[current_mode] if arg == "next" else arg
                    if value not in MODES:
                        raise ValueError("Choose manual, accept-edits, plan or auto.")
                    if set_mode(value, path) is None and deferred:
                        print(renderer.notice("info", f"A tool is running. Switching to {value} when it finishes."),
                              flush=True)
                    continue
                closing = text in {"/exit", "/end"}
                if feedback.is_learning(command, arg) or (closing and tty and sys.stdin.isatty() and eligible(state)):
                    # The prompt may predate several tool steps. Bind a new survey when it
                    # opens. Decisions keep the revision at which the operator saw the draft.
                    decision = command == "/rollback" or (command == "/learn" and arg.startswith(("test ", "approve ", "reject ")))
                    snapshot = None if decision else request(path)
                    if not closing or eligible(snapshot):
                        payload = feedback.survey() if closing or text == "/rate" else text
                        receipt = request(path + "/turns", {"text": payload, "command_id": uuid4().hex,
                                                           "revision": revision if decision else snapshot["revision"]})
                        observe(receipt)
                        revision = receipt["revision"]
                    if not closing:
                        continue
                if text == "/exit":
                    break
                if text in {"/", "/help", "/help codex"}:
                    print("\n".join(usage_lines(COMMANDS)))
                    if text == "/help codex":
                        print("Deferred integrations")
                        for name, reason in DEFERRED.items():
                            print(f"{name:20} {reason}")
                    continue
                if command in DEFERRED:
                    print(f"{command} is deferred. {DEFERRED[command]}", file=sys.stderr)
                    continue
                if text in {"/sessions", "/sessions archived", "/resume"}:
                    if text == "/resume":
                        print("Add the session ID: /resume ID. These are your sessions:")
                    for item in request("/sessions?archived=true" if arg else "/sessions"):
                        print(item["id"], terminal_text(item.get("name", "")), item["status"], "revision", item["revision"])
                    continue
                body = {"command_id": uuid4().hex, "revision": revision}
                def manage(action, value=""):
                    return request(path + "/manage", {**body, "action": action, "value": value})

                if text in {"/new", "/fork"} or command in {"/side", "/resume"}:
                    if command == "/resume":
                        selected = request(session_path(arg))
                    elif command in {"/fork", "/side"}:
                        selected = manage("fork")
                    else:
                        selected = new_session(zone)
                    with lock:
                        if selected["id"] != state["id"] or selected["sequence"] >= state["sequence"]:
                            state = selected
                            journal_cursor = selected["sequence"]
                        print("Session", state["id"])
                        display(state)
                    if command == "/side" and arg:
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
                                    "plan_mode": bool(snap.get("plan_mode")), "approval_mode": mode_of(snap)})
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
                if command == "/pet":
                    if arg:
                        if arg not in {"cat", "dog", "off"}:
                            raise ValueError("Choose cat, dog or off.")
                        prefs = settings("display", "pet", arg)
                    print("Terminal pet:", prefs.get("pet", "off"), "(cat, dog, off)")
                    continue
                if command == "/edits":
                    view.diffs(request(path))
                    continue
                if command == "/attach":
                    sid = path.rsplit("/", 1)[-1]
                    if arg == "clear":
                        workspace.images.pop(sid, None)
                        print("Attached images removed.")
                    elif arg:
                        queued = workspace.attach(sid, arg)
                        print(f"Attached {terminal_text(queued[-1]['name'])} ({len(queued)} of 4). "
                              "It goes with your next message; /attach clear removes it.")
                    else:
                        queued = workspace.images.get(sid) or []
                        print("Attached to your next message: " + ", ".join(terminal_text(i["name"]) for i in queued)
                              if queued else "No images attached. Use /attach FILE.")
                    continue
                if command in {"/theme", "/tui", "/statusline"}:
                    setting = command[1:]
                    choices = {"theme": ("dark", "light", "plain"), "tui": ("inline", "fullscreen"),
                               "statusline": ("status", "revision", "session")}[setting]
                    if setting == "theme" and not arg:
                        # With no argument, /theme flips between the dark and light palettes.
                        arg = "light" if prefs.get("theme", "dark") != "light" else "dark"
                    if arg:
                        values = arg.split() if setting == "statusline" else [arg]
                        if not all(v in choices for v in values):
                            raise ValueError("Available choices: " + ", ".join(choices))
                        prefs = settings("display", setting, " ".join(values))
                        renderer = Renderer(theme=prefs.get("theme"))
                        view = TerminalView(renderer)
                        refresh_place()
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
                    if op == "save" and prompt and len(prompt) <= MAX_TURN_CHARACTERS and not prompt.startswith("/"):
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
                if command == "/tools" and arg in {"", "verbose"}:
                    tools = request("/tools?session=" + state["id"])
                    if arg:
                        output(tools)
                    for tool in [] if arg else tools:
                        print(tool["name"], tool["policy"], terminal_text(tool["description"]))
                    continue
                if text == "/steps":
                    replay_steps(request, path, output)
                    continue
                if command == "/skills":
                    found = request("/skills?detail=true&session=" + state["id"])
                    if arg:
                        from voice_agent.application.harness.retrieval import rank
                        action, _, query = arg.partition(" ")
                        entries = {s["name"]: s for s in found["skills"]}
                        if action == "info" and query in entries:
                            output(entries[query])
                        elif action == "search" and query:
                            hits = rank(query, ((n, s.get("description", "")) for n, s in entries.items()))
                            output([entries[name] for name in hits[:20]] or "No matching skills.")
                        else:
                            print("Check the skill name. Use /skills, /skills info NAME or /skills search WORDS.")
                        continue
                    names = [item["name"] + (" (project)" if item.get("origin") == "project" else "")
                             for item in found["skills"]]
                    print(terminal_text("\n".join(names)) or "No skills loaded. Add one with: novex skills add SOURCE")
                    if found.get("settings_error"):
                        print(terminal_text(found["settings_error"]))
                    continue
                if text == "/history":
                    print_history(request(path))
                    continue
                if command == "/model" and arg.split()[:1] == ["auto"]:
                    choice = (arg.split() + ["balanced"])[1]
                    latest = request(path)
                    updated = request(path + "/manage", {"command_id": uuid4().hex, "revision": latest["revision"],
                                                         "action": "routing", "value": choice})
                    observe(updated)
                    print(renderer.notice("ok", "Model routing: " + (updated.get("routing") or "configured order")))
                    continue
                if command == "/model":
                    profile = request("/configuration/model", {"model": arg}) if arg else request("/configuration")
                    print("Model:", terminal_text(profile.get("model") or "unconfigured"))
                    print("Fallbacks:", terminal_text(", ".join(profile.get("fallbacks", [])) or "none"))
                    continue
                if text == "/compact":
                    observe(request(path + "/compact", body), "context_compacted")
                    continue
                if command in {"/checkpoints", "/rewind"}:
                    turns = request(path + "/checkpoints")
                    if command == "/checkpoints" or not turns:
                        if not turns:
                            print("No file edits to rewind in this session. Shell commands are not tracked; use git for those.")
                        for row in turns:
                            files = ", ".join(f"{f['path']} ({f['change']})" for f in row["files"])
                            print(f"Request {row['turn']}: {terminal_text(row['prompt'])}\n  {terminal_text(files)}")
                        if turns:
                            print("Type /rewind N to restore the files to how they were before request N.")
                        continue
                    target = int(arg) if arg.isdigit() else turns[-1]["turn"]
                    observe(request(path + "/rewind", {**body, "turn": target}), "files_rewound")
                    print(f"Files restored to how they were before request {target}.")
                    continue
                if text == "/end":
                    observe(request(path + "/end", body))
                    break
                if text in {"/approve", "/skip", "/cancel", "/reconcile"}:
                    decide(text[1:], path)
                else:
                    if command in {"/ps", "/stop"}:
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
                    elif text.startswith("/") and not text.startswith("/tool ") and command not in {"/repo", "/verify", "/wiki", "/knowledge"}:
                        print("Unknown command or arguments. Use /help, or // to send a literal slash.", file=sys.stderr)
                        continue
                    sid = path.rsplit("/", 1)[-1]
                    if command in {"/tool", "/repo", "/verify", "/wiki", "/knowledge"}:
                        payload = text
                    else:
                        payload = workspace.compose(sid, text)
                    body["text"] = payload
                    chat = not command.startswith("/") or command.startswith("//")
                    if chat and workspace.images.get(sid):
                        body["images"] = [{"media_type": i["media_type"], "data": i["data"]}
                                          for i in workspace.images[sid]]
                    if command == "/knowledge" or chat:
                        receipt = submit_chat_text(request, path, body, unacknowledged)
                    else:
                        receipt = request(path + "/turns", body)
                    observe(receipt)
                    if command not in {"/tool", "/repo"}:
                        workspace.mentions.pop(sid, None)
                    if "images" in body:
                        workspace.images.pop(sid, None)
            except KeyboardInterrupt:
                if not editor or interrupt(path):
                    break
            except (RuntimeError, OSError, ValueError, SubprocessError) as exc:
                if fancy():
                    print(renderer.notice("error", friendly_error(exc)), file=sys.stderr, flush=True)
                else:
                    print(terminal_text(exc), file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        stopped.set()
        if feed is not None:
            feed.close()
        reader.join(timeout=2)
        if fullscreen:
            print("\033[?1049l", end="", flush=True)
