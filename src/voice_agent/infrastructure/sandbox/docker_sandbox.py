"""Launch a bounded Docker or Podman container for one isolated job."""
import asyncio
import json
import os
from uuid import uuid4

from .guest import COLLECT, RUN, bash_guest, filenames


async def run_oci(engine, source, outputs):
    image = os.environ.get("VOICE_AGENT_SANDBOX_IMAGE", "python:3.13-alpine")
    return await _container(engine, image, ["/bin/sh", "-c", RUN, "agent-job", source, COLLECT, filenames(outputs)])


async def oci_bash(engine, command, snapshot):
    args, payload = bash_guest(command, snapshot)
    image = os.environ.get("VOICE_AGENT_BASH_IMAGE", "python:3.12-slim")
    return await _container(engine, image, args, payload=payload)


async def _container(engine, image, args, *, payload=None):
    if engine not in {"docker", "podman"}:
        raise ValueError("Unsupported OCI engine.")
    name = "agent-job-" + uuid4().hex
    command = [engine, "run", "--rm", "--pull=never", "--name", name, "--network=none", "--read-only",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
               "--memory=128m", "--memory-swap=128m", "--cpus=0.5", "--pids-limit=32",
               "--tmpfs=/tmp:rw,noexec,nosuid,size=8m,mode=1777", "--log-driver=none"]
    if payload is not None:
        command.extend(["-i", "--tmpfs=/work:rw,exec,nosuid,nodev,size=8m,mode=1777"])
    command.extend(["--entrypoint=timeout", image, "-s", "KILL", "15", *args])
    process = await asyncio.create_subprocess_exec(*command,
        stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        # Container startup and log transport use the host budget. The guest has its own 15-second limit.
        async with asyncio.timeout(60):
            if payload is not None:
                try:
                    process.stdin.write(payload)
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()
            output = bytearray()
            while chunk := await process.stdout.read(8192):
                output.extend(chunk)
                if len(output) > (800000 if payload is not None else 400000):
                    raise ValueError("Worker output limit exceeded.")
            await process.wait()
        if process.returncode:
            if payload is not None:
                return {"error": output[:2000].decode(errors="replace") or f"Sandbox exited with code {process.returncode}."}
            return {"exit_code":process.returncode, "output":output[:2000].decode(errors="replace")}
        return json.loads(output)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        # A successful foreground run has already removed its container via --rm.
        if process.returncode:
            cleanup = await asyncio.create_subprocess_exec(engine, "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL,
                                                          stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(cleanup.wait(), 10)
            finally:
                if cleanup.returncode is None:
                    cleanup.kill()
                    await cleanup.wait()


async def docker_run(source, outputs=()):
    return await run_oci("docker", source, outputs)


async def podman_run(source, outputs=()):
    return await run_oci("podman", source, outputs)
