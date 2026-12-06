"""Interactive terminal session with live status and explicit approval controls."""
import json
import shutil
import sys
import time
from uuid import uuid4


def run_terminal(request, session_id, timezone):
    state = request("/sessions/" + session_id) if session_id else request(
        "/sessions", {"timezone": timezone, "command_id": uuid4().hex})
    path = "/sessions/" + state["id"]
    print("Session", state["id"], "  /tools  /status  /approve  /cancel  /exit")
    while True:
        try:
            state = request(path)
            width = min(80, shutil.get_terminal_size().columns)
            print("─" * width if sys.stdout.encoding and "utf" in sys.stdout.encoding.lower() else "-" * width)
            print(f"[{state['status']}] revision {state['revision']}   {state['message']}")
            if state["pending"]:
                print(json.dumps(state["pending"], ensure_ascii=True, indent=2))
            text = input("> ").strip()
            if text == "/exit":
                return
            if not text or text == "/status":
                continue
            if text == "/tools":
                for tool in request("/tools"):
                    print(tool["name"], tool["policy"], tool["description"])
                continue
            body = {"command_id": uuid4().hex, "revision": state["revision"]}
            if text in {"/approve", "/cancel"}:
                request(path + "/decisions", {**body, "action": text[1:]})
            else:
                request(path + "/turns", {**body, "text": text})
            until = time.monotonic() + 3
            while time.monotonic() < until and request(path)["status"] in {"queued", "approved", "executing"}:
                time.sleep(0.15)
        except (EOFError, KeyboardInterrupt):
            return
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
