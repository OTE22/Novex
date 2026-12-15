"""Grade versioned cases against the harness journal in a disposable database.

Besides tool and answer checks, a case can serve a fixture web page for browser testing, hand the agent a
fresh copy of a fixture project to change, and run that project's own tests afterwards. Those cases measure
the configured model, prompts and skills end to end, so they run only with ``--live``."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Thread
from time import monotonic
from uuid import uuid4

from voice_agent.application.artifacts import IMAGE_NAME, tool_payload
from voice_agent.application.harness.permission_modes import MODES
from voice_agent.application.replay import journal
from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig, VerifyConfig, loopback_endpoint


SANDBOX_TOOL = "worker__run_python"
PROBE_SOURCE = "print(sum(range(1, 11)))"
PROBE_OUTPUT = "55\n"
CHECK_SECONDS = 120
OUTPUT_TAIL = 2000
# Modes under which the session itself may run actions; only a --live run may grant them.
ACTING_MODES = {"accept-edits", "auto"}
LIVE_FIELDS = ("fixture", "workspace", "check")
# A case stops being dispatched after this many seconds; a case may set its own "seconds" up to the maximum.
CASE_SECONDS = 600
MAX_CASE_SECONDS = 3600
HELPER_CHECKS = {"min": int, "proposed": bool, "shared": bool, "final_check": bool}
FINAL_CHECK = "final check of the helpers' combined changes"
ERROR_CHARS = 300


def strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def fixture_dir(base, value):
    """A fixture directory named relative to the dataset, refusing paths that leave its folder."""
    root = Path(base).resolve()
    path = (root / value).resolve() if isinstance(value, str) and value else None
    if path is None or not path.is_relative_to(root) or not path.is_dir():
        raise ValueError(f"Fixture {value!r} must be a directory inside the dataset's folder.")
    return path


def validate_cases(cases, sandbox_check, live=False, base=Path(".")):
    if not isinstance(cases, list) or not cases:
        raise ValueError("Provide a nonempty evaluation dataset.")
    seen = set()
    for case in cases:
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"]
                or case["id"] in seen or not isinstance(case.get("prompt"), str) or not case["prompt"].strip()):
            raise ValueError("Each case requires a unique ID and a nonempty prompt.")
        seen.add(case["id"])
        name = case["id"]
        if "tools" not in case and "tools_include" not in case:
            raise ValueError(f"{name}: give tools (the exact calls) or tools_include (calls that must appear).")
        for field in ("tools", "tools_include", "tools_exclude", "contains", "excludes", "events"):
            if field in case and not strings(case[field]):
                raise ValueError(f"{name}: {field} must be a list of strings.")
        status = case.get("status", "done")
        if not (isinstance(status, str) or (strings(status) and status)):
            raise ValueError(f"{name}: status must be a status or a nonempty list of statuses.")
        if "mode" in case and case["mode"] not in MODES:
            raise ValueError(f"{name}: mode must be one of {', '.join(MODES)}.")
        if "screenshot" in case and type(case["screenshot"]) is not bool:
            raise ValueError(f"{name}: screenshot must be true or false.")
        if not live and (case.get("mode") in ACTING_MODES or any(field in case for field in LIVE_FIELDS)):
            raise ValueError(f"{name}: browser and coding cases act on pages and files; run them with --live.")
        for field in ("fixture", "workspace"):
            if field in case:
                fixture_dir(base, case[field])
        if "check" in case and ("workspace" not in case or not strings(case["check"]) or not case["check"]):
            raise ValueError(f"{name}: check is a command list that runs in the case's workspace copy.")
        if "restore" in case and ("workspace" not in case or not strings(case["restore"])):
            raise ValueError(f"{name}: restore lists workspace files to reset before the check.")
        if "sandbox" in case and (not sandbox_check or case["sandbox"] not in ("pending", "cancel", "approve")):
            raise ValueError("Sandbox cases require --sandbox-check and a pending, cancel or approve expectation.")
        if "seconds" in case and (type(case["seconds"]) is not int or not 1 <= case["seconds"] <= MAX_CASE_SECONDS):
            raise ValueError(f"{name}: seconds must be a whole number from 1 to {MAX_CASE_SECONDS}.")
        if "helpers" in case:
            team = case["helpers"]
            if (not isinstance(team, dict) or not team or set(team) - set(HELPER_CHECKS)
                    or any(type(team[key]) is not kind for key, kind in HELPER_CHECKS.items() if key in team)
                    or not 1 <= team.get("min", 1) <= 6):
                raise ValueError(f"{name}: helpers may set min (1-6) and proposed, shared, final_check (true or false).")
            if (team.get("proposed") or team.get("final_check")) and "workspace" not in case:
                raise ValueError(f"{name}: helpers propose changes and run checks only in a workspace case.")


def grade_helpers(state, events, expected):
    """Grade teamwork from the session: how many helpers answered, whether they shared findings, whether their
    proposals were queued as approval-gated changes and whether the final check completed successfully.
    A pending, skipped or failed check cannot prove the combined result. Evidence contains no file content."""
    rows = list((state.get("helpers") or {}).values())
    queued = {}
    for event in events:
        pending = event["state"].get("pending")
        if event["kind"] in {"tool_requested", "tool_started"} and isinstance(pending, dict):
            if isinstance(pending.get("proposed_by"), str) and pending.get("id"):
                queued.setdefault(pending["id"], pending)
    changes = [call for call in queued.values() if call["proposed_by"].startswith("helper ")]
    checks = [call for call in queued.values() if call["proposed_by"] == FINAL_CHECK and call["tool"] == "repo__verify"]
    completed = {result["id"]: result["passed"] for event in events if event["kind"] == "tool_completed"
                 and (result := event["state"].get("last_verification"))}
    passed = bool(checks) and all(completed.get(call["id"]) is True for call in checks)
    # Tie credit to distinct helpers in the same delegation. Two proposals or findings from
    # one helper cannot stand in for a second helper. Names and role labels are display only.
    answered = {(row.get("call"), row.get("index")) for row in rows if row.get("status") == "done"}
    authors = {(call.get("delegation_id"), call.get("helper_index")) for call in changes} & answered
    reporters = {(item.get("call"), item.get("helper")) for item in state.get("findings") or []} & answered
    evidence = {"count": len(rows), "answered": len(answered),
                "assigned_helpers": sum(row.get("assigned") is True for row in rows),
                "queued_helpers": len(authors), "sharing_helpers": len(reporters),
                "failed": sum(row.get("status") == "failed" for row in rows),
                "proposals": sum(row.get("proposed", 0) for row in rows if type(row.get("proposed")) is int),
                "proposing_helpers": sum(type(row.get("proposed")) is int and row["proposed"] > 0 for row in rows),
                "findings": len(state.get("findings") or []), "changes_queued": len(changes),
                "final_check": checks[-1]["arguments"].get("check") if checks else None,
                "final_check_passed": passed}
    stopped = sorted({row["stopped"] for row in rows if isinstance(row.get("stopped"), str)})
    if stopped:
        evidence["stopped"] = stopped
    seconds = [row["seconds"] for row in rows if isinstance(row.get("seconds"), (int, float))]
    if seconds:
        evidence["slowest_seconds"] = round(max(seconds), 1)
    minimum = expected.get("min", 1)

    def teams(members):
        counts = {}
        for call_id, _ in members:
            counts[call_id] = counts.get(call_id, 0) + 1
        return {call_id for call_id, count in counts.items() if count >= minimum}

    eligible = answered
    graded = {"min": bool(teams(eligible))}
    for key, contributors, seen in (("proposed", authors, changes), ("shared", reporters, evidence["findings"])):
        if expected.get(key) is True:
            eligible = eligible & contributors
            graded[key] = bool(teams(eligible))
        elif expected.get(key) is False:
            graded[key] = not seen
    if "final_check" in expected:
        verified = {call.get("delegation_id") for call in checks}
        graded["final_check"] = (passed and bool(teams(eligible) & verified)) if expected["final_check"] else not checks
    return all(graded.values()), {**evidence, "checks": graded}


def usage_evidence(state):
    """The session's model use for the report: calls (helpers' included), tokens and, when priced, the cost."""
    usage = state.get("usage") or {}
    evidence = {field: usage.get(field, 0) for field in ("calls", "input", "output")}
    if usage.get("helper_calls"):
        evidence["helper_calls"] = usage["helper_calls"]
    if isinstance(usage.get("cost"), (int, float)):
        evidence["cost_usd"] = round(usage["cost"], 6)
    if usage.get("unpriced_calls"):
        evidence["unpriced_calls"] = usage["unpriced_calls"]
    return evidence


def validate_grants(config, sandbox_check, live=False):
    """Refuse a profile whose actions could run unattended, unless the run is explicitly live.

    A live run uses the operator's real profile: the runner itself never approves a proposal, so only what
    a case's permission mode grants runs; every other confirm tool stops the case at its approval."""
    if live:
        if sandbox_check:
            raise ValueError("Use --live or --sandbox-check, not both.")
        return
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


class QuietHandler(SimpleHTTPRequestHandler):
    """Serves one fixture folder without writing a log line per request."""

    def log_message(self, *args):
        pass


def serve_fixture(stack, folder):
    """Serve a fixture folder on a free loopback port for the length of one case; returns its URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(folder)))
    Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}/"


def check_environment():
    """A minimal environment for fixture checks: the code under test was written by the model, so it gets
    no credentials from the evaluator's environment."""
    keep = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "PATHEXT")
    return {name: os.environ[name] for name in keep if name in os.environ} | {"PYTHONDONTWRITEBYTECODE": "1"}


def grading_config(case, image):
    """Turn a trusted dataset's argument list into one named, network-disabled Docker check."""
    command = shlex.join(["python" if part == "{python}" else part for part in case["check"]])
    return VerifyConfig(image=image, commands={"grade": command}, timeout_seconds=CHECK_SECONDS)


def run_check(case, source, copy, check_image=None):
    """Restore the fixture tests and grade the edited copy in the selected environment.

    A Docker grader is independent of tools the model can request. There is no host fallback when
    that grader is selected, including when the engine is unavailable or the check times out.
    """
    for name in case.get("restore", []):
        original = (source / name).resolve()
        target = copy / name
        if (not original.is_relative_to(source) or not original.is_file()
                or not target.resolve().is_relative_to(copy.resolve()) or target.is_symlink()):
            return False, {"error": f"Cannot restore {name}."}
        shutil.copyfile(original, target)
    if check_image is not None:
        from voice_agent.infrastructure.verification import DockerVerifier
        with TemporaryDirectory() as scratch:
            grader = DockerVerifier(grading_config(case, check_image), Path(scratch))
            result = grader.run(copy, {"check": "grade"})
        return result["passed"], {"environment": "docker", "exit_code": result.get("exit_code"),
            "output": result.get("output", "")[-OUTPUT_TAIL:], "sandbox": result.get("sandbox"),
            "timed_out": result.get("timed_out", False)}
    command = [sys.executable if part == "{python}" else part for part in case["check"]]
    try:
        done = subprocess.run(command, cwd=copy, env=check_environment(), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=CHECK_SECONDS, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, {"error": f"The check did not finish in {CHECK_SECONDS} seconds."}
    except OSError as exc:
        return False, {"error": type(exc).__name__}
    return done.returncode == 0, {"exit_code": done.returncode, "output": (done.stdout + done.stderr)[-OUTPUT_TAIL:]}


def prepare(harness, stack, case, base):
    """Start the case's session: copy and share its workspace, set its mode and fill in its prompt.

    A workspace belongs to the local operator because file sharing is an operator grant; the evaluation
    database is disposable and the shared folder is a temporary copy, never the operator's own files."""
    owner = "local" if "workspace" in case else "evaluation"
    prompt = case["prompt"]
    if "fixture" in case:
        prompt = prompt.replace("{url}", serve_fixture(stack, fixture_dir(base, case["fixture"])))
    state = harness.start(owner, case.get("timezone", "UTC"), uuid4().hex)
    sid, copy = state["id"], None
    if "workspace" in case:
        source = fixture_dir(base, case["workspace"])
        # On Windows a check's process can hold a file briefly; cleanup must not fail the case.
        copy = Path(stack.enter_context(TemporaryDirectory(ignore_cleanup_errors=True))) / source.name
        shutil.copytree(source, copy)
        state = harness.share_repository(owner, sid, str(copy), state["revision"], uuid4().hex)
        prompt = prompt.replace("{workspace}", str(copy))
    if "mode" in case:
        state = harness.manage(owner, sid, "mode", case["mode"], state["revision"], uuid4().hex)
    harness.turn(owner, sid, prompt, state["revision"], uuid4().hex)
    return owner, sid, copy


def validate_grading(cases, live, check_image):
    """Reject an invalid grading image before the first external model call."""
    if check_image is None:
        return
    if not live or not any("check" in case for case in cases):
        raise ValueError("--check-image requires --live and a dataset with workspace checks.")
    for case in cases:
        if "check" in case:
            grading_config(case, check_image)


def run_cases(cases, harness, *, sandbox_check=False, live=False, base=Path("."), check_image=None):
    """Run every case and grade it. A case that raises is reported as failed with its error type, so one
    broken case or provider outage never loses the other cases' results."""
    validate_cases(cases, sandbox_check, live, base)
    validate_grading(cases, live, check_image)
    scores = []
    for case in cases:
        start = monotonic()
        try:
            scores.append(run_case(case, harness, base, start, check_image))
        except Exception as exc:  # noqa: BLE001 - the report must survive any single case
            scores.append({"case": case["id"], "cohort": case.get("cohort"), "passed": False, "checks": {"ran": False},
                           "seconds": round(monotonic() - start, 3), "status": "error",
                           "error": f"{type(exc).__name__}: {' '.join(str(exc).split())[:ERROR_CHARS]}"})
    return scores


def run_case(case, harness, base, start, check_image=None):
    """Run one case to its end, its approval or its time limit, then grade it."""
    deadline = start + case.get("seconds", CASE_SECONDS)
    with ExitStack() as stack:
        owner, sid, copy = prepare(harness, stack, case, base)
        state = harness.get(owner, sid)
        expectation = case.get("sandbox")
        decided = False
        timed_out = False
        while True:
            if expectation and state["status"] == "approved" and not (decided and matches_probe(state["pending"])):
                break
            if state["status"] in {"queued", "approved"}:
                if monotonic() > deadline:
                    # The runner stops dispatching; the disposable session is left as it is.
                    timed_out = True
                    break
                harness.dispatch_one((owner, state))
            elif (state["status"] == "awaiting_approval" and expectation in ("approve", "cancel")
                  and not decided and matches_probe(state["pending"])):
                harness.decide(owner, sid, expectation, state["revision"], uuid4().hex)
                decided = True
            else:
                break
            state = harness.get(owner, sid)
        evidence = {}
        checks = {}
        if timed_out:
            checks["time"] = False
            evidence["timed_out_after"] = case.get("seconds", CASE_SECONDS)
        if "check" in case:
            checks["check"], evidence["check"] = run_check(
                case, fixture_dir(base, case["workspace"]), copy, check_image)
    events = list(journal(harness, owner, sid))
    dispatched = [e["state"]["pending"] for e in events if e["kind"] == "tool_started"]
    calls = [item["tool"] for item in dispatched]
    status = case.get("status", "done")
    checks["status"] = state["status"] in ([status] if isinstance(status, str) else status)
    if "tools" in case:
        checks["tools"] = calls == case["tools"]
    if "tools_include" in case:
        checks["tools_include"] = set(case["tools_include"]) <= set(calls)
    if "tools_exclude" in case:
        checks["tools_exclude"] = not set(case["tools_exclude"]) & set(calls)
    message = (state.get("message") or "").casefold()
    if "contains" in case:
        checks["contains"] = all(term.casefold() in message for term in case["contains"])
    if "excludes" in case:
        checks["excludes"] = not any(term.casefold() in message for term in case["excludes"])
    if "screenshot" in case:
        # The session's artifact list keeps every image a tool returned, even after compaction.
        shots = [item for item in state.get("artifacts", []) if isinstance(item, dict)
                 and isinstance(item.get("name"), str) and IMAGE_NAME.fullmatch(item["name"])]
        checks["screenshot"] = bool(shots) == case["screenshot"]
    if "arguments" in case:
        checks["arguments"] = [item["arguments"] for item in dispatched] == case["arguments"]
    if "events" in case:
        checks["events"] = [event["kind"] for event in events] == case["events"]
    if expectation:
        checks["sandbox"], evidence["sandbox"] = grade_probe(events, expectation)
    # Which models answered, and whether a model that received screenshots could view them.
    answered = []
    for event in events:
        last = event["state"].get("last_call")
        # Each journal event carries the session's latest call; an unchanged one is the same call again.
        if isinstance(last, dict) and (not answered or last != answered[-1]):
            answered.append(last)
    evidence["models"] = sorted({call["model"] for call in answered if call.get("model")})
    viewed = [call["images_viewed"] for call in answered if isinstance(call.get("images_viewed"), bool)]
    if viewed:
        evidence["images_viewed"] = any(viewed)
    if state["status"] == "awaiting_approval" and state.get("pending"):
        evidence["awaiting"] = state["pending"]["tool"]
    if "helpers" in case:
        checks["helpers"], evidence["helpers"] = grade_helpers(state, events, case["helpers"])
    evidence["usage"] = usage_evidence(state)
    if harness.exporter:
        evidence["turn_trace_id"] = harness.exporter.turn_id(state)
        if timed_out or state["status"] in {"awaiting_approval", "approved"}:
            harness.exporter.submit(state, "evaluation_stopped")
    return {"case": case["id"], "session": sid, "cohort": case.get("cohort"), "passed": all(checks.values()),
            "checks": checks, "seconds": round(monotonic()-start, 3), "tool_calls": calls,
            "status": state["status"], **evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sandbox-check", action="store_true",
                        help="Permit the built-in arithmetic probe on a dedicated local worker.")
    parser.add_argument("--require-opik", action="store_true",
                        help="Fail the run if either turn traces or evaluation scores cannot be delivered.")
    grading = parser.add_mutually_exclusive_group()
    grading.add_argument("--allow-host-check", action="store_true",
                         help="Explicitly allow a trusted dataset check to run model-edited code on this host.")
    grading.add_argument("--check-image", metavar="IMAGE",
                        help="Grade live workspace checks in a network-disabled Docker image instead of on the host.")
    parser.add_argument("--live", action="store_true",
                        help="Run browser and coding cases with your real profile; only each case's mode grants actions.")
    cassette = parser.add_mutually_exclusive_group()
    cassette.add_argument("--record", type=Path, metavar="FILE",
                          help="Save every model call and reply of this run to FILE for later --replay.")
    cassette.add_argument("--replay", type=Path, metavar="FILE",
                          help="Answer from a recorded FILE instead of a model: no network, keys or cost.")
    args = parser.parse_args()
    config = AgentConfig.model_validate_json(args.config.read_text(encoding="utf-8-sig")) if args.config else AgentConfig()
    raw = args.dataset.read_bytes()
    cases = json.loads(raw)
    dataset_hash = sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    try:
        validate_grants(config, args.sandbox_check, args.live)
        validate_cases(cases, args.sandbox_check, args.live, args.dataset.parent)
        validate_grading(cases, args.live, args.check_image)
        if any("helpers" in case for case in cases) and not config.delegation:
            raise ValueError("Teamwork cases need a profile with \"delegation\": true.")
        if args.require_opik and not config.opik_endpoint:
            raise ValueError("--require-opik needs an opik_endpoint.")
        if any("check" in case for case in cases) and not (args.check_image or args.allow_host_check):
            raise ValueError("Choose --check-image IMAGE or explicitly grant --allow-host-check for trusted code.")
    except ValueError as exc:
        parser.error(str(exc))
    exporter = None
    if config.opik_endpoint:
        from voice_agent.infrastructure.observability.opik import OpikExporter
        exporter = OpikExporter(config.opik_endpoint, config.opik_project or config.name, content=False)
        if args.require_opik and not exporter.span_endpoint:
            parser.error("--require-opik needs a traces or traces/batch endpoint with span support.")
    if args.baseline:
        prior = json.loads(args.baseline.read_bytes())
        if prior["dataset_sha256"] not in {dataset_hash, sha256(raw).hexdigest()}:
            parser.error("Baseline and candidate datasets differ.")
        prior_cases = prior["cases"]
        if (len(prior_cases) != len(cases) or {entry["case"] for entry in prior_cases} != {case["id"] for case in cases}
                or any(type(entry.get("passed")) is not bool for entry in prior_cases)):
            parser.error("Baseline must contain one boolean result per case.")
        passed_before = {entry["case"] for entry in prior_cases if entry["passed"]}
    # On Windows a browser server can hold its folder briefly after it stops; that must not lose the report.
    with TemporaryDirectory(ignore_cleanup_errors=True) as root:
        harness = build_agent(config, database=Path(root) / "evaluation.sqlite3",
                              knowledge_home=Path(root) / "knowledge",
                              config_dir=args.config.parent if args.config else Path(root))
        if harness.mcp_stdio:
            # Local tool servers (a test browser) keep their files in the disposable folder and stop afterwards.
            harness.mcp_stdio.workdir = Path(root) / "mcp"
        if config.verify and harness.chat_files:
            # As in the service: shared folders get repo__verify, so coding and team cases can run their checks.
            from voice_agent.infrastructure.verification import DockerVerifier
            harness.chat_files = type("VerifiedChatFiles", (harness.chat_files,),
                                      {"verifier": DockerVerifier(config.verify, Path(root) / "verify")})
        if args.record:
            from voice_agent.infrastructure.llm.cassette import RecordingModel
            harness.model = RecordingModel(harness.model, args.record)
        elif args.replay:
            from voice_agent.infrastructure.llm.cassette import ReplayModel
            harness.model = ReplayModel(args.replay)
        # The service runs a background exporter. This isolated CLI runtime owns its own exporter
        # and drains it before publishing the report. Evaluation traces always exclude content.
        if exporter and (args.live or args.sandbox_check or args.require_opik):
            harness.exporter = exporter
            exporter.versions = harness.release
            harness.store.on_command_committed = exporter.submit
            exporter.thread.start()
        try:
            scores = run_cases(cases, harness, sandbox_check=args.sandbox_check, live=args.live,
                               base=args.dataset.parent, check_image=args.check_image)
        finally:
            if harness.exporter:
                exporter.stop.set()
                exporter.thread.join(30)
            if harness.mcp_stdio:
                harness.mcp_stdio.close()
            harness.store.close()
    report = {"evaluated_at": datetime.now(timezone.utc).isoformat(), "dataset_sha256": dataset_hash,
              "model": harness.model.settings()["model"], "cases": scores}
    if args.baseline:
        report["regressions"] = [entry["case"] for entry in scores if not entry["passed"] and entry["case"] in passed_before]
        report["improvements"] = [entry["case"] for entry in scores if entry["passed"] and entry["case"] not in passed_before]
    if exporter:
        delivered = exporter.evaluation(report)
        if harness.exporter:
            report["opik_turns_complete"] = bool(
                exporter.span_endpoint and not exporter.thread.is_alive() and exporter.queue.empty()
                and not exporter.dropped and all(case.get("turn_trace_id") for case in scores))
        report["opik_export_complete"] = delivered and report.get("opik_turns_complete", True)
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
    return int(any(not entry["passed"] for entry in scores)
               or (args.require_opik and not report["opik_export_complete"]))


if __name__ == "__main__":
    raise SystemExit(main())
