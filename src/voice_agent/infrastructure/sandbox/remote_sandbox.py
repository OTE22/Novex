"""Create an isolated Modal sandbox and terminate it on every exit path."""
import json
import os

from .guest import COLLECT, RUN, bash_guest, filenames


async def modal_run(source, outputs=()):
    return await _modal(["/bin/sh", "-c", RUN, "agent-job", source, COLLECT, filenames(outputs)])


async def modal_bash(command, snapshot):
    args, payload = bash_guest(command, snapshot)
    return await _modal(args, payload=payload)


async def _modal(args, *, payload=None):
    import modal

    app = await modal.App.lookup.aio(os.environ.get("VOICE_AGENT_MODAL_APP", "voice-agent-worker"), create_if_missing=True)
    box = await modal.Sandbox.create.aio(app=app, image=modal.Image.debian_slim(python_version="3.13"),
                                         block_network=True, timeout=60, cpu=(0.25, 0.5), memory=(128, 256))
    try:
        process = await box.exec.aio(*args, timeout=15)
        if payload is not None:
            process.stdin.write(payload)
            process.stdin.write_eof()
            await process.stdin.drain.aio()
        output = ""
        async for chunk in process.stdout:
            output += chunk
            if len(output) > (800000 if payload is not None else 400000):
                raise ValueError("Worker output limit exceeded.")
        code = await process.wait.aio()
        if code and payload is not None:
            return {"error": f"Remote Bash sandbox exited with code {code}."}
        return {"exit_code":code,"output":output[:2000]} if code else json.loads(output)
    finally:
        await box.terminate.aio()
