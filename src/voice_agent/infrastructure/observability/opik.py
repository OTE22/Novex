"""Bounded, asynchronous Opik export: turn traces with model-call and tool spans.

Payloads are metadata-only unless the operator enables content capture for a trusted (for example
self-hosted) Opik; then prompts, answers, tool arguments and results are included, bounded and with
secret-looking fields redacted."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import os
from queue import Empty, Full, Queue
import re
from threading import Event, Thread
from time import time_ns
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx

from voice_agent.config import validate_endpoint
from voice_agent import DEFAULT_AGENT_NAME
from voice_agent.application.tool_activity import completed_tool, result_metrics
from voice_agent.application.artifacts import tool_payload
from voice_agent.application.harness.retrieval import schema_size


def opik_id(nanoseconds, key):
    """Generate a repeatable RFC 9562 UUIDv7 for one timestamped telemetry record."""
    milliseconds = nanoseconds // 1_000_000
    entropy = int.from_bytes(sha256(key.encode()).digest()[:10], "big")
    return str(UUID(int=(milliseconds << 80) | (7 << 76) | ((entropy >> 62 & 0xfff) << 64)
                    | (2 << 62) | (entropy & ((1 << 62) - 1))))


def spans_endpoint(endpoint):
    url = urlsplit(endpoint)
    parts = url.path.rstrip("/").split("/")
    index = -2 if parts[-1] == "batch" and len(parts) >= 2 else -1
    if parts[index] == "traces":
        parts[index] = "spans"
        return urlunsplit(url._replace(path="/".join(parts)))
    return None


def opik_headers():
    headers = {}
    if os.environ.get("OPIK_API_KEY"):
        headers["Authorization"] = os.environ["OPIK_API_KEY"]
    if os.environ.get("OPIK_WORKSPACE"):
        headers["Comet-Workspace"] = os.environ["OPIK_WORKSPACE"]
    return headers


SECRET_KEY = re.compile(r"(?i)(pass(word)?|secret|token|api[_-]?key|authorization|cookie|credential|private[_-]?key)")
TEXT_LIMIT = 4000
MESSAGE_LIMIT = 24


# Common credential formats, masked wherever they appear in captured text.
SECRET_VALUE = re.compile(r"(?i)\b(?:bearer\s+[A-Za-z0-9._~+/=-]{8,}|(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}"
                          r"|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})")


def bounded(value, depth=0):
    """A JSON-safe copy for content capture: long text cut, deep or large structures trimmed, secrets redacted."""
    if isinstance(value, str):
        stripped = value.strip()
        if depth < 6 and stripped[:1] in "{[" and len(stripped) < 200000:
            # Tool-call arguments arrive as JSON text; redact their fields like any other structure.
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                return bounded(json.dumps(bounded(parsed, depth + 1), ensure_ascii=False), 6)
        value = SECRET_VALUE.sub("[redacted]", value)
        return value if len(value) <= TEXT_LIMIT else value[:TEXT_LIMIT] + f"… [{len(value) - TEXT_LIMIT} more characters]"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if depth >= 6:
        return "[nested data omitted]"
    if isinstance(value, dict):
        return {str(k): "[redacted]" if SECRET_KEY.search(str(k)) else bounded(v, depth + 1)
                for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        items = [bounded(v, depth + 1) for v in list(value)[:50]]
        return items + ([f"[{len(value) - 50} more items]"] if len(value) > 50 else [])
    return bounded(str(value), depth)


def iso(nanoseconds):
    return datetime.fromtimestamp(nanoseconds / 1e9, timezone.utc).isoformat()


class OpikExporter:
    """Export turn traces with a span for every model call and tool call, plus acknowledged evaluation batches.

    Journal sequences identify committed events. Independent invocations get fresh IDs even
    when the wall clock repeats. Updates and delivery retries keep the original span ID.

    Records wait in a bounded queue; while Opik is unreachable the exporter keeps the pending batch and
    retries with backoff instead of discarding it, and drops only when the queue overflows or Opik rejects
    a record outright.
    """

    def __init__(self, endpoint, project=DEFAULT_AGENT_NAME, content=False):
        self.endpoint = validate_endpoint(endpoint)
        self.span_endpoint = spans_endpoint(self.endpoint)
        if not self.span_endpoint:
            logging.getLogger(__name__).warning("Opik model and tool spans require a traces/batch endpoint.")
        self.project = project
        self.content = bool(content)
        self.queue = Queue(maxsize=4096)
        self.stop = Event()
        self.dropped = 0
        # Release digests from release_versions(); every trace carries them for regression analysis.
        self.versions = {}
        self.thread = Thread(target=self._export, daemon=True)

    @staticmethod
    def turn_id(state):
        turn_start = state.get("turn_started_ns")
        return opik_id(turn_start, f"turn/{state['id']}/{turn_start}") if turn_start else None

    def _span(self, state, name, kind, start_ns, key):
        """A span under the current turn's trace, or under its own trace when no turn is open."""
        span_id = opik_id(start_ns, key)
        trace_id = self.turn_id(state)
        if trace_id is None:
            trace_id = opik_id(start_ns, "trace/" + key)
            self._put("traces", {"id": trace_id, "name": name, "project_name": self.project, "thread_id": state["id"],
                                 "tags": ["runtime"], "start_time": iso(start_ns), "end_time": iso(time_ns()),
                                 "metadata": {"session": state["id"]}})
        return {"id": span_id, "trace_id": trace_id, "project_name": self.project, "name": name, "type": kind,
                "start_time": iso(start_ns), "tags": ["runtime", kind],
                "metadata": {"session": state["id"], "step": state.get("steps", 0)}}

    def knowledge_event(self, event, turn_started_ns):
        """Correlate job phases with the parent trace, using only identifiers and numbers."""
        if not self.span_endpoint:
            return
        now = time_ns()
        state = {"id": event.session, "turn_started_ns": turn_started_ns}
        span = self._span(state, "knowledge." + event.kind, "general", now, f"knowledge/{event.job}/{uuid4().hex}")
        span["metadata"].update(workspace=event.workspace.rsplit("-", 1)[-1], job=event.job, **event.metrics)
        self._put("spans", {**span, "end_time": iso(time_ns()), "output": event.metrics})

    def model_call(self, state, start_ns, call=None, reply=None, messages=None, error=None, purpose="turn"):
        """Record one model request as an LLM span: model, tokens, cost, latency, outcome and, if enabled, content."""
        if not self.span_endpoint:
            return None
        model = (call or {}).get("model") or "model"
        span = self._span(state, f"{purpose}: {model}", "llm", start_ns,
                          f"llm/{state['id']}/{purpose}/{uuid4().hex}")
        span["end_time"] = iso(time_ns())
        span["model"] = model
        if "/" in model:
            span["provider"] = model.split("/", 1)[0]
        calls = (reply or {}).get("tool_calls") or []
        answer = (reply or {}).get("content")
        output = {"tool_calls": [c.get("function", {}).get("name") for c in calls],
                  "answer_characters": len(answer) if isinstance(answer, str) else 0}
        span["metadata"].update(purpose=purpose, message_count=len(messages or []))
        if purpose == "turn":
            span["metadata"].update({k: v for k, v in state.get("retrieval", {}).items() if type(v) is int})
        if isinstance((reply or {}).get("images_viewed"), bool):
            # Screenshots were attached; whether the model that answered could actually view them.
            span["metadata"]["images_viewed"] = reply["images_viewed"]
        if call:
            span["usage"] = {"prompt_tokens": call.get("input", 0), "completion_tokens": call.get("output", 0),
                             "total_tokens": call.get("input", 0) + call.get("output", 0)}
            span["metadata"].update({k: call[k] for k in ("ms", "thinking_ms", "reasoning", "cached", "cost",
                                                          "cost_source", "free", "reported") if k in call})
            if isinstance(call.get("cost"), (int, float)):
                span["total_estimated_cost"] = call["cost"]
        if self.content and not state.get("compiled_selection") and "knowledge__" not in str(messages):
            span["input"] = {"messages": bounded((messages or [])[-MESSAGE_LIMIT:])}
            output["content"] = bounded(answer) if isinstance(answer, str) else None
            output["tool_calls"] = [bounded({"name": c.get("function", {}).get("name"),
                                             "arguments": c.get("function", {}).get("arguments")}) for c in calls]
        else:
            span["input"] = {"message_count": len(messages or [])}
        span["output"] = output
        if error is not None:
            span["error_info"] = {"exception_type": type(error).__name__,
                                  "message": "The model request failed." if not self.content else bounded(str(error))}
        self._put("spans", span)
        return span

    def rejected_tool(self, state, name, arguments, error):
        """Record a tool call the model proposed with invalid arguments; it never ran."""
        if not self.span_endpoint:
            return None
        now = time_ns()
        span = self._span(state, name, "tool", now, f"rejected/{state['id']}/{name}/{uuid4().hex}")
        span.update(end_time=iso(now), output={"outcome": "rejected"},
                    input=bounded({"arguments": arguments}) if self.content else {"argument_count": len(arguments or {})},
                    error_info={"exception_type": "InvalidToolCall",
                                "message": bounded(error) if self.content else "The model proposed invalid arguments."})
        span["metadata"]["rejected"] = True
        self._put("spans", span)
        return span

    def submit(self, state, kind):
        end = datetime.now(timezone.utc)
        elapsed = state.get("last_step_ms", 0) if kind in {"tool_requested", "tool_completed", "answered", "failed", "uncertain"} else 0
        start = end - timedelta(milliseconds=elapsed)
        pending = state.get("pending") or {}
        tool = pending.get("tool")
        output = {"status": state["status"]}
        if kind == "tool_completed":
            fn, result = completed_tool(state)
            tool = fn.get("name")
            output.update(result_metrics(result))
        if kind == "answered":
            output["answer_characters"] = len(state.get("message", ""))
        if kind == "session_rated" or kind.startswith("lesson_"):
            learning = state["learning_result"]
            output.update({k: learning[k] for k in ("rating", "reason", "facts") if k in learning})
            if learning.get("items"):
                item = learning["items"][0]
                output.update(lesson=item["id"], reason=item["reason"], checks=item["checks"])
            output["turn_trace_id"] = self.turn_id(state)
        trace = {"name": kind, "project_name": self.project, "tags": ["runtime"], "thread_id": state["id"],
                 "start_time": start.isoformat(), "end_time": end.isoformat(),
                 "input": {"event": kind, "step": state.get("steps", 0), "tool": tool}, "output": output,
                 "metadata": {"session": state["id"], "sequence": state["sequence"], "status": state["status"],
                              "revision": state.get("revision"), "usage": state.get("usage", {}), "tool": tool,
                              **self.versions}}
        now = time_ns()
        trace["id"] = opik_id(now, f"event/{state['id']}/{state['sequence']}")
        if state.get("last_routing"):
            trace["metadata"]["routing"] = state["last_routing"]
        turn_start = state.get("turn_started_ns")
        turn_id = opik_id(turn_start, f"turn/{state['id']}/{turn_start}") if turn_start else None
        if kind == "turn_submitted" and state.get("superseded_turn"):
            prior = state["superseded_turn"]
            self._put("traces", {"id": self.turn_id({"id": state["id"], "turn_started_ns": prior}),
                       "name": "Novex turn", "project_name": self.project, "thread_id": state["id"],
                       "tags": ["runtime", "turn"], "start_time": iso(prior), "end_time": iso(turn_start),
                       "output": {"status": "superseded"}, "metadata": {"session": state["id"]}})
        if turn_id and self.span_endpoint and kind in {"approved", "cancelled", "action_declined", "outcome_reconciled"}:
            decision = state.get("last_decision") or {}
            if decision.get("action") and decision.get("call_id"):
                event = self._span(state, "approval/" + decision["action"], "general", now,
                                   f"decision/{state['id']}/{state['sequence']}")
                event["metadata"].update(decision)
                event.update(end_time=iso(now), output={"status": state["status"]})
                self._put("spans", event)
        if kind != "turn_submitted" or not turn_id:
            self._put("traces", trace)
        if turn_id and (kind in {"turn_submitted", "answered", "failed", "cancelled", "uncertain", "evaluation_stopped", "session_ended"}
                        or (kind in {"tool_completed", "action_declined"} and state.get("direct")
                            and state["status"] == "done")):
            root = {"id": turn_id, "name": "Novex turn", "project_name": self.project, "thread_id": state["id"],
                    "tags": ["runtime", "turn"], "start_time": datetime.fromtimestamp(turn_start / 1e9, timezone.utc).isoformat(),
                    "input": {"event": "turn_submitted"}, "metadata": {"session": state["id"]}}
            if kind != "turn_submitted":
                root.update(end_time=end.isoformat(), output={"status": state["status"], "tool_steps": state.get("steps", 0)})
            self._put("traces", root)
        if kind == "tool_started" and self.span_endpoint and tool:
            span = {"id": opik_id(now, f"span/{state['id']}/{pending['id']}/{state['sequence']}"),
                    "trace_id": turn_id or trace["id"],
                    "project_name": self.project, "name": tool, "type": "tool", "start_time": end.isoformat(),
                    "tags": ["runtime", "tool"],
                    "input": (bounded({"arguments": pending["arguments"]}) if self.content and not tool.startswith("knowledge__")
                              else {"argument_count": len(pending["arguments"])}),
                    "metadata": {"session": state["id"], "step": state.get("steps", 0), "call_id": pending["id"],
                                 "start_sequence": state["sequence"], "policy": pending["policy"],
                                 "boundary": pending.get("boundary"), "delegation_id": pending.get("delegation_id"),
                                 "approval": pending.get("approval") or ("read" if pending["policy"] == "read" else "manual")}}
            self._put("spans", span)
            return span

    def finish_tool(self, span, result, status):
        """Close the original attempt even when steering supersedes its journal update."""
        metrics = result_metrics(tool_payload(result))
        failed = status in {"failed", "uncertain"} or metrics.get("tool_error") or metrics.get("exit_code", 0) != 0
        outcome = "uncertain" if status == "uncertain" else ("error" if failed else "completed")
        output = {"outcome": outcome, **metrics}
        if self.content and result is not None and not span.get("name", "").startswith("knowledge__"):
            output["result"] = bounded(tool_payload(result))
        closed = {**span, "end_time": datetime.now(timezone.utc).isoformat(), "output": output}
        if span.get("name") == "knowledge__inspect" and isinstance(result, dict) and result.get("action") != "explain":
            metadata = dict(span["metadata"])
            for kind in ("skill", "wiki"):
                stats = result.get(kind, {}).get("stats", {})
                metadata.update({kind + "_" + k: v for k, v in stats.items() if type(v) is int})
                metadata[kind + "_fallback"] = int(bool(stats.get("problem")))
            closed["metadata"] = metadata
        if failed:
            closed["error_info"] = {"exception_type": "ToolError", "message": "Tool execution reported " + outcome + "."}
        self._put("spans", closed)

    def observe_child(self, parent, index, tool, arguments, invoke):
        """Trace a delegated read, proposal or finding, including distinct calls within the same batch."""
        now = time_ns()
        call_id = f"{parent['metadata']['call_id']}/{index}/{uuid4().hex}"
        span = {**parent, "id": opik_id(now, call_id), "parent_span_id": parent["id"], "name": tool.name,
                "start_time": datetime.now(timezone.utc).isoformat(),
                "input": bounded({"arguments": arguments}) if self.content else {"argument_count": len(arguments)},
                "metadata": {**parent["metadata"], "call_id": call_id, "child": index, "policy": tool.policy}}
        self._put("spans", span)
        try:
            result = invoke(tool, arguments)
        except Exception:
            self.finish_tool(span, None, "failed")
            raise
        self.finish_tool(span, result, "done")
        return result

    def observe_child_model(self, parent, index, respond, messages, tools):
        """Trace a delegated assistant's model request under the delegation span."""
        start = time_ns()
        span = {**parent, "id": opik_id(start, f"{parent['id']}/{index}/llm/{uuid4().hex}"),
                "parent_span_id": parent["id"], "name": f"delegate {index}: model", "type": "llm",
                "start_time": iso(start), "metadata": {**parent["metadata"], "child": index, "purpose": "delegation"}}
        span["metadata"].update(tools_sent=len(tools), schema_characters=schema_size(tools),
                                message_characters=len(json.dumps(messages, ensure_ascii=False)))
        span["input"] = {"messages": bounded(messages[-MESSAGE_LIMIT:])} if self.content else {"message_count": len(messages)}
        try:
            reply = respond(messages, tools)
        except Exception as exc:
            self._put("spans", {**span, "end_time": iso(time_ns()), "output": {},
                                "error_info": {"exception_type": type(exc).__name__, "message": "The model request failed."}})
            raise
        calls = reply.get("tool_calls") or []
        answer = reply.get("content")
        output = {"tool_calls": [c.get("function", {}).get("name") for c in calls],
                  "answer_characters": len(answer) if isinstance(answer, str) else 0}
        if self.content:
            output["content"] = bounded(answer) if isinstance(answer, str) else None
        usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else None
        closed = {**span, "end_time": iso(time_ns()), "output": output}
        if usage:
            closed["usage"] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                               if isinstance(usage.get(k), int)}
        self._put("spans", closed)
        return reply

    def evaluation(self, report):
        """Wait for ingestion acknowledgments before the offline runner publishes its report."""
        cases = report["cases"]
        delivered = True
        timestamp = datetime.fromisoformat(report["evaluated_at"]).timestamp()
        with httpx.Client(timeout=12, headers=opik_headers()) as client:
            for start in range(0, len(cases), 100):
                traces = [{"id": opik_id(int(timestamp * 1e9), f"eval/{report['dataset_sha256']}/{case.get('session')}/{index}"),
                           "name": "evaluation/" + case["case"], "project_name": self.project,
                           "start_time": report["evaluated_at"], "end_time": report["evaluated_at"], "tags": ["regression"],
                           "thread_id": case.get("session"),
                           "metadata": {"dataset": report["dataset_sha256"], "model": report["model"],
                                        "session": case.get("session"), "cohort": case.get("cohort"), "seconds": case["seconds"],
                                        "turn_trace_id": case.get("turn_trace_id")},
                           "output": {"passed": case["passed"], "status": case["status"], "checks": case.get("checks", {})}}
                          for index, case in enumerate(cases[start:start + 100], start)]
                if not self._send(client, self.endpoint, "traces", traces):
                    delivered = False
                    logging.getLogger(__name__).warning("Opik evaluation batch was not acknowledged.")
        return delivered

    def _put(self, resource, record):
        try:
            self.queue.put_nowait((resource, record))
        except Full:
            if not self.dropped:
                logging.getLogger(__name__).warning("Opik export queue is full; new records are being dropped.")
            self.dropped += 1

    def _export(self):
        with httpx.Client(timeout=12, headers=opik_headers()) as client:
            while not self.stop.is_set() or not self.queue.empty():
                try:
                    item = self.queue.get(timeout=0.25)
                except Empty:
                    continue
                batch = [item]
                while len(batch) < 64:
                    try:
                        batch.append(self.queue.get_nowait())
                    except Empty:
                        break
                for resource, endpoint in (("traces", self.endpoint), ("spans", self.span_endpoint)):
                    # A completed snapshot supersedes an open snapshot of the same ID in this batch.
                    records = {record["id"]: record for kind, record in batch if kind == resource}
                    if records and endpoint:
                        self._deliver(client, endpoint, resource, list(records.values()))

    def _deliver(self, client, endpoint, resource, records):
        """Send one batch, holding it through an Opik outage with backoff; give up only on rejection or shutdown."""
        delay, warned = 1.0, False
        while True:
            try:
                client.post(endpoint, json={resource: records}).raise_for_status()
                if warned:
                    logging.getLogger(__name__).warning("Opik is reachable again; delivered held %s.", resource)
                return True
            except httpx.HTTPError as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                if (status is not None and status not in {408, 429} and status < 500) or self.stop.is_set():
                    self.dropped += len(records)
                    logging.getLogger(__name__).warning("Opik dropped %d %s (%s).", len(records), resource, type(exc).__name__)
                    return False
                if not warned:
                    logging.getLogger(__name__).warning("Opik is unreachable (%s); holding %d %s and retrying.",
                                                        type(exc).__name__, len(records), resource)
                    warned = True
                self.stop.wait(delay)
                delay = min(delay * 2, 30.0)

    def _send(self, client, endpoint, resource, records):
        for attempt in range(3):
            try:
                client.post(endpoint, json={resource: records}).raise_for_status()
                return True
            except httpx.HTTPError as exc:
                retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code in {408, 429} or exc.response.status_code >= 500
                if not retryable or attempt == 2:
                    self.dropped += len(records)
                    logging.getLogger(__name__).warning("Opik dropped %d %s (%s).", len(records), resource, type(exc).__name__)
                    return False
                self.stop.wait(0.25 * (attempt + 1))
