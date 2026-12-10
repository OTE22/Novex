"""Verify workspace syntax checks and the editor server using real parsers and LSP frames."""
import asyncio
import json
import sys

import pytest

from voice_agent.infrastructure.sandbox.workspace import AgentWorkspace
from voice_agent.infrastructure.syntax import check_syntax


@pytest.mark.parametrize(("path", "valid", "invalid"), [
    ("app.py", "raise RuntimeError('never run')", "def broken(:"),
    ("app.js", "const f = x => x + 1;", "const f = ;"),
    ("app.jsx", "const x = <main />;", "const = <main />;"),
    ("app.ts", "const count: number = 1;", "const count: = 1;"),
    ("app.tsx", "const x = <main />;", "const x: = <main />;"),
    ("index.html", "<div>ok</div>", "<div title=\"unfinished"),
    ("main.css", "p { color: red; }", "p { color:"),
    ("run.sh", "exit 17", "if true; then"),
    ("conf.json", '{"a": 1}', '{"a": }'),
    ("conf.toml", "a = 1", "a = ["),
    ("conf.yaml", "a: [1]", "a: [1"),
])
def test_offline_grammars(path, valid, invalid):
    assert check_syntax(path, valid)["status"] == "clean"
    result = check_syntax(path, invalid)
    assert result["status"] == "errors" and result["diagnostics"][0]["line"] == 1


def test_workspace_edit_checks_exact_revision_without_execution(tmp_path):
    workspace = AgentWorkspace(tmp_path / "work.db", None)
    scope = "a" * 64
    marker = tmp_path / "executed"
    source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\nif True\n    pass"
    saved = workspace.write(scope, "sample.py", source)
    error = saved["syntax"]["diagnostics"][0]
    assert error["line"] == 3 and saved["revision"] == 1
    fixed = workspace.write(scope, "sample.py", "if True:", find="if True")
    assert fixed["syntax"]["status"] == "clean" and fixed["revision"] == 2
    assert workspace.diagnostics(scope, "/work/sample.py")["revision"] == 2
    assert not marker.exists()
    with pytest.raises(ValueError, match="does not exist"):
        workspace.diagnostics("b" * 64, "sample.py")
    with pytest.raises(ValueError, match="outside"):
        workspace.diagnostics(scope, "../sample.py")
    assert workspace.write(scope, "note.txt", "text")["syntax"]["status"] == "unsupported"


def test_stdio_editor_diagnostics_and_clearing(tmp_path):
    async def exercise():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "voice_agent.infrastructure.language_server",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )

        async def send(method, params, request_id=None):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if request_id is not None:
                message["id"] = request_id
            body = json.dumps(message).encode()
            proc.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
            await proc.stdin.drain()

        async def receive():
            headers = (await proc.stdout.readuntil(b"\r\n\r\n")).decode().splitlines()
            length = next(int(v) for k, v in (h.split(":", 1) for h in headers if h)
                          if k.lower() == "content-length")
            return json.loads(await proc.stdout.readexactly(length))

        uri = (tmp_path / "unsaved file.json").as_uri()
        try:
            await send("initialize", {"processId": None, "rootUri": None, "capabilities": {}}, 1)
            assert "textDocumentSync" in (await receive())["result"]["capabilities"]
            await send("initialized", {})
            await send("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": "json", "version": 1, "text": '["\U0001f600", ]'}})
            update = (await receive())["params"]
            assert update["uri"] == uri and update["version"] == 1
            assert update["diagnostics"][0]["range"]["start"] == {"line": 0, "character": 7}
            await send("textDocument/didChange", {"textDocument": {"uri": uri, "version": 2},
                                                   "contentChanges": [{"text": "[]"}]})
            assert (await receive())["params"] == {"uri": uri, "version": 2, "diagnostics": []}
            await send("textDocument/didClose", {"textDocument": {"uri": uri}})
            assert (await receive())["params"]["diagnostics"] == []
            await send("shutdown", None, 2)
            assert (await receive())["id"] == 2
            await send("exit", None)
            assert await proc.wait() == 0
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    asyncio.run(asyncio.wait_for(exercise(), timeout=25))
