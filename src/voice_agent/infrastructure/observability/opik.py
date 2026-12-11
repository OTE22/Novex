"""Bounded, asynchronous Opik export with metadata-only trace payloads."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
import os
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import time_ns
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx

from voice_agent.config import validate_endpoint
from voice_agent import DEFAULT_AGENT_NAME
from voice_agent.application.tool_activity import completed_tool, result_metrics
from voice_agent.application.artifacts import tool_payload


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


class OpikExporter:
    """Export turn traces, their native tool spans and acknowledged evaluation batches."""

    def __init__(self, endpoint, project=DEFAULT_AGENT_NAME):
        self.endpoint = validate_endpoint(endpoint)
        self.span_endpoint = spans_endpoint(self.endpoint)
        if not self.span_endpoint:
            logging.getLogger(__name__).warning("Opik tool spans require a traces/batch endpoint.")
        self.project = project
        self.queue = Queue(maxsize=256)
        self.stop = Event()
        self.dropped = 0
        self.thread = Thread(target=self._export, daemon=True)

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
        trace = {"name": kind, "project_name": self.project, "tags": ["runtime"], "thread_id": state["id"],
                 "start_time": start.isoformat(), "end_time": end.isoformat(),
                 "input": {"event": kind, "step": state.get("steps", 0), "tool": tool}, "output": output,
                 "metadata": {"session": state["id"], "sequence": state["sequence"], "status": state["status"],
                              "revision": state.get("revision"), "usage": state.get("usage", {}), "tool": tool}}
        now = time_ns()
        trace["id"] = opik_id(now, f"event/{state['id']}/{state['sequence']}")
        turn_start = state.get("turn_started_ns")
        turn_id = opik_id(turn_start, f"turn/{state['id']}/{turn_start}") if turn_start else None
        if kind != "turn_submitted" or not turn_id:
            self._put("traces", trace)
        if turn_id and (kind in {"turn_submitted", "answered", "failed", "cancelled", "uncertain"}
                        or (kind == "tool_completed" and state.get("direct"))):
            root = {"id": turn_id, "name": "Novex turn", "project_name": self.project, "thread_id": state["id"],
                    "tags": ["runtime", "turn"], "start_time": datetime.fromtimestamp(turn_start / 1e9, timezone.utc).isoformat(),
                    "input": {"event": "turn_submitted"}, "metadata": {"session": state["id"]}}
            if kind != "turn_submitted":
                root.update(end_time=end.isoformat(), output={"status": state["status"], "tool_steps": state.get("steps", 0)})
            self._put("traces", root)
        if kind == "tool_started" and self.span_endpoint and tool:
            span = {"id": opik_id(now, f"span/{pending['id']}/{state['sequence']}"), "trace_id": turn_id or trace["id"],
                    "project_name": self.project, "name": tool, "type": "tool", "start_time": end.isoformat(),
                    "tags": ["runtime", "tool"], "input": {"argument_count": len(pending["arguments"])},
                    "metadata": {"session": state["id"], "step": state.get("steps", 0), "call_id": pending["id"],
                                 "start_sequence": state["sequence"], "policy": pending["policy"]}}
            self._put("spans", span)
            return span

    def finish_tool(self, span, result, status):
        """Close the original attempt even when steering supersedes its journal update."""
        metrics = result_metrics(tool_payload(result))
        failed = status in {"failed", "uncertain"} or metrics.get("tool_error") or metrics.get("exit_code", 0) != 0
        outcome = "uncertain" if status == "uncertain" else ("error" if failed else "completed")
        closed = {**span, "end_time": datetime.now(timezone.utc).isoformat(), "output": {"outcome": outcome, **metrics}}
        if failed:
            closed["error_info"] = {"exception_type": "ToolError", "message": "Tool execution reported " + outcome + "."}
        self._put("spans", closed)

    def observe_child(self, parent, index, tool, arguments, invoke):
        """Trace a delegated read under its parent while preserving its result or exception."""
        now = time_ns()
        call_id = f"{parent['metadata']['call_id']}/{index}"
        span = {**parent, "id": opik_id(now, call_id), "parent_span_id": parent["id"], "name": tool.name,
                "start_time": datetime.now(timezone.utc).isoformat(), "input": {"argument_count": len(arguments)},
                "metadata": {**parent["metadata"], "call_id": call_id, "child": index, "policy": tool.policy}}
        self._put("spans", span)
        try:
            result = invoke(tool, arguments)
        except Exception:
            self.finish_tool(span, None, "failed")
            raise
        self.finish_tool(span, result, "done")
        return result

    def evaluation(self, report):
        """Wait for ingestion acknowledgments before the offline runner publishes its report."""
        cases = report["cases"]
        delivered = True
        timestamp = datetime.fromisoformat(report["evaluated_at"]).timestamp()
        with httpx.Client(timeout=12, headers=opik_headers()) as client:
            for start in range(0, len(cases), 100):
                traces = [{"id": opik_id(int(timestamp * 1e9), f"eval/{report['dataset_sha256']}/{case.get('session')}/{index}"),
                           "name": "evaluation/" + case["case"], "project_name": self.project,
                           "start_time": report["evaluated_at"], "tags": ["regression"],
                           "metadata": {"dataset": report["dataset_sha256"], "model": report["model"],
                                        "session": case.get("session"), "cohort": case.get("cohort"), "seconds": case["seconds"]},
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
                    if records:
                        self._send(client, endpoint, resource, list(records.values()))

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
