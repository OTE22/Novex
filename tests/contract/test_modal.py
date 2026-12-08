"""Exercise the Modal adapter's SDK calls, limits and cleanup without a hosted account."""
import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from voice_agent.infrastructure.sandbox.remote_sandbox import modal_bash, modal_run


@pytest.mark.parametrize("fail", [False, True])
def test_remote_job_always_terminates(monkeypatch, fail):
    async def output():
        if fail:
            raise RuntimeError("stream closed")
        yield json.dumps({"exit_code": 0, "output": "42"})
    process = SimpleNamespace(stdout=output(), wait=SimpleNamespace(aio=AsyncMock(return_value=0)))
    box = SimpleNamespace(exec=SimpleNamespace(aio=AsyncMock(return_value=process)),
                          terminate=SimpleNamespace(aio=AsyncMock()))
    create = AsyncMock(return_value=box)
    lookup = AsyncMock(return_value="app")
    sdk = SimpleNamespace(App=SimpleNamespace(lookup=SimpleNamespace(aio=lookup)),
                          Image=SimpleNamespace(debian_slim=Mock(return_value="image")),
                          Sandbox=SimpleNamespace(create=SimpleNamespace(aio=create)))
    monkeypatch.setitem(sys.modules, "modal", sdk)
    if fail:
        with pytest.raises(RuntimeError):
            asyncio.run(modal_run("print(42)"))
    else:
        assert asyncio.run(modal_run("print(42)")) == {"exit_code":0, "output":"42"}
    assert create.await_args.kwargs["block_network"] is True
    assert create.await_args.kwargs["timeout"] == 60
    assert box.exec.aio.await_args.kwargs["timeout"] == 15
    box.terminate.aio.assert_awaited_once()


def test_modal_bash_transfers_workspace_without_host_mounts(monkeypatch):
    snapshot = {"cwd":"/work", "entries":{}}
    reply = {"snapshot":snapshot, "exit_code":0, "output":"/work\n", "truncated":False}
    async def output():
        yield json.dumps(reply)
    stdin = SimpleNamespace(write=Mock(), write_eof=Mock(), drain=SimpleNamespace(aio=AsyncMock()))
    proc = SimpleNamespace(stdout=output(), stdin=stdin, wait=SimpleNamespace(aio=AsyncMock(return_value=0)))
    box = SimpleNamespace(exec=SimpleNamespace(aio=AsyncMock(return_value=proc)), terminate=SimpleNamespace(aio=AsyncMock()))
    create = AsyncMock(return_value=box)
    monkeypatch.setitem(sys.modules, "modal", SimpleNamespace(
        App=SimpleNamespace(lookup=SimpleNamespace(aio=AsyncMock(return_value="app"))),
        Image=SimpleNamespace(debian_slim=Mock(return_value="image")), Sandbox=SimpleNamespace(create=SimpleNamespace(aio=create))))
    assert asyncio.run(modal_bash("pwd",snapshot)) == reply
    assert create.await_args.kwargs["block_network"] and "volumes" not in create.await_args.kwargs
    assert box.exec.aio.await_args.args[:3] == ("python","-I","-c")
    assert json.loads(stdin.write.call_args.args[0]) == {"command":"pwd","snapshot":snapshot}
    stdin.write_eof.assert_called_once()
    stdin.drain.aio.assert_awaited_once()
    box.terminate.aio.assert_awaited_once()
