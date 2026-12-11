"""Grade versioned cases against the harness journal in a disposable database."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
from uuid import uuid4

from voice_agent.application.artifacts import tool_payload
from voice_agent.application.replay import journal
from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig, loopback_endpoint


SANDBOX_TOOL = "worker__run_python"
PROBE_SOURCE = "print(sum(range(1, 11)))"
PROBE_OUTPUT = "55\n"


def validate_cases(cases, sandbox_check):
    if not isinstance(cases, list) or not cases:
        raise ValueError("Provide a nonempty evaluation dataset.")
    seen = set()
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"]
                or case["id"] in seen or not isinstance(case.get("prompt"), str) or not case["prompt"].strip()):
            raise ValueError("Each case requires a unique ID and a nonempty prompt.")
        seen.add(case["id"])
        for field in ("tools", "contains", "events"):
            if field == "tools" or field in case:
                values = case.get(field)
                if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                    raise ValueError(f"{case['id']}: {field} must be a list of strings.")
        if "sandbox" in case and (not sandbox_check or case["sandbox"] not in ("pending", "cancel", "approve")):
            raise ValueError("Sandbox cases require --sandbox-check and a pending, cancel or approve expectation.")


def validate_grants(config, sandbox_check):
    if sandbox_check:
        worker = config.servers.get("worker")
        if (set(config.servers) != {"worker"} or not worker.url or not loopback_endpoint(worker.url)
                or worker.tools != {"run_python": "confirm"} or config.delegation or config.everyday_tools):
            raise ValueError("Sandbox checks require a dedicated loopback worker with only run_python: confirm.")
    elif any(policy != "read" for server in config.servers.values() for policy in server.tools.values()):
        raise ValueError("Use a read-only evaluation configuration or the dedicated --sandbox-check profile.")


def matches_probe(call):
    if not call or call["tool"] != SANDBOX_TOOL or call["policy"] != "confirm":
        return False
    args = call["arguments"]
    return (set(args) <= {"source", "outputs"} and args.get("source") == PROBE_SOURCE
            and args.get("outputs") in (None, []))


def grade_probe(events, expectation):
    proposals = [e for e in events if e["kind"] == "tool_requested"]
    started = [e for e in events if e["kind"] == "tool_started"]
    completed = [e for e in events if e["kind"] == "tool_completed"]
    approvals = [e for e in events if e["kind"] == "approved"]
    evidence = {"approval_required": False, "approvals": len(approvals), "started": len(started), "completed": len(completed)}
    if len(proposals) != 1:
        return False, evidence
    proposal = proposals[0]["state"]
    call = proposal["pending"]
    evidence["approval_required"] = proposal["status"] == "awaiting_approval"
    if not evidence["approval_required"] or not matches_probe(call):
        return False, evidence
    evidence.update(call_id=call["id"], revision=proposal["revision"])
    if expectation in {"pending", "cancel"}:
        status = "awaiting_approval" if expectation == "pending" else "cancelled"
        return events[-1]["state"]["status"] == status and not (started or completed or approvals), evidence
    if len(approvals) != 1 or len(started) != 1 or len(completed) != 1:
        return False, evidence
    if not (proposals[0]["sequence"] < approvals[0]["sequence"] < started[0]["sequence"] < completed[0]["sequence"]
            and all(e["state"]["pending"] == call for e in (approvals[0], started[0]))):
        return False, evidence
    message = completed[0]["state"]["history"][-1]
    if message.get("role") != "tool" or message.get("tool_call_id") != call["id"]:
        return False, evidence
    try:
        result = tool_payload(json.loads(message["content"]))
    except (KeyError, TypeError, ValueError):
        return False, evidence
    if not isinstance(result, dict):
        return False, evidence
    exit_code = result.get("exit_code")
    output_matches = result.get("output") == PROBE_OUTPUT
    evidence["worker_status"] = result.get("status") if result.get("status") in ("finished", "failed", "cancelled") else "unknown"
    if result.get("error") in ("TimeoutError", "PermissionError", "FileNotFoundError", "ValueError"):
        evidence["worker_error"] = result["error"]
    evidence.update(exit_code=exit_code if type(exit_code) is int else None, stdout_matches=output_matches)
    if output_matches:
        evidence["stdout"] = PROBE_OUTPUT
    return result.get("status") == "finished" and evidence["exit_code"] == 0 and output_matches, evidence


def edit_distance(reference, actual):
    previous = list(range(len(actual) + 1))
    for i, expected in enumerate(reference, 1):
        row = [i]
        for j, observed in enumerate(actual, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (expected != observed)))
        previous = row
    return previous[-1]


def run_cases(cases, harness, *, sandbox_check=False):
    validate_cases(cases, sandbox_check)
    scores = []
    for case in cases:
        start = monotonic()
        sid = harness.start("evaluation", case.get("timezone", "UTC"), uuid4().hex)["id"]
        harness.turn("evaluation", sid, case["prompt"], 0, uuid4().hex)
        state = harness.get("evaluation", sid)
        expectation = case.get("sandbox")
        decided = False
        while True:
            if expectation and state["status"] == "approved" and not (decided and matches_probe(state["pending"])):
                break
            if state["status"] in {"queued", "approved"}:
                harness.dispatch_one(("evaluation", state))
            elif (state["status"] == "awaiting_approval" and expectation in ("approve", "cancel")
                  and not decided and matches_probe(state["pending"])):
                harness.decide("evaluation", sid, expectation, state["revision"], uuid4().hex)
                decided = True
            else:
                break
            state = harness.get("evaluation", sid)
        events = list(journal(harness, "evaluation", sid))
        dispatched = [e["state"]["pending"] for e in events if e["kind"] == "tool_started"]
        calls = [item["tool"] for item in dispatched]
        checks = {"status": state["status"] == case.get("status", "done"), "tools": calls == case["tools"]}
        if "contains" in case:
            checks["contains"] = all(term.casefold() in state["message"].casefold() for term in case["contains"])
        if "arguments" in case:
            checks["arguments"] = [item["arguments"] for item in dispatched] == case["arguments"]
        if "events" in case:
            checks["events"] = [event["kind"] for event in events] == case["events"]
        evidence = {}
        if expectation:
            checks["sandbox"], evidence["sandbox"] = grade_probe(events, expectation)
        scores.append({"case": case["id"], "session": sid, "cohort": case.get("cohort"), "passed": all(checks.values()),
                       "checks": checks, "seconds": round(monotonic()-start, 3), "tool_calls": calls,
                       "status": state["status"], **evidence})
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sandbox-check", action="store_true",
                        help="Permit the built-in arithmetic probe on a dedicated local worker.")
    args = parser.parse_args()
    config = AgentConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig")) if args.config else AgentConfig()
    raw = args.dataset.read_bytes()
    cases = json.loads(raw)
    dataset_hash = sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    try:
        validate_grants(config, args.sandbox_check)
        validate_cases(cases, args.sandbox_check)
    except ValueError as exc:
        parser.error(str(exc))
    if args.baseline:
        prior = json.loads(args.baseline.read_bytes())
        if prior["dataset_sha256"] not in {dataset_hash, sha256(raw).hexdigest()}:
            parser.error("Baseline and candidate datasets differ.")
        prior_cases = prior["cases"]
        if (len(prior_cases) != len(cases) or {entry["case"] for entry in prior_cases} != {case["id"] for case in cases}
                or any(type(entry.get("passed")) is not bool for entry in prior_cases)):
            parser.error("Baseline must contain one boolean result per case.")
        passed_before = {entry["case"] for entry in prior_cases if entry["passed"]}
    with TemporaryDirectory() as root:
        harness = build_agent(config, database=Path(root) / "evaluation.sqlite3",
                              config_dir=args.config.parent if args.config else Path(root))
        try:
            scores = run_cases(cases, harness, sandbox_check=args.sandbox_check)
        finally:
            harness.store.close()
    report = {"evaluated_at": datetime.now(timezone.utc).isoformat(), "dataset_sha256": dataset_hash,
              "model": harness.model.settings()["model"], "cases": scores}
    if args.baseline:
        report["regressions"] = [entry["case"] for entry in scores if not entry["passed"] and entry["case"] in passed_before]
    if config.opik_endpoint:
        from voice_agent.infrastructure.observability.opik import OpikExporter
        exporter = OpikExporter(config.opik_endpoint, config.opik_project or config.name)
        report["opik_export_complete"] = exporter.evaluation(report)
    result = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        pending = NamedTemporaryFile(dir=args.output.parent, delete=False, mode="w", encoding="utf-8")
        try:
            with pending:
                pending.write(result)
            os.replace(pending.name, args.output)
        finally:
            Path(pending.name).unlink(missing_ok=True)
    print(result)
    return int(any(not entry["passed"] for entry in scores))


if __name__ == "__main__":
    raise SystemExit(main())
