"""Manage the paired input and output tasks for one live audio stream."""
import asyncio


async def stream_pair(upload, receive):
    tasks = [asyncio.create_task(upload()), asyncio.create_task(receive())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
