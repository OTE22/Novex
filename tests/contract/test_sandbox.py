"""Opt-in lifecycle contract against a locally provisioned Docker image."""
import asyncio
import os
import pytest

from voice_agent.infrastructure.sandbox.server import SandboxJobs, docker_run


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_DOCKER_IMAGE"), reason="requires local Docker sandbox image")
def test_sandbox_output_and_explicit_cancel(monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_SANDBOX_IMAGE", os.environ["HARNESS_TEST_DOCKER_IMAGE"])
    async def exercise():
        worker = SandboxJobs(docker_run)
        job = worker.start("print(sum(range(6)))")
        assert await worker.tasks[job] == {"status":"finished","output":"15\n","exit_code":0}
        report = worker.start("open('total.txt','w').write('42')", ["total.txt"])
        assert (await worker.tasks[report])["artifacts"] == [{"name":"total.txt","base64":"NDI="}]
        sleeping = worker.start("import time; time.sleep(10)")
        await asyncio.sleep(1)
        assert (await worker.cancel(sleeping))["status"] == "cancelled"
    asyncio.run(exercise())

@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_DOCKER_IMAGE"), reason="requires local Docker sandbox image")
def test_approved_mcp_dispatch_to_isolated_container(tmp_path, monkeypatch):
    import json
    from tests.conftest import serve
    from voice_agent.bootstrap import build_harness
    from voice_agent.infrastructure.sandbox.journal import JobJournal
    from voice_agent.infrastructure.sandbox.server import create_worker

    monkeypatch.setenv("VOICE_AGENT_SANDBOX_IMAGE", os.environ["HARNESS_TEST_DOCKER_IMAGE"])
    jobs = SandboxJobs(docker_run, JobJournal(tmp_path / "jobs.db"))
    with serve(create_worker(jobs).streamable_http_app()) as base:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"servers":{"worker":{"url":base+"/mcp",
            "tool_timeout_seconds":90, "tools":{"run_python":"confirm"}}}}))
        harness = build_harness(tmp_path,config)
        try:
            sid = harness.start("local","UTC","s")["id"]
            harness.turn("local", sid, '/tool worker__run_python {"source":"print(6 * 7)"}', 0, "t")
            harness.dispatch_one()
            proposal = harness.get("local",sid)
            assert proposal["status"] == "awaiting_approval" and not jobs.tasks
            harness.decide("local",sid,"approve",proposal["revision"],"yes")
            harness.dispatch_one()
            result = harness.get("local",sid)
            assert result["status"] == "done", result["message"]
            assert len(jobs.tasks) == 1
            job = jobs.status(next(iter(jobs.tasks)))
            assert job == {"status":"finished","exit_code":0,"output":"42\n"}
        finally:
            harness.store.close()
