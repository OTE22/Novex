"""Bounded, asynchronous Opik export with metadata-only trace payloads."""
from datetime import datetime, timedelta, timezone
import logging
import os
from queue import Empty, Full, Queue
from threading import Event, Thread

import httpx

from voice_agent.config import validate_endpoint


def opik_headers():
    headers = {}
    if os.environ.get("OPIK_API_KEY"):
        headers["Authorization"] = os.environ["OPIK_API_KEY"]
    if os.environ.get("OPIK_WORKSPACE"):
        headers["Comet-Workspace"] = os.environ["OPIK_WORKSPACE"]
    return headers


class OpikExporter:
    """Queues agent traces and records ingestion acknowledgments for evaluation batches."""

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
        """Wait for ingestion acknowledgments before the offline runner publishes its report."""
        cases = report["cases"]
        delivered = True
        with httpx.Client(timeout=12, headers=opik_headers()) as client:
            for start in range(0, len(cases), 100):
                traces = [{"name": "evaluation/" + case["case"], "project_name": "voice-agent-evaluations",
                           "start_time": report["evaluated_at"], "tags": ["regression"],
                           "metadata": {"dataset": report["dataset_sha256"], "model": report["model"],
                                        "session": case.get("session"), "cohort": case.get("cohort"), "seconds": case["seconds"]},
                           "output": {"passed": case["passed"], "status": case["status"], "checks": case.get("checks", {})}}
                          for case in cases[start:start + 100]]
                try:
                    client.post(self.endpoint, json={"traces": traces}).raise_for_status()
                except httpx.HTTPError:
                    delivered = False
                    logging.getLogger(__name__).warning("Opik evaluation batch was not acknowledged.")
        return delivered

    def _put(self, trace):
        try:
            self.queue.put_nowait(trace)
        except Full:
            self.dropped += 1

    def _export(self):
        with httpx.Client(timeout=3, headers=opik_headers()) as client:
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
