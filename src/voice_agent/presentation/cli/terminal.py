"""Interactive terminal client with cross-channel updates and revision-bound commands."""
import json
import sys
from threading import Event, Lock, Thread
from uuid import uuid4


def run_terminal(request, session_id, timezone):
    state = request("/sessions/" + session_id) if session_id else request(
        "/sessions", {"timezone": timezone, "command_id": uuid4().hex})
    path = "/sessions/" + state["id"]
    print("Session", state["id"], "  /tools  /status  /approve  /cancel  /end  /exit")
    stopped = Event()
    lock = Lock()

    def display(current):
        print(f"[{current['status']}] revision {current['revision']}   {current['message']}", flush=True)
        if current["pending"]:
            print(json.dumps(current["pending"], ensure_ascii=True, indent=2), flush=True)

    def observe(current):
        nonlocal state
        with lock:
            if current["sequence"] > state["sequence"]:
                state = current
                display(current)

    def follow():
        cursor = state["sequence"]
        while not stopped.wait(0.4):
            try:
                for event in request(path + f"/events?after={cursor}"):
                    observe(event["state"])
                    cursor = event["sequence"]
            except RuntimeError:
                # Retry the same cursor after a brief service outage.
                stopped.wait(1)

    display(state)
    reader = Thread(target=follow, daemon=True)
    reader.start()
    try:
        while True:
            # Bind typed approvals to the proposal visible when input began.
            with lock:
                revision = state["revision"]
            try:
                text = input("> ").strip()
                if text == "/exit":
                    break
                if not text or text == "/status":
                    with lock:
                        display(state)
                    continue
                if text == "/tools":
                    for tool in request("/tools"):
                        print(tool["name"], tool["policy"], tool["description"])
                    continue
                body = {"command_id": uuid4().hex, "revision": revision}
                if text == "/end":
                    observe(request(path + "/end", body))
                    break
                if text in {"/approve", "/cancel"}:
                    observe(request(path + "/decisions", {**body, "action": text[1:]}))
                else:
                    observe(request(path + "/turns", {**body, "text": text}))
            except RuntimeError as exc:
                print(exc, file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        stopped.set()
        reader.join(timeout=2)
