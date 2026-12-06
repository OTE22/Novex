"""Headless, tool-driven agent. Business data belongs to the external tool provider."""
from dataclasses import asdict
import json
import logging
from uuid import uuid4
from time import monotonic
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator
from referencing import Registry

from voice_agent.application.artifacts import extract_artifacts
from voice_agent.application.compaction import context_messages
from voice_agent.application.ports import LanguageModel, ToolRegistry
from voice_agent.domain import Conflict


def validate_call(tool, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    validator = Draft202012Validator(tool.schema, registry=Registry())
    error = next(validator.iter_errors(arguments), None)
    if error:
        raise ValueError(f"Invalid tool arguments at {error.json_path} ({error.validator}).")


class AgentHarness:
    """Coordinates model turns, tool policy, steering, durable approvals and results."""

    def __init__(self, store, registry: ToolRegistry, model: LanguageModel | None = None, skills=None):
        self.store = store
        self.registry = registry
        self.model = model
        self.skills = skills
        self.exporter = None
        self.channels = None
        self.redis = None
        self.retention_days = None
        self.report_dir = None
        self.profile = {}

    def tools(self):
        return [asdict(tool) for tool in self.registry.discover().values()]

    def start(self, owner, timezone_name, key):
        try:
            ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use a valid IANA timezone.") from exc

        def create(_previous):
            return {"id": uuid4().hex, "timezone": timezone_name, "status": "ready",
                    "sequence": 0, "revision": 0, "history": [], "pending": None,
                    "message": "Ready.", "steps": 0}, "started"
        return self.store.command(owner, None, key, ["start", timezone_name], create)

    def get(self, owner, sid):
        return self.store.get(owner, sid)

    def sessions(self, owner):
        return self.store.sessions(owner)

    def events(self, owner, sid, after):
        return self.store.events(owner, sid, after)

    @staticmethod
    def _check(state, revision):
        if state["revision"] != revision:
            raise Conflict("Session changed. Review the current revision.")
        if state["status"] == "executing" and state["pending"]["policy"] == "confirm":
            raise Conflict("External action in flight. Wait for its outcome.")

    def turn(self, owner, sid, text, revision, key):
        def apply(state):
            self._check(state, revision)
            if not text.strip():
                raise ValueError("Enter an instruction.")
            state.pop("fragment", None)
            state["streamed"] = False
            state["history"].append({"role": "user", "content": text})
            state.update(revision=revision + 1, status="queued", pending=None, steps=0,
                         direct=text.startswith("/tool "), message="Processing turn.")
            return state, "turn_submitted"
        return self.store.command(owner, sid, key, ["turn", sid, text, revision], apply)

    def decide(self, owner, sid, action, revision, key):
        def apply(state):
            self._check(state, revision)
            if action == "approve" and state["status"] == "awaiting_approval":
                state.update(status="approved", message="Approved for external dispatch.")
            elif action == "cancel" and state["status"] in {"queued", "approved", "awaiting_approval", "executing"}:
                state.update(status="cancelled", pending=None, message="Cancelled before dispatch.")
            else:
                raise Conflict("Decision unavailable in this state.")
            return state, state["status"]
        return self.store.command(owner, sid, key, [action, sid, revision], apply)

    def _plan(self, owner, state, tools):
        if state["direct"]:
            parts = state["history"][-1]["content"].split(maxsplit=2)
            if len(parts) < 2:
                raise ValueError("Use /tool NAME followed by a JSON object.")
            name = parts[1]
            arguments = json.loads(parts[2]) if len(parts) == 3 else {}
        else:
            if self.model is None:
                raise ValueError("Configure a language model or invoke an external tool using /tool NAME {}.")
            messages = context_messages(state)
            notes = self.store.notes(owner)
            if notes:
                messages.insert(1, {"role": "user", "content": "My saved preferences: " + json.dumps(notes)})
            if self.skills:
                messages[0]["content"] += self.skills.instructions()
            state.pop("fragment", None)
            state["streamed"] = False

            def emit(text):
                frame = {**state, "fragment": text, "streamed": True}
                if not self.store.advance(owner, frame, state["sequence"], "speech_segment"):
                    raise Conflict("Response superseded.")
                state.update(sequence=frame["sequence"], streamed=True)

            state["context_characters"] = len(json.dumps(messages, ensure_ascii=False))
            reply = self.model.respond(messages, tools, emit)
            usage = reply.get("usage") or {}
            totals = state.setdefault("usage", {})
            for field in ("prompt_tokens", "completion_tokens", "total_tokens", "cost"):
                if isinstance(usage.get(field), (int, float)):
                    totals[field] = totals.get(field, 0) + usage[field]
            calls = reply.get("tool_calls") or []
            if not calls:
                answer = reply.get("content")
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("Model returned an empty answer.")
                state["history"].append({"role": "assistant", "content": answer})
                state.update(status="done", message=answer)
                return "answered"
            name = calls[0]["function"]["name"]
            arguments = json.loads(calls[0]["function"]["arguments"])
        tool = tools.get(name)
        if not tool:
            raise ValueError(f"Tool is unavailable or unauthorized: {name}")
        validate_call(tool, arguments)
        if state["steps"] >= 8:
            raise ValueError("Turn budget exhausted after eight tool calls.")
        state["steps"] += 1
        state["revision"] += 1
        state["pending"] = {"tool": name, "arguments": arguments, "identity": tool.identity,
                            "id": uuid4().hex, "policy": tool.policy}
        state["status"] = "approved" if tool.policy == "read" else "awaiting_approval"
        state["message"] = "Reading from external tool." if tool.policy == "read" else "Review tool and arguments."
        return "tool_requested"

    def dispatch_one(self, job=None):
        job = job or self.store.next_job()
        if not job:
            return False
        owner, state = job
        expected = state["sequence"]
        artifacts = []
        attempted = False
        started = monotonic()
        try:
            tools = self.registry.discover()
            if state["status"] == "queued":
                try:
                    kind = self._plan(owner, state, tools)
                finally:
                    expected = state["sequence"]
            else:
                call = state["pending"]
                tool = tools.get(call["tool"])
                if not tool or tool.identity != call["identity"]:
                    raise ValueError("Tool configuration changed. Submit a fresh request.")
                validate_call(tool, call["arguments"])
                state.update(status="executing", message="External tool in progress.")
                if not self.store.advance(owner, state, expected, "tool_started"):
                    return True
                expected = state["sequence"]
                attempted = True
                result = self.registry.invoke(tool, call["arguments"])
                result, artifacts = extract_artifacts(result, call["id"])
                if artifacts:
                    state.setdefault("artifacts", []).extend(result["artifacts"])
                content = json.dumps(result, ensure_ascii=False, allow_nan=False)
                if len(content) > 12000:
                    content = content[:12000] + " [output truncated]"
                function = {"name": tool.name, "arguments": json.dumps(call["arguments"])}
                state["history"].extend([
                    {"role": "assistant", "tool_calls": [{"id": call["id"], "type": "function", "function": function}]},
                    {"role": "tool", "tool_call_id": call["id"], "content": content}])
                state.update(status="done" if state["direct"] else "queued", pending=None, message=content)
                kind = "tool_completed"
        except Exception as exc:
            # Connector failures may contain credentials or personal data in their URL/body.
            logging.getLogger(__name__).warning("Agent step failed (%s)", type(exc).__name__)
            uncertain = attempted and state["pending"]["policy"] == "confirm"
            message = "External outcome is uncertain. Check the provider before repeating this action." if uncertain else (
                str(exc) if isinstance(exc, ValueError) and not attempted else "External provider failed. Check its connection and configuration.")
            state.update(status="uncertain" if uncertain else "failed", message=message)
            kind = state["status"]
        state["last_step_ms"] = round((monotonic() - started) * 1000, 1)
        if self.store.advance(owner, state, expected, kind, artifacts) and self.exporter:
            self.exporter.submit(state, kind)
        return True
