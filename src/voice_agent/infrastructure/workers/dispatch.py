"""Run independent session steps concurrently and notify live clients."""
import asyncio
import logging

from voice_agent.application.ports.event_bus import notify


async def dispatch_jobs(harness, stop, check_lease):
    active = {}
    next_expiry = 0
    next_lease_check = 0

    async def run(job):
        await asyncio.to_thread(harness.dispatch_one, job)
        if harness.redis:
            try:
                await notify(harness.redis, job[1]["id"])
            except Exception:
                logging.getLogger(__name__).warning("Redis notification unavailable; journal remains readable.")

    try:
        while not stop.is_set():
            now = asyncio.get_running_loop().time()
            if now >= next_lease_check:
                await asyncio.to_thread(check_lease)
                next_lease_check = now + 1
            if harness.retention_days and now >= next_expiry:
                expired = await asyncio.to_thread(harness.store.expire, harness.retention_days)
                harness.forget_memory(expired or ())
                next_expiry = now + 3600
            for sid, task in list(active.items()):
                if task.done():
                    del active[sid]
                    if task.exception():
                        logging.getLogger(__name__).error("Worker step failed: %s", type(task.exception()).__name__)
            try:
                while len(active) < 4:
                    job = await asyncio.to_thread(harness.store.next_job, tuple(active))
                    if job is None:
                        break
                    active[(job[1]["id"], job[1]["revision"])] = asyncio.create_task(run(job))
            except Exception as exc:
                logging.getLogger(__name__).warning("Queue unavailable (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.15)
            except TimeoutError:
                pass
    finally:
        await asyncio.gather(*active.values(), return_exceptions=True)
