"""Headless, tool-driven agent. Business data belongs to the external tool provider."""
from dataclasses import asdict
import json
import logging
from time import monotonic
from threading import Lock

from voice_agent import DEFAULT_AGENT_NAME

from voice_agent.application.artifacts import extract_artifacts
from voice_agent.application.harness.compaction import compact_history
from voice_agent.application.harness.context_manager import build_messages
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.tool_executor import resolve_tool, validate_call
from voice_agent.application.use_cases.start_session import start_session
from voice_agent.application.use_cases.process_turn import process_turn
from voice_agent.application.use_cases.approve_action import decide_action
from voice_agent.application.use_cases.end_session import end_session
from voice_agent.application.use_cases.manage_session import manage_session
from voice_agent.domain.entities.agent_task import consume_step
from voice_agent.domain.value_objects.tool_call import ToolCall
from voice_agent.domain.value_objects.tool_result import record_result
from voice_agent.application.ports import LanguageModel, ToolRegistry
from voice_agent.domain import Conflict


def failure_types(exc):
    """Report nested transport failure classes without logging credentials or content."""
    if isinstance(exc, BaseExceptionGroup):
        return ", ".join(sorted({failure_types(item) for item in exc.exceptions}))
    return type(exc).__name__


class AgentHarness:
    """Coordinates model turns, tool policy, steering, durable approvals and results."""

    def __init__(self, store, registry: ToolRegistry, model: LanguageModel | None = None, skills=None, *, name=DEFAULT_AGENT_NAME):
        self.store = store
        self.registry = registry
        self.model = model
        self.skills = skills
        self.exporter = None
        self.channels = None
        self.redis = None
        self.retention_days = None
        self.report_dir = None
        self.name = name
        self.profile = {}

    def tools(self):
        return [asdict(tool) for tool in self.registry.discover().values()]

    def list_skills(self):
        return self.skills.names() if self.skills else []

    def compact(self, owner, sid, revision, key):
        def apply(state):
            check_revision(state, revision)
            if state["status"] in {"queued", "approved", "executing"}:
                raise Conflict("An agent step is running. Retry /compact after it finishes.")
            compact_history(state)
            return state, "context_compacted"
        return self.store.command(owner, sid, key, ["compact", sid, revision], apply)

    def start(self, owner, timezone_name, key):
        return start_session(self.store, owner, timezone_name, key)

    def end(self, owner, sid, revision, key):
        return end_session(self.store, owner, sid, revision, key)

    def get(self, owner, sid):
        return self.store.get(owner, sid)

    def sessions(self, owner, archived=False):
        return [s for s in self.store.sessions(owner) if bool(s.get("archived")) == archived]

    def manage(self, owner, sid, action, value, revision, key):
        return manage_session(self.store, owner, sid, action, value, revision, key)

    def events(self, owner, sid, after):
        return self.store.events(owner, sid, after)

    def turn(self, owner, sid, text, revision, key):
        return process_turn(self.store, owner, sid, text, revision, key)

    def decide(self, owner, sid, action, revision, key):
        return decide_action(self.store, owner, sid, action, revision, key)

    def _plan(self, owner, state, tools):
        continuation = None
        if state["direct"]:
            parts = state["history"][-1]["content"].split(maxsplit=2)
            if len(parts) < 2:
                raise ValueError("Use /tool NAME followed by a JSON object.")
            name = parts[1]
            arguments = json.loads(parts[2]) if len(parts) == 3 else {}
        else:
            if self.model is None:
                raise ValueError("Configure a language model or invoke an external tool using /tool NAME {}.")
            messages = build_messages(state, owner, self.store, self.skills, self.name)
            state.pop("fragment", None)
            state["streamed"] = False

            def emit(text):
                frame = {**state, "fragment": text, "streamed": True}
                if not self.store.advance(owner, frame, state["sequence"], "speech_segment"):
                    raise Conflict("Response superseded.")
                state.update(sequence=frame["sequence"], streamed=True)

            state["context_characters"] = len(json.dumps(messages, ensure_ascii=False))
            if hasattr(type(self.model), "respond_to_session"):
                reply = self.model.respond_to_session(messages, tools, emit, self.store, owner, state["id"])
            else:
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
                return "answered", None
            continuation = reply.get("_novex_continuation")
            name = calls[0]["function"]["name"]
            arguments = json.loads(calls[0]["function"]["arguments"])
        tool = tools.get(name)
        if not tool:
            raise ValueError(f"Tool is unavailable or unauthorized: {name}")
        validate_call(tool, arguments)
        consume_step(state)
        state["pending"] = ToolCall.propose(tool, arguments)
        state["status"] = "approved" if tool.policy == "read" else "awaiting_approval"
        state["message"] = "Reading from external tool." if tool.policy == "read" else "Review tool and arguments."
        return "tool_requested", continuation

    def dispatch_one(self, job=None):
        if job is None:
            job = self.store.next_job()
            if not job:
                return False
            owner, state = job
        else:
            owner, snapshot = job
            state = self.get(owner, snapshot["id"])
            if state["sequence"] != snapshot["sequence"]:
                return False
        if state["status"] not in {"queued", "approved"}:
            return False
        expected = state["sequence"]
        artifacts = []
        attempted = False
        continuation = None
        started = monotonic()
        try:
            bind = getattr(self.registry, "for_session", None)
            registry = bind(owner, state["id"]) if bind else self.registry
            tools = {} if state.get("plan_mode") else registry.discover()
            if state.get("read_only"):
                tools = {name: tool for name, tool in tools.items() if tool.policy == "read"}
            if state["status"] == "queued":
                try:
                    kind, continuation = self._plan(owner, state, tools)
                finally:
                    expected = state["sequence"]
            else:
                call = state["pending"]
                tool = resolve_tool(tools, call)
                state.update(status="executing", message="External tool in progress.")
                if not self.store.advance(owner, state, expected, "tool_started"):
                    return True
                expected = state["sequence"]
                attempted = True
                if hasattr(registry, "invoke_with_progress"):
                    reporting = Lock()
                    def progress(child, phase):
                        nonlocal expected
                        with reporting:
                            state.setdefault("children", {})[f"{call['id']}/{child}"] = phase
                            if not self.store.advance(owner, state, expected, "subagent_" + phase):
                                raise Conflict("Delegation superseded.")
                            expected = state["sequence"]
                    result = registry.invoke_with_progress(tool, call["arguments"], progress)
                else:
                    result = registry.invoke(tool, call["arguments"])
                result, artifacts = extract_artifacts(result, call["id"])
                if artifacts:
                    state.setdefault("artifacts", []).extend(result["artifacts"])
                content = record_result(state, call, result)
                state.update(status="done" if state["direct"] else "queued", pending=None, message=content)
                kind = "tool_completed"
        except Exception as exc:
            # Connector failures may contain credentials or personal data in their URL/body.
            logging.getLogger(__name__).warning("Agent step failed (%s)", failure_types(exc))
            uncertain = attempted and call["policy"] == "confirm"
            message = "External outcome is uncertain. Check the provider before repeating this action." if uncertain else (
                str(exc) if isinstance(exc, ValueError) and not attempted else "External provider failed. Check its connection and configuration.")
            state.update(status="uncertain" if uncertain else "failed", message=message)
            kind = state["status"]
        state["last_step_ms"] = round((monotonic() - started) * 1000, 1)
        if self.store.advance(owner, state, expected, kind, artifacts, continuation=continuation) and self.exporter:
            self.exporter.submit(state, kind)
        return True
