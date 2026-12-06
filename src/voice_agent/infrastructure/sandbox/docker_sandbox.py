"""Launch a bounded Docker or Podman container for one isolated job."""
import asyncio
import json
import os
from uuid import uuid4

from .guest import COLLECT, RUN, filenames


async def run_oci(engine, source, outputs):
    if engine not in {"docker", "podman"}:
        raise ValueError("Unsupported OCI engine.")
    image = os.environ.get("VOICE_AGENT_SANDBOX_IMAGE", "python:3.13-alpine")
    name = "agent-job-" + uuid4().hex
    command = [engine, "run", "--rm", "--pull=never", "--name", name, "--network=none", "--read-only",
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
        cleanup = await asyncio.create_subprocess_exec(engine, "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL,
                                                      stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(cleanup.wait(), 10)


async def docker_run(source, outputs=()):
    return await run_oci("docker", source, outputs)


async def podman_run(source, outputs=()):
    return await run_oci("podman", source, outputs)
