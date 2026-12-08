"""Bounded workspace format and Bash entry point executed inside a disposable Linux guest."""
import base64
import json
import os
from pathlib import Path, PurePosixPath
import signal
import stat
import subprocess
import sys
import tempfile


ROOT = "/work"
MAX_FILE = 65536
MAX_BYTES = 262144
MAX_ENTRIES = 128


def validate_snapshot(snapshot):
    entries = snapshot["entries"]
    if not isinstance(entries, dict) or len(entries) > MAX_ENTRIES:
        raise ValueError("Workspace exceeds 128 entries.")
    size = 0
    for name, item in entries.items():
        path = PurePosixPath(name)
        if (not name or not name.isprintable() or len(name.encode()) > 512 or path.is_absolute()
                or str(path) != name or name == "." or ".." in path.parts):
            raise ValueError("Invalid workspace path.")
        if path.parent != PurePosixPath(".") and entries.get(str(path.parent), False) is not None:
            raise ValueError("Missing workspace parent directory.")
        if item is not None:
            if not isinstance(item, dict) or type(item.get("executable")) is not bool:
                raise ValueError("Invalid workspace file.")
            data = base64.b64decode(item["data"], validate=True)
            size += len(data)
            if len(data) > MAX_FILE or size > MAX_BYTES:
                raise ValueError("Workspace limit is 64 KiB per file and 256 KiB total.")
    cwd = snapshot["cwd"]
    if cwd != ROOT and (not cwd.startswith(ROOT + "/") or entries.get(cwd[len(ROOT)+1:], False) is not None):
        raise ValueError("Invalid workspace working directory.")


def run_guest():
    import resource

    payload = json.load(sys.stdin)
    snapshot = payload["snapshot"]
    validate_snapshot(snapshot)
    root = Path(ROOT)
    root.mkdir(exist_ok=True)
    for name, item in sorted(snapshot["entries"].items()):
        target = root / name
        if item is None:
            target.mkdir()
        else:
            target.write_bytes(base64.b64decode(item["data"]))
            target.chmod(0o755 if item["executable"] else 0o644)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1048576, 1048576))
    with tempfile.TemporaryFile() as stream:
        proc = subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "-c", payload["command"]],
                                cwd=snapshot["cwd"], stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = proc.wait(timeout=12)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        stream.seek(0)
        output = stream.read(8001)
    entries = {}
    total = 0
    for parent, dirs, files in os.walk(root, followlinks=False, onerror=raise_walk_error):
        for name in dirs + files:
            target = Path(parent) / name
            mode = target.lstat().st_mode
            key = target.relative_to(root).as_posix()
            if len(entries) >= MAX_ENTRIES:
                raise ValueError("Workspace exceeds 128 entries.")
            if stat.S_ISDIR(mode):
                entries[key] = None
            elif stat.S_ISREG(mode):
                with target.open("rb") as source:
                    data = source.read(MAX_FILE + 1)
                total += len(data)
                if len(data) > MAX_FILE or total > MAX_BYTES:
                    raise ValueError("Workspace file size limit exceeded.")
                entries[key] = {"data": base64.b64encode(data).decode(), "executable": bool(mode & 0o111)}
            else:
                raise ValueError("Only regular files and directories can persist across tool calls.")
    cwd = snapshot["cwd"] if Path(snapshot["cwd"]).is_dir() else ROOT
    result = {"snapshot": {"entries": entries, "cwd": cwd}, "exit_code": code,
              "output": output[:8000].decode(errors="replace"), "truncated": len(output) > 8000}
    validate_snapshot(result["snapshot"])
    return result


def raise_walk_error(error):
    raise error


if __name__ == "__main__":
    try:
        print(json.dumps(run_guest()))
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)[:500]}))
