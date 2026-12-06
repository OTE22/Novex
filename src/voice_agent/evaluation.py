"""Run versioned regression cases with synthetic or explicitly configured read-only tools."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from voice_agent.application.harness import AgentHarness
from voice_agent.config import AgentConfig
from voice_agent.infrastructure.mcp.registry import MCPRegistry
from voice_agent.infrastructure.llm.chat import ChatModel
from voice_agent.infrastructure.persistence.sessions import SessionStore


def edit_distance(reference, actual):
    previous = list(range(len(actual) + 1))
    for i, expected in enumerate(reference, 1):
        row = [i]
        for j, observed in enumerate(actual, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (expected != observed)))
        previous = row
    return previous[-1]


def run_cases(cases, harness):
    scores = []
    for case in cases:
        start = monotonic()
        sid = harness.start("evaluation", case.get("timezone", "UTC"), uuid4().hex)["id"]
        harness.turn("evaluation", sid, case["prompt"], 0, uuid4().hex)
        while harness.dispatch_one():
            pass
        state = harness.get("evaluation", sid)
        calls = [e["state"]["pending"]["tool"] for e in harness.events("evaluation", sid, 0) if e["kind"] == "tool_started"]
        passed = state["status"] == case.get("status", "done") and calls == case["tools"]
        passed &= all(term.casefold() in state["message"].casefold() for term in case.get("contains", []))
        scores.append({"case": case["id"], "cohort": case.get("cohort"), "passed": passed,
                       "seconds": round(monotonic()-start, 3), "tool_calls": calls, "status": state["status"]})
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    config = AgentConfig.model_validate_json(args.config.read_bytes()) if args.config else AgentConfig()
    if any(policy != "read" for server in config.servers.values() for policy in server.tools.values()):
        parser.error("Use a dedicated read-only evaluation connector configuration.")
    raw = args.dataset.read_bytes()
    cases = json.loads(raw)
    with TemporaryDirectory() as root:
        harness = AgentHarness(SessionStore(Path(root) / "evaluation.sqlite3"), MCPRegistry(config.servers),
                               ChatModel(config.model) if config.model else None)
        try:
            scores = run_cases(cases, harness)
        finally:
            harness.store.close()
    report = {"evaluated_at": datetime.now(timezone.utc).isoformat(), "dataset_sha256": sha256(raw).hexdigest(),
              "model": config.model.model if config.model else None, "cases": scores}
    if args.baseline:
        prior = json.loads(args.baseline.read_bytes())
        if prior["dataset_sha256"] != report["dataset_sha256"]:
            parser.error("Baseline and candidate datasets differ.")
        passed_before = {entry["case"] for entry in prior["cases"] if entry["passed"]}
        report["regressions"] = [entry["case"] for entry in scores if not entry["passed"] and entry["case"] in passed_before]
    result = json.dumps(report, indent=2, ensure_ascii=False)
    if config.opik_endpoint:
        from voice_agent.infrastructure.observability.opik import OpikExporter
        exporter = OpikExporter(config.opik_endpoint)
        exporter.evaluation(report)
        exporter.stop.set()
        exporter.thread.start()
        exporter.thread.join(8)
        report["opik_export_complete"] = not exporter.thread.is_alive() and exporter.dropped == 0
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result, encoding="utf-8")
    print(result)
    return int(any(not entry["passed"] for entry in scores))


if __name__ == "__main__":
    raise SystemExit(main())
