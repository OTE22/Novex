"""Lifecycle hooks: ordered callbacks the harness runs at fixed points of a session.

Events
    session.start, session.end            a session was created or ended
    turn.start, turn.end                  a request was accepted / reached its final state (done, failed, ...)
    tool.before                           a tool call is about to be offered for approval; hooks may decide
    tool.after                            a tool call finished (result summary, never the full output)
    approval.requested                    a call now waits for a person
    compaction.before                     earlier context is about to be summarized
    subagent.start, subagent.stop         a delegated helper started or finished

Hooks run one at a time in registration order, as in OpenCode, and run in every permission mode, as in the
Claude Agent SDK. Only ``tool.before`` decides: a hook returns ``{"decision": "deny" | "ask" | "allow",
"reason": "..."}`` or nothing. The first deny stops the chain; otherwise any ask wins over allow. A hook that
fails, times out or answers nonsense *denies* the call (fail closed). For every other event a failing hook is
logged and ignored, so an observer can never break a session.

Hooks never receive secrets or file contents: payloads carry the session id, tool name, arguments the person
would see in the approval card, and status fields. A command hook is an operator-configured program
(AgentConfig.hooks) that receives the payload as JSON on stdin and answers JSON on stdout; exit code 2 denies
with stderr as the reason, as in Claude Code."""
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
import logging
import subprocess

EVENTS = ("session.start", "session.end", "turn.start", "turn.end", "tool.before", "tool.after",
          "approval.requested", "compaction.before", "subagent.start", "subagent.stop")
DECISIONS = ("deny", "ask", "allow")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Verdict:
    """The combined answer of the tool.before hooks: decision None means no hook had an opinion."""

    decision: str | None = None
    reason: str = ""
    source: str = ""


@dataclass
class Hook:
    event: str
    handler: object
    matcher: str = "*"
    name: str = ""


class HookError(RuntimeError):
    """A hook failed, timed out or answered something that is not a decision."""


class CommandHook:
    """Runs an operator's program with the payload as JSON on stdin; stdout JSON (or exit 2) is its answer."""

    def __init__(self, command, timeout=10.0, cwd=None):
        if not command or not all(isinstance(part, str) and part for part in command):
            raise ValueError("A command hook needs a program and its arguments as a list of strings.")
        self.command, self.timeout, self.cwd = list(command), float(timeout), cwd

    def __call__(self, payload):
        try:
            done = subprocess.run(self.command, input=json.dumps(payload), capture_output=True, text=True,
                                  timeout=self.timeout, cwd=self.cwd, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            raise HookError(f"timed out after {self.timeout:g}s") from exc
        except OSError as exc:
            raise HookError(f"could not start ({type(exc).__name__})") from exc
        if done.returncode == 2:
            return {"decision": "deny", "reason": (done.stderr or "").strip()[:500] or "Denied by hook."}
        if done.returncode != 0:
            raise HookError(f"exited with code {done.returncode}")
        out = (done.stdout or "").strip()
        if not out:
            return None
        try:
            return json.loads(out)
        except ValueError as exc:
            raise HookError("printed something that is not JSON") from exc

    def __repr__(self):
        return f"CommandHook({self.command[0]!r})"


@dataclass
class HookBus:
    """Keeps the registered hooks per event and runs them in order."""

    hooks: list = field(default_factory=list)

    def on(self, event, handler, *, matcher="*", name=""):
        """Register handler(payload) -> dict | None for event; matcher filters tool events by tool name."""
        if event not in EVENTS:
            raise ValueError(f"Unknown hook event {event!r}. Use one of: {', '.join(EVENTS)}.")
        hook = Hook(event, handler, matcher or "*", name or getattr(handler, "__name__", repr(handler)))
        self.hooks.append(hook)
        return hook

    def matching(self, event, payload):
        tool = payload.get("tool") or ""
        return [h for h in self.hooks if h.event == event and (h.matcher == "*" or fnmatchcase(tool, h.matcher))]

    def __bool__(self):
        return bool(self.hooks)

    def emit(self, event, payload):
        """Run the observers of a non-deciding event; failures are logged, never raised."""
        if event not in EVENTS or event == "tool.before":
            raise ValueError(f"emit() is for observing events, not {event!r}.")
        for hook in self.matching(event, payload):
            try:
                hook.handler({"event": event, **payload})
            except Exception as exc:
                log.warning("Hook %s on %s failed (%s)", hook.name, event, type(exc).__name__)

    def decide(self, payload):
        """Run the tool.before hooks in order and combine their answers (deny > ask > allow)."""
        verdict = Verdict()
        for hook in self.matching("tool.before", payload):
            try:
                answer = hook.handler({"event": "tool.before", **payload})
                if answer is not None and (not isinstance(answer, dict) or answer.get("decision") not in
                                           (*DECISIONS, None)):
                    raise HookError("answered without a deny, ask or allow decision")
            except Exception as exc:
                reason = str(exc) if isinstance(exc, HookError) else type(exc).__name__
                return Verdict("deny", f"The {hook.name} hook failed: {reason}.", hook.name)
            decision = (answer or {}).get("decision")
            reason = str((answer or {}).get("reason") or "")[:500]
            if decision == "deny":
                return Verdict("deny", reason or "Denied by hook.", hook.name)
            if decision == "ask" or (decision == "allow" and verdict.decision != "ask"):
                verdict = Verdict(decision, reason, hook.name)
        return verdict
