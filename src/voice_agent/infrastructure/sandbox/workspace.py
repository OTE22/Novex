"""Session-scoped worker workspaces with optimistic, atomic snapshot updates."""
import asyncio
import base64
from contextlib import closing
import json
import posixpath
import re
import sqlite3

from voice_agent.infrastructure.syntax import check_syntax
from .workspace_guest import MAX_FILE, ROOT, validate_snapshot


def resolve(cwd, path):
    if not path or not path.isprintable() or len(path.encode()) > 512:
        raise ValueError("Supply a printable workspace path.")
    resolved = posixpath.normpath(posixpath.join(cwd, path))
    if resolved != ROOT and not resolved.startswith(ROOT + "/"):
        raise ValueError("Path is outside /work.")
    return resolved.removeprefix(ROOT).lstrip("/")


def directory(entries, name):
    if name and entries.get(name, False) is not None:
        raise ValueError("Workspace directory does not exist.")


def file_text(entries, name):
    item = entries.get(name)
    if not isinstance(item, dict):
        raise ValueError("Workspace file does not exist.")
    return base64.b64decode(item["data"]).decode("utf-8")


class AgentWorkspace:
    """Owns revisioned session files and cwd, checks edited text and commits isolated Bash results."""

    def __init__(self, database, run_bash):
        self.database = database
        self.run_bash = run_bash
        self.slots = asyncio.Semaphore(4)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS workspaces
                       (scope TEXT PRIMARY KEY, revision INTEGER NOT NULL, snapshot TEXT NOT NULL)""")

    def load(self, scope):
        if not isinstance(scope, str) or not re.fullmatch(r"[0-9a-f]{64}", scope):
            raise ValueError("A session_workspace MCP connection is required.")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT revision, snapshot FROM workspaces WHERE scope=?", (scope,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, {"cwd": ROOT, "entries": {}})

    def commit(self, scope, revision, state):
        validate_snapshot(state)
        payload = json.dumps(state)
        with closing(sqlite3.connect(self.database)) as db, db:
            if revision == 0:
                result = db.execute("INSERT OR IGNORE INTO workspaces VALUES(?,1,?)", (scope, payload))
            else:
                result = db.execute("UPDATE workspaces SET revision=revision+1,snapshot=? WHERE scope=? AND revision=?",
                                    (payload, scope, revision))
            if result.rowcount != 1:
                raise ValueError("Workspace changed concurrently. Inspect the current state and retry.")

    def pwd(self, scope):
        return {"cwd": self.load(scope)[1]["cwd"]}

    def ls(self, scope, path="."):
        _, state = self.load(scope)
        name = resolve(state["cwd"], path)
        directory(state["entries"], name)
        return {"path": posixpath.join(ROOT, name).rstrip("/"),
                "entries": [{"name": posixpath.basename(key), "type": "directory" if item is None else "file"}
                            for key, item in sorted(state["entries"].items()) if posixpath.dirname(key) == name]}

    def cd(self, scope, path):
        revision, state = self.load(scope)
        name = resolve(state["cwd"], path)
        directory(state["entries"], name)
        state["cwd"] = posixpath.join(ROOT, name).rstrip("/")
        self.commit(scope, revision, state)
        return {"cwd": state["cwd"]}

    def read(self, scope, path, offset=0, limit=4000):
        if offset < 0 or not 1 <= limit <= 8000:
            raise ValueError("Use a nonnegative character offset and a limit of 1 to 8000.")
        _, state = self.load(scope)
        name = resolve(state["cwd"], path)
        body = file_text(state["entries"], name)
        end = offset + limit
        return {"text": body[offset:end], "next_offset": end if end < len(body) else None}

    def diagnostics(self, scope, path):
        revision, state = self.load(scope)
        name = resolve(state["cwd"], path)
        try:
            report = check_syntax(name, file_text(state["entries"], name))
        except UnicodeDecodeError:
            report = {"status": "unsupported", "reason": "Syntax checks require UTF-8 text."}
        return {"path": posixpath.join(ROOT, name), "revision": revision, **report}

    def write(self, scope, path, text, *, overwrite=False, find=None):
        revision, state = self.load(scope)
        entries = state["entries"]
        name = resolve(state["cwd"], path)
        directory(entries, posixpath.dirname(name))
        if not name or (name in entries and entries[name] is None):
            raise ValueError("Choose a regular file path.")
        if find is not None:
            body = file_text(entries, name)
            start = body.find(find)
            if not find or start < 0 or body.find(find, start + 1) >= 0:
                raise ValueError("The edit must match the original text exactly once.")
            text = body.replace(find, text, 1)
        elif name in entries and not overwrite:
            raise ValueError("File exists. Use edit or explicitly request overwrite.")
        data = text.encode("utf-8")
        if len(data) > MAX_FILE:
            raise ValueError("File exceeds 64 KiB.")
        entries[name] = {"data": base64.b64encode(data).decode(), "executable": entries.get(name, {}).get("executable", False)}
        self.commit(scope, revision, state)
        return {"path": posixpath.join(ROOT, name), "bytes": len(data), "revision": revision + 1,
                "syntax": check_syntax(name, text)}

    async def bash(self, scope, command):
        if not command.strip() or len(command.encode()) > 8000 or "\0" in command:
            raise ValueError("Supply a Bash command of up to 8000 bytes.")
        async with self.slots:
            revision, state = self.load(scope)
            result = await self.run_bash(command, state)
            if "error" in result:
                return {"error": str(result["error"])[:2000], "committed": False}
            new = result["snapshot"]
            if type(result.get("exit_code")) is not int or not isinstance(result.get("output"), str):
                raise ValueError("Bash returned an invalid result.")
            report = {"exit_code": result["exit_code"], "output": result["output"][:8000],
                      "truncated": bool(result.get("truncated")) or len(result["output"]) > 8000}
            self.commit(scope, revision, new)
            return {**report, "cwd": new["cwd"], "committed": True}
