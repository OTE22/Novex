"""Exercise the HTTP, journal, retry, worker and replay paths with an isolated deterministic model."""
import argparse
import asyncio
import json
from pathlib import Path
import socket
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from uuid import uuid4

import httpx
import uvicorn

from voice_agent.bootstrap import build_agent
from voice_agent.config import AgentConfig
from voice_agent.presentation.api import create_app


class FixtureModel:
    """Return deterministic output and simulate inference time without sending data externally."""

    def __init__(self, delay):
        self.delay = delay

    def respond(self, messages, tools, on_text):
        from time import sleep
        sleep(self.delay)
        on_text("ok")
        return {"content": "ok"}


async def exercise(count, delay, slots=4):
    with TemporaryDirectory() as temp, socket.socket() as sock:
        root = Path(temp)
        h = build_agent(AgentConfig(everyday_tools=False, user_skills=False, worker_slots=slots), config_dir=root,
                        database=root / "service.sqlite3")
        h.model = FixtureModel(delay)
        actors = {str(i): uuid4().hex for i in range(count)}
        sock.bind(("127.0.0.1", 0))
        sock.listen(256)
        server = uvicorn.Server(uvicorn.Config(create_app(h, actors), log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            async with asyncio.timeout(180):
                while not server.started:
                    if not thread.is_alive():
                        raise RuntimeError("Server startup failed.")
                    await asyncio.sleep(.05)
                url = "http://127.0.0.1:" + str(sock.getsockname()[1])
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=60,
                                             limits=httpx.Limits(max_connections=min(200, count))) as client:
                    barrier = asyncio.Barrier(count)
                    async def task(token):
                        headers = {"Authorization": "Bearer " + token}
                        async def request(path, body=None):
                            response = await client.request("POST" if body else "GET", path, headers=headers, json=body)
                            return response.raise_for_status().json()
                        initial = await request("/sessions", {"command_id": "start", "timezone": "UTC"})
                        path = "/sessions/" + initial["id"]
                        await barrier.wait()
                        start = monotonic()
                        body = {"text": "test", "command_id": "turn", "revision": 0}
                        receipt = await request(path + "/turns", body)
                        ack = monotonic() - start
                        if receipt != await request(path + "/turns", body):
                            raise ValueError("Lost command identity.")
                        while True:
                            state = await request(path)
                            if state["status"] != "queued":
                                break
                            await asyncio.sleep(.2)
                        duration = monotonic() - start
                        events = await request(path + "/events?after=1")
                        if (state["status"] != "done" or state["message"] != "ok"
                                or [e["sequence"] for e in events] != list(range(2, state["sequence"]+1))
                                or sum(e["kind"] == "answered" for e in events) != 1):
                            raise ValueError("Completion or replay mismatch.")
                        return ack * 1000, duration * 1000
                    results = await asyncio.gather(*(task(token) for token in actors.values()))
        finally:
            server.should_exit = True
            thread.join(20)
            if thread.is_alive():
                raise RuntimeError("Worker did not shut down cleanly.")
    return {"sessions": count, "model": "fixture", "model_delay_ms": delay*1000, "worker_slots": slots,
            **{name: {"p50": round(median(values)), "p95": round(sorted(values)[(95*count-1)//100])}
               for name, values in zip(("ack_ms", "completion_ms"), zip(*results))}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=100)
    parser.add_argument("--delay-ms", type=int, default=50)
    parser.add_argument("--slots", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.sessions <= 500 or not 0 <= args.delay_ms <= 1000 or not 1 <= args.slots <= 64:
        parser.error("Use 1-500 sessions, a delay of 0-1000 ms and 1-64 slots.")
    print(json.dumps(asyncio.run(exercise(args.sessions, args.delay_ms / 1000, args.slots))))
