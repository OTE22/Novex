"""Serve bounded local and remote sandbox jobs over MCP."""
import argparse
import asyncio

from mcp.server.fastmcp import FastMCP

from voice_agent.application.ports.sandbox import SandboxRunner
from voice_agent.domain.entities.sandbox_session import execute_job, job_id
from .docker_sandbox import docker_run, podman_run
from .guest import filenames
from .remote_sandbox import modal_run


class SandboxJobs:
    """Owns worker-local job handles, bounded concurrency, cancellation and recent results."""

    def __init__(self, run: SandboxRunner):
        self.run = run
        self.tasks = {}

    def start(self, source, outputs=()):
        filenames(outputs)
        if len(source.encode()) > 8000:
            raise ValueError("Sandbox job exceeds the 8000 byte limit.")
        if sum(not task.done() for task in self.tasks.values()) >= 4:
            raise ValueError("Worker capacity reached.")
        for key in list(self.tasks):
            if len(self.tasks) < 64:
                break
            if self.tasks[key].done():
                del self.tasks[key]
        key = job_id()
        self.tasks[key] = asyncio.create_task(execute_job(self.run, source, outputs))
        return key

    def status(self, key):
        task = self.tasks[key]
        if task.cancelled():
            return {"status":"cancelled"}
        return task.result() if task.done() else {"status":"running"}

    async def cancel(self, key):
        task = self.tasks[key]
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return self.status(key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["docker", "podman", "modal"], required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    service = FastMCP("isolated-worker", host="127.0.0.1", port=args.port, stateless_http=True, json_response=True)
    jobs = SandboxJobs({"docker": docker_run, "podman": podman_run, "modal": modal_run}[args.backend])

    @service.tool()
    async def run_python(source: str, outputs: list[str] | None = None) -> dict:
        """Run bounded Python in an isolated worker and return its text output."""
        key = jobs.start(source, outputs or [])
        return await jobs.tasks[key]

    @service.tool()
    async def start_python(source: str, outputs: list[str] | None = None) -> dict:
        """Start isolated Python in the background and return the job handle."""
        return {"job_id":jobs.start(source, outputs or [])}

    @service.tool()
    async def job_status(job_id: str) -> dict:
        """Read a previously started sandbox job's state and bounded output."""
        return jobs.status(job_id)

    @service.tool()
    async def cancel_job(job_id: str) -> dict:
        """Terminate a specific sandbox job and wait for cleanup."""
        return await jobs.cancel(job_id)

    service.run(transport="streamable-http")


if __name__ == "__main__":
    main()
