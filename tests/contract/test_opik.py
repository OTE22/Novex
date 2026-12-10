import json
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, Response

from tests.conftest import serve


def test_evaluation_exports_and_records_delivery(tmp_path):
    traces = []
    sink = FastAPI()

    @sink.post("/traces")
    def receive(body: dict):
        traces.extend(body["traces"])
        return Response(status_code=204)

    with serve(sink) as base:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"opik_endpoint": base + "/traces"}))
        report = tmp_path / "report.json"
        subprocess.run([sys.executable, "-m", "voice_agent.evaluation", "evals/regression/offline.json",
                        "--config", str(config), "--output", str(report)], check=True, timeout=30)
    saved = json.loads(report.read_bytes())
    assert saved["opik_export_complete"] is True
    assert len(traces) == len(saved["cases"])
    assert all(trace["output"]["passed"] for trace in traces)
    for case in json.loads(Path("evals/regression/offline.json").read_bytes()):
        assert case["prompt"] not in json.dumps(traces)
    assert {trace["metadata"]["session"] for trace in traces} == {row["session"] for row in saved["cases"]}


def test_unacknowledged_export_preserves_local_scores(tmp_path):
    sink = FastAPI()

    @sink.post("/traces")
    def unavailable():
        return Response(status_code=503)

    with serve(sink) as base:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"opik_endpoint": base + "/traces"}))
        report = tmp_path / "report.json"
        subprocess.run([sys.executable, "-m", "voice_agent.evaluation", "evals/regression/offline.json",
                        "--config", str(config), "--output", str(report)], check=True, timeout=30)
    saved = json.loads(report.read_bytes())
    assert saved["opik_export_complete"] is False
    assert all(row["passed"] for row in saved["cases"])
