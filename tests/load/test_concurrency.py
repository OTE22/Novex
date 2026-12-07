"""Verify simultaneous subagent execution and idempotent command acceptance."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.mcp.registry import MCPRegistry


def test_three_subagents_overlap_and_keep_objective_order():
    barrier = Barrier(3, timeout=5)

    class ConcurrentModel:
        """Requires all three model calls to be active before any can return."""
        def respond(self, messages, tools, on_text=None):
            barrier.wait()
            return {"content": messages[-1]["content"]}

    registry = DelegatingRegistry(MCPRegistry({}), ConcurrentModel())
    tool = registry.discover()[registry.name]
    objectives = ["first", "second", "third"]
    assert [row["answer"] for row in registry.invoke(tool, {"objectives": objectives})] == objectives


def test_simultaneous_start_retries_share_one_receipt(tmp_path):
    harness = build_harness(tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: harness.start("local", "UTC", "retry"), range(32)))
        assert all(state == results[0] for state in results)
        assert len(harness.sessions("local")) == 1
    finally:
        harness.store.close()
