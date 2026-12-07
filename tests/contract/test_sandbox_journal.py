import asyncio
from voice_agent.infrastructure.sandbox.journal import JobJournal
from voice_agent.infrastructure.sandbox.server import SandboxJobs


def test_worker_restart_retains_completed_and_fences_unknown(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    async def runner(source, outputs):
        return {"exit_code": 0, "output": "ok"}
    async def exercise():
        worker = SandboxJobs(runner, JobJournal(path))
        key = worker.start("pass")
        result = await worker.tasks[key]
        worker.journal.save("interrupted", {"status": "running"})
        restarted = SandboxJobs(runner, JobJournal(path))
        assert restarted.status(key) == result
        assert restarted.status("interrupted") == {"status": "uncertain"}
        assert await restarted.cancel(key) == result
    asyncio.run(exercise())
