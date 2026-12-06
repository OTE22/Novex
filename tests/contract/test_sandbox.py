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
