"""Bounded, asynchronous Opik export with metadata-only trace payloads."""
from datetime import datetime, timedelta, timezone
import logging
import os
from queue import Empty, Full, Queue
from threading import Event, Thread

import httpx

from voice_agent.infrastructure.mcp.registry import validate_endpoint


class OpikExporter:
    """Sends traces outside the agent loop and counts discarded spans on backpressure."""

    def __init__(self, endpoint):
        self.endpoint = validate_endpoint(endpoint)
        self.queue = Queue(maxsize=256)
        self.stop = Event()
        self.dropped = 0
        self.thread = Thread(target=self._export, daemon=True)

    def submit(self, state, kind):
        end = datetime.now(timezone.utc)
        start = end - timedelta(milliseconds=state.get("last_step_ms", 0))
        trace = {"name": kind, "project_name": "voice-agent", "start_time": start.isoformat(), "end_time":end.isoformat(),
                 "metadata": {"session": state["id"], "sequence": state["sequence"], "status": state["status"],
                              "usage":state.get("usage",{}), "tool":(state.get("pending") or {}).get("tool")}}
        self._put(trace)

    def evaluation(self, report):
        for case in report["cases"]:
            self._put({"name": "evaluation/" + case["case"], "project_name":"voice-agent-evaluations",
                       "start_time":report["evaluated_at"], "tags":["regression"],
                       "metadata":{"dataset":report["dataset_sha256"], "model":report["model"],
                                   "cohort":case.get("cohort"), "seconds":case["seconds"]},
                       "output":{"passed":case["passed"], "status":case["status"]}})

    def _put(self, trace):
        try:
            self.queue.put_nowait(trace)
        except Full:
            self.dropped += 1

    def _export(self):
        headers = {}
        if os.environ.get("OPIK_API_KEY"):
            headers["Authorization"] = os.environ["OPIK_API_KEY"]
        if os.environ.get("OPIK_WORKSPACE"):
            headers["Comet-Workspace"] = os.environ["OPIK_WORKSPACE"]
        with httpx.Client(timeout=3, headers=headers) as client:
            while not self.stop.is_set() or not self.queue.empty():
                try:
                    trace = self.queue.get(timeout=0.25)
                except Empty:
                    continue
                try:
                    client.post(self.endpoint, json={"traces": [trace]}).raise_for_status()
                except httpx.HTTPError:
                    self.dropped += 1
                    logging.getLogger(__name__).warning("Opik trace delivery failed.")
