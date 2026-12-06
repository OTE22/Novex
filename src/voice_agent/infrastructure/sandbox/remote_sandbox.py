"""Create an isolated Modal sandbox and terminate it on every exit path."""
import json
import os

from .guest import COLLECT, RUN, filenames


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
