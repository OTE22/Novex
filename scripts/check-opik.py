"""Read back Novex evaluation results, turn traces and their spans from the configured Opik project."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

import httpx

from voice_agent.config import AgentConfig
from voice_agent.infrastructure.observability.opik import opik_headers, opik_id


def matches(case, evaluation, root, spans, project_id):
    """Compare the Opik response with the independent session evidence in the report."""
    if (evaluation.get("name") != "evaluation/" + case["case"]
            or evaluation.get("project_id") != project_id
            or evaluation.get("metadata", {}).get("turn_trace_id") != root["id"]
            or evaluation.get("output", {}).get("passed") != case["passed"]
            or root["id"] != case["turn_trace_id"] or not root.get("end_time")
            or root.get("output", {}).get("status") != case["status"]
            or root.get("project_id") != project_id):
        return False
    by_id = {span["id"]: span for span in spans}
    if any(s.get("trace_id") != root["id"] or not s.get("end_time")
           or (s.get("parent_span_id") and s["parent_span_id"] not in by_id) for s in spans):
        return False
    calls = [s for s in spans if s["type"] == "tool" and not s.get("parent_span_id")
             and s.get("output", {}).get("outcome") != "rejected"]
    if Counter(s["name"] for s in calls) != Counter(case["tool_calls"]):
        return False
    models = [s for s in spans if s["type"] == "llm"]
    children = [s for s in spans if s.get("parent_span_id")]
    if any(by_id[s["parent_span_id"]]["name"] != "delegate_research" for s in children):
        return False
    usage = case.get("usage", {})
    if (len(models) < usage.get("calls", 0)
            or sum(s["type"] == "llm" for s in children) < usage.get("helper_calls", 0)):
        return False
    helpers = case.get("helpers", {})
    if (sum(s["name"] in {"propose_create", "propose_edit"} for s in children) < helpers.get("proposals", 0)
            or sum(s["name"] == "share_finding" for s in children) < helpers.get("findings", 0)):
        return False
    gate = case.get("sandbox", {})
    decision = "approve" if gate.get("approvals") else "cancel" if case["status"] == "cancelled" else None
    if decision and not any(s["name"] == "approval/" + decision
                            and s["metadata"]["call_id"] == gate.get("call_id") for s in spans):
        return False
    if gate.get("started") and not any(s["metadata"]["call_id"] == gate.get("call_id") for s in calls):
        return False
    return True


def fetch(client, url, **params):
    result = client.get(url, params=params)
    if result.status_code == 404:
        return None
    result.raise_for_status()
    return result.json()


def check(client, api, report, index, project_name, seconds):
    case = report["cases"][index]
    turn = str(UUID(case["turn_trace_id"]))
    start = int(datetime.fromisoformat(report["evaluated_at"]).timestamp() * 1e9)
    key = opik_id(start, f"eval/{report['dataset_sha256']}/{case['session']}/{index}")
    deadline = monotonic() + seconds
    while True:
        evaluation = fetch(client, f"{api}/traces/{key}")
        root = fetch(client, f"{api}/traces/{turn}")
        if evaluation and root:
            project = str(UUID(root["project_id"]))
            details = fetch(client, f"{api}/projects/{project}")
            if not details or details["name"] != project_name:
                raise ValueError("The turn belongs to a different Opik project.")
            spans = []
            for page in range(1, 101):
                data = fetch(client, f"{api}/spans", project_id=project, trace_id=turn, size=100, page=page)
                if not data or not data.get("content"):
                    break
                spans.extend(data["content"])
                if len(spans) >= data["total"]:
                    break
            if matches(case, evaluation, root, spans, project):
                return len(spans)
        if monotonic() >= deadline:
            raise ValueError("Incomplete or mismatched evaluation, turn or spans.")
        sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--wait", type=int, default=15)
    args = parser.parse_args()
    config = AgentConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig"))
    endpoint = (config.opik_endpoint or "").rstrip("/").removesuffix("/batch")
    if not endpoint.endswith("/traces"):
        parser.error("Configure an Opik traces/batch endpoint.")
    api = endpoint.removesuffix("/traces")
    checked = failed = total = 0
    with httpx.Client(timeout=30, headers=opik_headers(), trust_env=False) as client:
        for path in args.reports:
            report = json.loads(path.read_bytes())
            for index, case in enumerate(report["cases"]):
                try:
                    total += check(client, api, report, index, config.opik_project or config.name, args.wait)
                    checked += 1
                except (KeyError, TypeError, ValueError, httpx.HTTPError) as exc:
                    failed += 1
                    print(path.name, case.get("case"), "unverified", type(exc).__name__, flush=True)
    print(f"Verified {checked} evaluations and turns with {total} spans. Unverified cases {failed}.")
    return int(bool(failed) or not checked)


if __name__ == "__main__":
    raise SystemExit(main())
