"""Standalone MCP worker for bounded, network-isolated Python jobs."""
import argparse
import asyncio
import json
import re
import os
from uuid import uuid4

from mcp.server.fastmcp import FastMCP


# Bound stdout inside the guest before transferring any output to the worker.
RUN = ('ulimit -f 128; mkdir -p /tmp/artifacts && cd /tmp/artifacts || exit 1; '
       'python -I -c "$1" > /tmp/output 2>&1; status=$?; python -I -c "$2" "$status" "$3"')
COLLECT = """import base64,json,os,sys
result={"exit_code":int(sys.argv[1]),"output":open("/tmp/output","rb").read(8000).decode(errors="replace")}
names=json.loads(sys.argv[2])
if names:
    files=[]
    for name in names:
        if os.path.islink(name) or not os.path.isfile(name):
            raise ValueError("Requested artifact unavailable")
        with open(name,"rb") as stream:
            data=stream.read(65537)
        if len(data)>65536:
            raise ValueError("Artifact exceeds 64 KiB")
        files.append({"name":name,"base64":base64.b64encode(data).decode()})
    result["artifacts"]=files
print(json.dumps(result))
"""


def filenames(names):
    if len(names)>4 or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}",n) for n in names):
        raise ValueError("Use up to four simple artifact filenames.")
    return json.dumps(names)


async def docker_run(source, outputs=()):
    image = os.environ.get("VOICE_AGENT_SANDBOX_IMAGE", "python:3.13-alpine")
    name = "agent-job-" + uuid4().hex
    command = ["docker", "run", "--rm", "--pull=never", "--name", name, "--network=none", "--read-only",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
               "--memory=128m", "--memory-swap=128m", "--cpus=0.5", "--pids-limit=32",
               "--tmpfs=/tmp:rw,noexec,nosuid,size=8m,mode=1777", "--log-driver=none",
               "--entrypoint=timeout", image, "-s", "KILL", "15", "/bin/sh", "-c", RUN, "agent-job", source, COLLECT, filenames(outputs)]
    process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        async with asyncio.timeout(25):
            output = bytearray()
            while chunk := await process.stdout.read(8192):
                output.extend(chunk)
                if len(output)>400000:
                    raise ValueError("Worker output limit exceeded.")
            await process.wait()
        if process.returncode:
            return {"exit_code":process.returncode, "output":output[:2000].decode(errors="replace")}
        return json.loads(output)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        cleanup = await asyncio.create_subprocess_exec("docker", "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL,
                                                      stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(cleanup.wait(), 10)


async def modal_run(source, outputs=()):
    import modal

    app = await modal.App.lookup.aio(os.environ.get("VOICE_AGENT_MODAL_APP", "voice-agent-worker"), create_if_missing=True)
    box = await modal.Sandbox.create.aio(app=app, image=modal.Image.debian_slim(python_version="3.13"),
                                         block_network=True, timeout=60, cpu=(0.25, 0.5), memory=(128, 256))
    try:
        process = await box.exec.aio("/bin/sh", "-c", RUN, "agent-job", source, COLLECT, filenames(outputs), timeout=15)
        output = ""
        async for chunk in process.stdout:
            output += chunk
            if len(output)>400000:
                raise ValueError("Worker output limit exceeded.")
        code = await process.wait.aio()
        return {"exit_code":code,"output":output[:2000]} if code else json.loads(output)
    finally:
        await box.terminate.aio()


class SandboxJobs:
    """Owns worker-local job handles, bounded concurrency, cancellation and recent results."""

    def __init__(self, run):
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
        async def execute():
            try:
                return {"status":"finished", **await self.run(source, outputs)}
            except asyncio.CancelledError:
                return {"status":"cancelled"}
            except Exception as exc:
                return {"status":"failed", "error":type(exc).__name__}
        key = uuid4().hex
        self.tasks[key] = asyncio.create_task(execute())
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
    parser.add_argument("--backend", choices=["docker", "modal"], required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    service = FastMCP("isolated-worker", host="127.0.0.1", port=args.port, stateless_http=True, json_response=True)
    jobs = SandboxJobs(docker_run if args.backend == "docker" else modal_run)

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
