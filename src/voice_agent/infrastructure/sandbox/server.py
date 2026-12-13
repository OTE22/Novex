"""Serve bounded local and remote sandbox jobs over MCP."""
import argparse
import asyncio
from functools import partial
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from voice_agent.application.ports.sandbox import SandboxRunner
from voice_agent.domain.entities.sandbox_session import execute_job, job_id
from .docker_sandbox import docker_run, oci_bash, podman_run
from .guest import filenames
from .journal import JobJournal
from voice_agent.infrastructure.workers.lease import dispatcher_lease
from .remote_sandbox import modal_bash, modal_run
from .workspace import AgentWorkspace
from .workspace_tools import install_workspace


class SandboxJobs:
    """Owns worker-local job handles, bounded concurrency, cancellation and recent results."""

    def __init__(self, run: SandboxRunner, journal=None):
        self.journal = journal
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
        if self.journal:
            self.journal.save(key, {"status": "running"})

        async def execute():
            result = await execute_job(self.run, source, outputs)
            if self.journal:
                self.journal.save(key, result)
            return result

        self.tasks[key] = asyncio.create_task(execute())
        return key

    def status(self, key):
        if key not in self.tasks:
            if self.journal:
                return self.journal.get(key)
            raise ValueError("Unknown or expired sandbox job.")
        task = self.tasks[key]
        if task.cancelled():
            return {"status":"cancelled"}
        return task.result() if task.done() else {"status":"running"}

    async def cancel(self, key):
        if key not in self.tasks:
            return self.status(key)
        task = self.tasks[key]
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        result = self.status(key)
        if self.journal and task.cancelled():
            self.journal.save(key, result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["docker", "podman", "modal"], required=True)
    parser.add_argument("--port", type=int, default=8766)
    from voice_agent.home import novex_home
    parser.add_argument("--data", type=Path, default=novex_home() / "data" / "sandbox", help="worker-local job journal directory")
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    journal = args.data / "jobs.sqlite3"
    with dispatcher_lease(journal):
        backend = {"docker": docker_run, "podman": podman_run, "modal": modal_run}[args.backend]
        jobs = SandboxJobs(backend, JobJournal(journal))
        bash_backend = modal_bash if args.backend == "modal" else partial(oci_bash, args.backend)
        workspace = AgentWorkspace(args.data / "workspaces.sqlite3", bash_backend)
        create_worker(jobs, args.port, workspace=workspace, backend=args.backend).run(transport="streamable-http")


def create_worker(jobs, port=8766, *, workspace=None, backend=None):
    service = FastMCP("isolated-worker", host="127.0.0.1", port=port, stateless_http=True, json_response=True)
    change = ToolAnnotations(readOnlyHint=False, destructiveHint=True)
    meta = {"novex/backend": backend} if backend else None
    if workspace is not None:
        install_workspace(service, workspace, meta=meta)

    @service.tool(annotations=change, meta=meta)
    async def run_python(source: str, outputs: list[str] | None = None) -> dict:
        """Run bounded Python in an isolated worker and return its text output."""
        key = jobs.start(source, outputs or [])
        return await jobs.tasks[key]

    @service.tool(annotations=change, meta=meta)
    async def start_python(source: str, outputs: list[str] | None = None) -> dict:
        """Start isolated Python in the background and return the job handle."""
        return {"job_id":jobs.start(source, outputs or [])}

    @service.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def job_status(job_id: str) -> dict:
        """Read a previously started sandbox job's state and bounded output."""
        return jobs.status(job_id)

    @service.tool(annotations=change, meta=meta)
    async def cancel_job(job_id: str) -> dict:
        """Terminate a specific sandbox job and wait for cleanup."""
        return await jobs.cancel(job_id)

    return service


if __name__ == "__main__":
    main()
