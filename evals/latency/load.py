"""Measure parallel local harness sessions independently of speech and provider latency."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic

from voice_agent.application.harness import AgentHarness
from voice_agent.infrastructure.mcp.registry import MCPRegistry
from voice_agent.infrastructure.persistence.sessions import SessionStore


class LoadModel:
    """Returns a fixed answer so the measurement isolates harness and storage overhead."""

    def respond(self, messages, tools, on_text=None):
        if on_text:
            on_text("Ready.")
        return {"content":"Ready."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.sessions <= 1000:
        parser.error("Use a session count between 1 and 1000.")
    with TemporaryDirectory() as root:
        harness = AgentHarness(SessionStore(Path(root)/"load.sqlite3"), MCPRegistry({}), LoadModel())
        requests = []
        for index in range(args.sessions):
            sid = harness.start("load","UTC", f"start-{index}")["id"]
            requests.append(sid)
        def execute(sid):
            started = monotonic()
            state = harness.turn("load",sid,"hello",0,sid)
            harness.dispatch_one(("load",state))
            done = harness.get("load",sid)
            assert done["status"] == "done"
            assert [e["kind"] for e in harness.events("load",sid,2)] == ["speech_segment","answered"]
            return (monotonic()-started)*1000
        with ThreadPoolExecutor(max_workers=min(args.sessions,100)) as pool:
            times = sorted(pool.map(execute,requests))
        harness.store.close()
        print(json.dumps({"active_sessions":len(times),"workload":"headless deterministic model, SQLite",
                          "p50_ms":round(median(times),2),"p95_ms":round(times[(95*len(times)+99)//100-1],2)}))


if __name__ == "__main__":
    main()
