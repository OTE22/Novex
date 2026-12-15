"""Translate Novex session state into Agent Client Protocol messages. Pure functions, no I/O except reading a
local file's current text for a diff."""
import json
from pathlib import Path

from acp.schema import (AgentMessageChunk, AgentPlanUpdate, AvailableCommand, AvailableCommandInput,
                        ContentToolCallContent, Cost, PlanEntry, SessionInfoUpdate, UsageUpdate,
                        FileEditToolCallContent, PermissionOption, SessionMode, SessionModeState, TextContentBlock,
                        ToolCallLocation, ToolCallProgress, ToolCallStart, UnstructuredCommandInput, UserMessageChunk)

from voice_agent.presentation.cli.render import VERBS, badge_for

MODES = (
    ("manual", "Manual", "Every change and command waits for your approval."),
    ("accept-edits", "Accept edits", "File edits and named offline checks run without asking; other commands ask."),
    ("plan", "Plan", "Read-only research ending in a plan. Nothing is changed."),
    ("auto", "Auto", "Edits, offline checks and listed local tools run; scripts and sandbox execution still ask."),
)
KINDS = {"READ": "read", "SEARCH": "search", "EXEC": "execute", "EDIT": "edit", "AGENT": "think"}
# Commands the service itself runs; terminal-only ones (/theme, /exit...) have editor controls instead.
COMMANDS = (
    ("verify", "Run the project's configured checks in the Docker sandbox, or test a web page", "[URL]"),
    ("knowledge", "Search or manage the compiled knowledge of this project", "ACTION [ARGUMENTS]"),
    ("wiki", "Search or update the project wiki", "ACTION [ARGUMENTS]"),
    ("repo", "Share another folder or file with this session", "PATH"),
    ("tool", "Call one tool directly with JSON arguments", "NAME {JSON}"),
    ("rate", "Rate the last answer so Novex can propose a lesson", "good|fine|bad [REASON]"),
    ("learn", "Propose, test, approve or reject a lesson", "[REASON | test ID | approve ID | reject ID]"),
    ("reflect", "Show what happened in the last turn", ""),
    ("improvements", "List open and active lessons", ""),
    ("regressions", "Show recurring problems from recent ratings", ""),
    ("rollback", "Turn an active lesson off", "ID"),
    ("case", "Save the last request as a test case, list cases or remove one", "save [--contains TEXT] [--uses TOOL] | list | remove ID"),
)
FINISHED = {"ready", "done", "failed", "cancelled", "ended", "uncertain"}
BUSY = {"queued", "approved", "executing"}
OUTPUT_LIMIT = 4000


def mode_of(state):
    return "plan" if state.get("plan_mode") else state.get("approval_mode") or "manual"


def modes(state):
    return SessionModeState(current_mode_id=mode_of(state), available_modes=[
        SessionMode(id=mode, name=name, description=text) for mode, name, text in MODES])


def commands():
    return [AvailableCommand(name=name, description=text, input=AvailableCommandInput(
        root=UnstructuredCommandInput(hint=hint)) if hint else None) for name, text, hint in COMMANDS]


def tool_kind(name):
    return KINDS.get(badge_for(name), "other")


def target(arguments):
    """The most telling argument of a call, for its title."""
    for key in ("path", "command", "check", "query", "q", "url", "pattern", "source"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().splitlines()[0][:120]
    return ""


def title(name, arguments):
    label = VERBS.get(name) or name.replace("__", " · ")
    detail = target(arguments or {})
    return f"{label}: {detail}" if detail else label


def absolute(root, path):
    """The file's absolute path on this computer when the shared folder is local, else None."""
    if not root or not isinstance(path, str) or not path:
        return None
    candidate = Path(root) / path
    try:
        return str(candidate.resolve())
    except OSError:
        return str(candidate)


def locations(root, name, arguments):
    found = absolute(root, (arguments or {}).get("path")) if name.startswith("repo__") else None
    return [ToolCallLocation(path=found)] if found else None


def diff(root, name, arguments):
    """An editor diff for a file change, or None. Edits show the replaced fragment; writes the whole file."""
    path = absolute(root, arguments.get("path")) if name in {"repo__edit", "repo__write"} else None
    if not path:
        return None
    if name == "repo__edit":
        return FileEditToolCallContent(type="diff", path=path, old_text=arguments.get("old_text", ""),
                                       new_text=arguments.get("new_text", ""))
    try:
        old = Path(path).read_text(encoding="utf-8") if Path(path).is_file() else None
    except (OSError, UnicodeDecodeError):
        old = None
    return FileEditToolCallContent(type="diff", path=path, old_text=old, new_text=arguments.get("text", ""))


def text_content(text):
    return ContentToolCallContent(type="content", content=TextContentBlock(type="text", text=text))


def start(root, call, status="pending"):
    """The tool_call message announcing a proposal, with its diff when it changes a file."""
    name, arguments = call["tool"], call.get("arguments") or {}
    change = diff(root, name, arguments)
    return ToolCallStart(session_update="tool_call", tool_call_id=call["id"], title=title(name, arguments),
                         kind=tool_kind(name), status=status, content=[change] if change else None,
                         locations=locations(root, name, arguments), raw_input=arguments)


def outcome(content):
    """Status and visible text for a recorded tool result."""
    try:
        result = json.loads(content)
    except (TypeError, ValueError):
        result = content
    failed = isinstance(result, dict) and ("error" in result or result.get("passed") is False)
    if isinstance(result, dict) and result.get("declined"):
        return "failed", "Skipped: nothing was changed."
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2)
    if len(text) > OUTPUT_LIMIT:
        text = text[:OUTPUT_LIMIT] + f"\n… (+{len(text) - OUTPUT_LIMIT} characters)"
    return ("failed" if failed else "completed"), text


def finish(call_id, content):
    status, text = outcome(content)
    return ToolCallProgress(session_update="tool_call_update", tool_call_id=call_id, status=status,
                            content=[text_content(text)])


def results(history):
    """Tool call IDs with their recorded result text."""
    return {m["tool_call_id"]: m["content"] for m in history if m.get("role") == "tool" and m.get("tool_call_id")}


def permission_options(pending):
    """Choices Novex can honor. "Always" appears only when a permission mode would approve this kind of call."""
    options = [PermissionOption(option_id="approve", name="Allow", kind="allow_once")]
    upgrade = pending.get("upgrade")
    if upgrade:
        options.append(PermissionOption(option_id="upgrade", name=f"Allow and switch to {upgrade} mode",
                                        kind="allow_always"))
    options += [PermissionOption(option_id="skip", name="Skip this one", kind="reject_once"),
                PermissionOption(option_id="cancel", name="No, stop the task", kind="reject_once")]
    return options


def decision(response, options):
    """The Novex action for the editor's answer. Anything unrecognized or cancelled declines (skip), never approves."""
    chosen = getattr(getattr(response, "outcome", None), "option_id", None)
    known = {option.option_id for option in options}
    return chosen if chosen in known else "skip"


def stop_reason(state):
    if state.get("status") == "cancelled":
        return "cancelled"
    if state.get("budget_paused"):
        return "max_turn_requests"
    return "end_turn"


def closing_note(state):
    """Text the editor would otherwise miss when a turn ends without an answer."""
    status = state.get("status")
    if status == "failed":
        return f"The task failed: {state.get('message') or 'see the Novex log for details'}."
    if status == "uncertain":
        return ("An interrupted action may or may not have run. Check its result, then type /reconcile in the "
                "Novex terminal or use the review button in the web workspace.")
    return ""


def message_text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def replay(history, root=None):
    """The conversation as session/update messages, for session/load."""
    updates, done = [], results(history)
    for number, message in enumerate(history):
        role, text = message.get("role"), message_text(message)
        if role == "user" and text:
            updates.append(UserMessageChunk(session_update="user_message_chunk", message_id=f"m{number}",
                                            content=TextContentBlock(type="text", text=text)))
        elif role == "assistant":
            if text:
                updates.append(AgentMessageChunk(session_update="agent_message_chunk", message_id=f"m{number}",
                                                 content=TextContentBlock(type="text", text=text)))
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                proposal = {"id": call["id"], "tool": function.get("name", "tool"), "arguments": arguments}
                updates.append(start(root, proposal, "in_progress"))
                if call["id"] in done:
                    updates.append(finish(call["id"], done[call["id"]]))
    return updates


def prompt_text(blocks, buffers=None):
    """Plain text for a prompt: text as written, linked files by path, embedded files (an editor selection or
    open file) inline under their path. ``buffers`` holds linked files the editor supplied (with any unsaved
    changes), which are inlined too. Images travel separately; see prompt_images."""
    parts, files = [], []
    buffers = buffers or {}
    for block in blocks:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(block.text)
        elif kind == "resource_link":
            path = uri_path(block.uri)
            parts.append(f"@{path}")
            text = buffers.get(str(Path(path).resolve())) if path else None
            if text is not None:
                files.append(f"File {path} (as open in the editor, including unsaved changes):\n```\n{text.rstrip()}\n```")
        elif kind == "resource":
            text = getattr(block.resource, "text", None)
            if isinstance(text, str):
                files.append(f"File {uri_path(block.resource.uri)}:\n```\n{text.rstrip()}\n```")
            else:
                parts.append(f"@{uri_path(block.resource.uri)}")
    message = " ".join(part for part in parts if part).strip()
    return "\n\n".join(part for part in (message, *files) if part)


def prompt_images(blocks):
    """Attached pictures as the service expects them; unsupported image types are refused by the service."""
    return [{"media_type": block.mime_type, "data": block.data}
            for block in blocks if getattr(block, "type", None) == "image"]


def uri_path(uri):
    if uri.startswith("file://"):
        from urllib.parse import unquote, urlsplit
        path = unquote(urlsplit(uri).path)
        return path[1:] if len(path) > 2 and path[0] == "/" and path[2] == ":" else path
    return uri


def helper_activity(row):
    """What a helper is doing now, or how it ended, in a few words."""
    status = row.get("status")
    if status == "done":
        return "done"
    if status == "failed":
        return "failed: " + " ".join(str(row.get("error") or "see /subagents").split())[:80]
    if status == "cancelled":
        return "cancelled"
    doing = row.get("doing")
    if isinstance(doing, dict):
        label = VERBS.get(doing.get("tool")) or str(doing.get("tool") or "tool").replace("__", " · ")
        return f"{label} {doing.get('target') or ''}".strip()[:100]
    return "thinking…" if doing == "thinking" else "working"


def plan(state):
    """The latest delegation's helpers as the editor's plan: one entry per helper, or None without helpers."""
    rows = list((state.get("helpers") or {}).values())
    if not rows:
        return None
    latest = [row for row in rows if row.get("call") == rows[-1].get("call")]
    entries = []
    for row in latest:
        status = {"working": "in_progress", "queued": "pending"}.get(row.get("status"), "completed")
        role = row.get("role") or "helper"
        objective = " ".join(str(row.get("objective") or "").split())[:100]
        entries.append(PlanEntry(content=f"Helper {row.get('index', '?')} · {role}: {objective} — {helper_activity(row)}",
                                 priority="medium", status=status))
    return AgentPlanUpdate(session_update="plan", entries=entries)


def usage(state):
    """Context use for the editor's meter, when the model's window is known; with the session cost if priced."""
    context = state.get("context") or {}
    window = context.get("window_tokens")
    if not isinstance(window, int) or window <= 0:
        return None
    used = context.get("prompt_tokens") if context.get("source") == "tokens" else None
    used = used if isinstance(used, int) else round(float(context.get("used") or 0) * window)
    total = (state.get("usage") or {}).get("cost")
    cost = Cost(amount=round(total, 6), currency="USD") if isinstance(total, (int, float)) else None
    return UsageUpdate(session_update="usage_update", used=max(min(used, window), 0), size=window, cost=cost)


def session_title(state):
    name = state.get("name")
    return SessionInfoUpdate(session_update="session_info_update", title=name[:120]) if isinstance(name, str) and name else None


def linked_files(blocks, root):
    """Absolute paths of files the prompt links to inside the shared folder, for reading from the editor."""
    if not root:
        return []
    base, found = Path(root).resolve(), []
    for block in blocks:
        if getattr(block, "type", None) != "resource_link" or not str(block.uri).startswith("file://"):
            continue
        try:
            path = Path(uri_path(block.uri)).resolve()
        except OSError:
            continue
        if path.is_relative_to(base) and str(path) not in found:
            found.append(str(path))
    return found

