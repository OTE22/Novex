"""Identify jobs and represent their externally visible lifecycle."""
import asyncio
from uuid import uuid4


def job_id():
    return uuid4().hex


async def execute_job(run, source, outputs):
    try:
        result = await run(source, outputs)
        return {"status": "finished", **result}
    except asyncio.CancelledError:
        return {"status": "cancelled"}
    except Exception as exc:
        return {"status": "failed", "error": type(exc).__name__}
