"""Deliver sequenced events over SSE, using Redis notifications as optional wakeups."""
import asyncio
import json

from fastapi.responses import StreamingResponse
from voice_agent.application.ports.event_bus import session_channel
from voice_agent.domain import Missing


def live_stream(harness, owner, sid, after, request):
    harness.get(owner, sid)

    async def generate():
        cursor = after
        broker = harness.redis
        sub = None
        try:
            if broker:
                try:
                    sub = broker.pubsub()
                    await sub.subscribe(session_channel(sid))
                except Exception:
                    if sub:
                        await sub.aclose()
                    sub = None
            while not await request.is_disconnected():
                try:
                    rows = await asyncio.to_thread(harness.events, owner, sid, cursor)
                except Missing:
                    yield 'data: {"kind":"session_removed"}\n\n'
                    return
                for row in rows:
                    cursor = row["sequence"]
                    yield f"id: {cursor}\ndata: {json.dumps(row)}\n\n"
                if rows:
                    continue
                yield ": heartbeat\n\n"
                if sub:
                    try:
                        await sub.get_message(ignore_subscribe_messages=True, timeout=1)
                    except Exception:
                        await sub.aclose()
                        sub = None
                else:
                    await asyncio.sleep(0.4)
        finally:
            if sub:
                await sub.aclose()

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})
