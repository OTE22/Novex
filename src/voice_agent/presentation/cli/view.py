"""The terminal's UI layer: typed display events in, printed lines out. It never calls the service or the model."""
import json

from voice_agent.application.tool_activity import tool_payload


def session_edits(state, limit=10):
    """The session's completed file edits and writes, newest last, as (tool name, arguments) pairs."""
    calls = {}
    edits = []
    for message in state.get("history", []):
        for call in message.get("tool_calls", []) or []:
            calls[call.get("id")] = call.get("function", {})
        if message.get("role") != "tool":
            continue
        function = calls.get(message.get("tool_call_id"), {})
        name = function.get("name", "")
        if not name.endswith(("__edit", "__write")):
            continue
        try:
            result = tool_payload(json.loads(message.get("content") or "null"))
            arguments = json.loads(function.get("arguments") or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(result, dict) and (result.get("edited") or result.get("written")) and isinstance(arguments, dict):
            edits.append((name, arguments))
    return edits[-limit:]


class TerminalView:
    """Turns display events (thinking, tool start and end, diffs, approvals, answers, errors, status) into output.

    The interactive terminal feeds it from journal events and snapshots; the demo feeds it from a script. Both
    therefore exercise the same rendering, and neither puts agent logic in the UI."""

    def __init__(self, renderer, write=None):
        self.renderer = renderer
        self.write = write or (lambda text: print(text, flush=True))

    def emit(self, lines):
        printable = [line for line in lines if line]
        if printable:
            self.write("\n".join(printable))
        return printable

    def on_thinking(self, text):
        return self.emit(self.renderer.thinking_lines(text))

    def on_tool_start(self, name, arguments):
        return self.emit([self.renderer.tool_line(name, arguments or {})])

    def on_tool_end(self, name, arguments, result, ms=None):
        return self.emit(self.renderer.tool_card(name, arguments or {}, result, ms))

    def on_diff(self, path, old, new, start=None):
        renderer = self.renderer
        heading = renderer.pill("DIFF", "tool") + " " + renderer.paint(path, "bold")
        return self.emit(renderer.card(heading, renderer.diff_lines(old, new, path, start)))

    def on_approval(self, call, always=None):
        return self.emit(["", self.renderer.approval_card(call, always)])

    def on_answer(self, markdown, summary=""):
        return self.emit(["", self.renderer.answer(markdown), summary])

    def on_error(self, message, kind="error"):
        return self.emit([self.renderer.notice(kind, message)])

    def on_status(self, state, profile, badge=""):
        """The status bar text; the caller places it (bottom toolbar or a printed line)."""
        return self.renderer.footer(state, profile, badge)

    def journal(self, kind, current):
        """Lines for one journal event of a session snapshot; an empty list lets the snapshot itself be shown."""
        renderer = self.renderer
        pending = current.get("pending")
        if kind in {"tool_requested", "approved"} and pending and (kind == "approved" or current["status"] == "approved"):
            return [renderer.tool_line(pending["tool"], pending.get("arguments") or {})]
        if kind == "tool_started":
            return [""]
        if kind == "tool_completed":
            return renderer.result_lines(current)
        if kind == "tool_rejected":
            return renderer.rejected_lines(current)
        if kind and kind.startswith("subagent_"):
            return ["  " + renderer.paint(f"{renderer.branch}  subagent {kind.removeprefix('subagent_')}", "agent")]
        return []

    def diffs(self, state):
        """Every recorded edit of the session as diff cards, for /diff."""
        edits = session_edits(state)
        if not edits:
            return self.emit([self.renderer.notice("info", "No file edits in this session yet.")])
        lines = []
        for name, arguments in edits:
            renderer = self.renderer
            heading = renderer.badge(name) + " " + renderer.title(name, arguments)
            lines += renderer.card(heading, renderer.edit_rows(name, arguments, True))
        return self.emit(lines)
