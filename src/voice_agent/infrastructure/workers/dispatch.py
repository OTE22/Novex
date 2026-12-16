"""Run independent session steps concurrently and notify live clients."""
import asyncio
import logging

from voice_agent.application.ports.event_bus import notify

# A step that raises this many times in a row at the same journal position is ended as failed instead of
# being retried forever (each retry would repeat its model call).
MAX_STEP_FAILURES = 3


def where(exc):
    """Where an exception was raised, as file:line in function: enough to find the bug, without the message,
    which may hold user data or credentials."""
    import os
    import traceback
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown location"
    last = frames[-1]
    return f"{os.path.basename(last.filename)}:{last.lineno} in {last.name}"


async def dispatch_jobs(harness, stop, check_lease, *, slots=4, distributed=False):
    active = {}
    leases = {}
    next_expiry = 0
    next_lease_check = 0
    next_schedule = 0
    scheduler = getattr(harness, "scheduler", None)
    knowledge = getattr(harness, "knowledge", None)
    lane = None
    next_import = 0

    async def compile_next():
        await asyncio.to_thread(knowledge.run_one)

    async def wake(sid):
        try:
            await notify(harness.redis, sid)
        except Exception:
            logging.getLogger(__name__).warning("Knowledge notification unavailable. Read the durable journal.")

    if knowledge and harness.redis:
        loop = asyncio.get_running_loop()
        knowledge.jobs.wake = lambda sid: asyncio.run_coroutine_threadsafe(wake(sid), loop)

    failures = {}

    async def run(job, token):
        step = (job[1]["id"], job[1]["sequence"])
        try:
            if token:
                await asyncio.to_thread(harness.dispatch_one, job, lease=token)
            else:
                await asyncio.to_thread(harness.dispatch_one, job)
            failures.pop(step, None)
        except Exception as exc:
            failures[step] = failures.get(step, 0) + 1
            if failures[step] >= MAX_STEP_FAILURES and hasattr(harness, "abandon_step"):
                failures.pop(step, None)
                try:
                    await asyncio.to_thread(harness.abandon_step, job[0], job[1], type(exc).__name__,
                                            MAX_STEP_FAILURES, lease=token)
                except Exception as stop_exc:
                    logging.getLogger(__name__).error("Could not stop a failing step (%s)", type(stop_exc).__name__)
            raise
        finally:
            if token:
                sid = job[1]["id"]
                if leases.get(sid) == token:
                    leases.pop(sid, None)
                await asyncio.to_thread(harness.store.coordination.release, sid, token)
        if harness.redis:
            try:
                await notify(harness.redis, job[1]["id"])
            except Exception:
                logging.getLogger(__name__).warning("Redis notification unavailable; journal remains readable.")

    try:
        while not stop.is_set():
            now = asyncio.get_running_loop().time()
            if now >= next_lease_check:
                if distributed:
                    if leases:
                        await asyncio.to_thread(harness.store.coordination.renew, list(leases.items()))
                    await asyncio.to_thread(harness.store.recover)
                else:
                    await asyncio.to_thread(check_lease)
                next_lease_check = now + (10 if distributed else 1)
            if knowledge and now >= next_import and (lane is None or lane.done()):
                if lane is None:
                    await asyncio.to_thread(knowledge.jobs.recover)
                elif lane.exception():
                    logging.getLogger(__name__).warning("Knowledge dispatcher failed (%s)", type(lane.exception()).__name__)
                lane = asyncio.create_task(compile_next())
                next_import = now + 0.75
            if harness.retention_days and now >= next_expiry:
                expired = await asyncio.to_thread(harness.store.expire, harness.retention_days)
                harness.forget_memory(expired or ())
                next_expiry = now + 3600
            if scheduler and now >= next_schedule:
                # Only the dispatcher holding the lease starts scheduled runs; their command IDs make a restart safe.
                try:
                    await asyncio.to_thread(scheduler.run)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Scheduled run failed to start (%s)", type(exc).__name__)
                next_schedule = now + 30
            for sid, task in list(active.items()):
                if task.done():
                    del active[sid]
                    if task.exception():
                        logging.getLogger(__name__).error("Worker step failed: %s at %s",
                                                          type(task.exception()).__name__, where(task.exception()))
            try:
                while len(active) < slots:
                    token = None
                    if distributed:
                        claimed = await asyncio.to_thread(harness.store.coordination.claim)
                        if not claimed:
                            break
                        job, token = claimed
                        leases[job[1]["id"]] = token
                    else:
                        job = await asyncio.to_thread(harness.store.next_job, tuple(active))
                    if job is None:
                        break
                    key = token or (job[1]["id"], job[1]["revision"])
                    active[key] = asyncio.create_task(run(job, token))
            except Exception as exc:
                logging.getLogger(__name__).warning("Queue unavailable (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.15)
            except TimeoutError:
                pass
    finally:
        if knowledge:
            knowledge.jobs.wake = None
        if lane:
            await asyncio.gather(lane, return_exceptions=True)
        # Graceful drain: running steps get shutdown_grace_seconds to finish. A step still running after that
        # is left to the next start's recovery (a read is retried, an action becomes "uncertain").
        if active:
            config = getattr(harness, "agent_config", None)
            grace = getattr(config, "shutdown_grace_seconds", 20) if config else 20
            _, unfinished = await asyncio.wait(list(active.values()), timeout=grace or None)
            if unfinished:
                logging.getLogger(__name__).warning(
                    "%d step(s) still running after the %ss shutdown grace; they are recovered at the next start.",
                    len(unfinished), grace)
