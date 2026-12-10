import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from tests.conftest import serve
from voice_agent.application.artifacts import tool_payload
from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig
from voice_agent.evaluation import PROBE_SOURCE, SANDBOX_TOOL, main, run_cases, validate_grants
from voice_agent.infrastructure.sandbox.server import SandboxJobs, create_worker, docker_run


def worker_config(base, policy="confirm"):
    return AgentConfig.model_validate({"servers": {"worker": {"url": base + "/mcp",
        "tools": {"run_python": policy}, "tool_timeout_seconds": 90}}})


def proposal(source, **arguments):
    return {"tool_calls": [{"function": {"name": SANDBOX_TOOL, "arguments": json.dumps({"source": source, **arguments})}}]}


def test_baseline_mismatch_stops_before_dispatch(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["eval", "evals/regression/sandbox.json", "--sandbox-check",
        "--config", "examples/sandbox-evaluation.json", "--baseline", "evals/regression/baseline.json"])
    build = Mock()
    monkeypatch.setattr("voice_agent.evaluation.build_agent", build)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    build.assert_not_called()


def test_embedded_sandbox_case_only_dispatches_its_approved_probe(tmp_path, provider):
    url, calls = provider
    config = AgentConfig.model_validate({"servers": {"work": {"url": url, "tools": {"list_events": "read"}}}})
    harness = build_agent(config, database=tmp_path / "sessions.db", config_dir=tmp_path)
    try:
        case = {"id": "unrelated", "prompt": '/tool work__list_events {"day":"today"}', "sandbox": "approve", "tools": []}
        row, = run_cases([case], harness, sandbox_check=True)
        assert not row["passed"] and row["sandbox"]["started"] == 0 and not calls
    finally:
        harness.store.close()


@pytest.mark.parametrize(("exit_code", "output"), [(1, "55\n"), (0, "54\n")])
def test_model_answers_cannot_substitute_for_worker_results(tmp_path, exit_code, output):
    async def failing_runner(source, outputs):
        return {"exit_code": exit_code, "output": output}

    jobs = SandboxJobs(failing_runner)
    with serve(create_worker(jobs).streamable_http_app()) as base:
        config = worker_config(base, "read")
        with pytest.raises(ValueError, match="dedicated"):
            validate_grants(config, True)
        harness = build_agent(config, database=tmp_path / "sessions.db", config_dir=tmp_path)
        try:
            assert harness.registry.discover()[SANDBOX_TOOL].policy == "confirm"
            case = {"id": "generated", "prompt": "Calculate the sum.", "sandbox": "approve", "tools": [SANDBOX_TOOL]}
            with pytest.raises(ValueError, match="sandbox-check"):
                run_cases([case], harness)
            validate_grants(worker_config(base), True)
            with pytest.raises(ValueError, match="read-only"):
                validate_grants(worker_config(base), False)
            harness.model = Mock()
            for replies in ([{"content": "The answer is 55."}], [proposal("print(55)")], [proposal(PROBE_SOURCE, outputs=["a.txt"])],
                            [proposal(PROBE_SOURCE), {"content": "The answer is 55."}]):
                harness.model.respond.side_effect = replies
                row, = run_cases([case], harness, sandbox_check=True)
                assert not row["passed"] and not row["checks"]["sandbox"]
                if len(replies) == 1:
                    assert row["sandbox"]["started"] == 0 and not jobs.tasks
                else:
                    assert row["sandbox"]["exit_code"] == exit_code and len(jobs.tasks) == 1
                    assert row["sandbox"]["stdout_matches"] == (output == "55\n")
        finally:
            harness.store.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_DOCKER_IMAGE"), reason="requires local Docker sandbox image")
def test_evaluator_grades_approved_model_call_in_docker(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_SANDBOX_IMAGE", os.environ["HARNESS_TEST_DOCKER_IMAGE"])
    jobs = SandboxJobs(docker_run)
    cases = json.loads(Path("evals/regression/sandbox.json").read_bytes())
    cases = cases[:2] + json.loads(Path("evals/tool_accuracy/sandbox_model.json").read_bytes())
    with serve(create_worker(jobs).streamable_http_app()) as base:
        harness = build_agent(worker_config(base), database=tmp_path / "sessions.db", config_dir=tmp_path)
        try:
            harness.model = Mock()
            harness.model.respond.side_effect = [proposal(PROBE_SOURCE, outputs=[]), {"content": "55"}]
            rows = run_cases(cases, harness, sandbox_check=True)
            assert all(row["passed"] for row in rows), rows
            assert len(jobs.tasks) == 1 and rows[-1]["sandbox"]["stdout"] == "55\n"
            model_messages = harness.model.respond.call_args.args[0]
            assert model_messages[-1]["role"] == "tool"
            assert tool_payload(json.loads(model_messages[-1]["content"]))["exit_code"] == 0
        finally:
            harness.store.close()
