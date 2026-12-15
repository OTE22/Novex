"""Hold in-memory, per-session progress of the model call in flight: thinking text and streamed size."""
from collections import OrderedDict
from threading import Lock
from time import monotonic, time

THINKING_TAIL = 8000
# The newest answer text of the call in flight, so a terminal can show it while it is written.
OUTPUT_TAIL = 8000
MAX_SESSIONS = 512


class LiveProgress:
    """Keeps the latest progress of each session's model call so clients can poll it without touching the journal.

    Nothing here is persisted or replayed: it is lost on restart, and it never changes session state, approvals or
    sequencing. Thinking and answer text are retained only as bounded tails, and only for the call in flight or the
    last one. The committed answer in the journal stays the only record.
    """

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.lock = Lock()
        self.entries = OrderedDict()

    def start(self, owner, sid, step):
        with self.lock:
            previous = self.entries.pop((owner, sid), None)
            self.entries[(owner, sid)] = {
                "version": (previous or {}).get("version", 0) + 1, "active": True, "step": step, "phase": "waiting",
                "model": None, "started_at": time(), "_start": self.clock(), "thinking": "", "thinking_chars": 0,
                "thinking_ms": 0, "_thinking_from": None, "output": "", "output_chars": 0, "tool_chars": 0, "attempt": 0}
            while len(self.entries) > MAX_SESSIONS:
                self.entries.popitem(last=False)

    def feed(self, owner, sid, event):
        """Apply one streaming event: {"model"}, {"thinking": text}, {"output": text} or {"tool": text}."""
        with self.lock:
            entry = self.entries.get((owner, sid))
            if not entry or not entry["active"]:
                return
            now = self.clock()
            if "model" in event:
                if entry["model"] is not None:
                    entry["attempt"] += 1
                entry.update(model=event["model"], phase="waiting")
            if text := event.get("thinking"):
                if entry["_thinking_from"] is None:
                    entry["_thinking_from"] = now
                entry["thinking"] = (entry["thinking"] + text)[-THINKING_TAIL:]
                entry["thinking_chars"] += len(text)
                entry["phase"] = "thinking"
            for key, phase in (("output", "responding"), ("tool", "calling")):
                if text := event.get(key):
                    self._stop_thinking(entry, now)
                    entry[key + "_chars"] += len(text)
                    entry["phase"] = phase
                    if key == "output":
                        entry["output"] = (entry["output"] + text)[-OUTPUT_TAIL:]
            entry["version"] += 1

    def finish(self, owner, sid):
        with self.lock:
            entry = self.entries.get((owner, sid))
            if entry and entry["active"]:
                self._stop_thinking(entry, self.clock())
                entry.update(active=False, phase="done", elapsed_ms=round((self.clock() - entry["_start"]) * 1000))
                entry["version"] += 1

    def get(self, owner, sid, include_thinking=True):
        with self.lock:
            entry = self.entries.get((owner, sid))
            if not entry:
                return {"version": 0, "active": False}
            view = {k: v for k, v in entry.items() if not k.startswith("_")}
            if entry["active"]:
                view["elapsed_ms"] = round((self.clock() - entry["_start"]) * 1000)
                if entry["_thinking_from"] is not None:
                    view["thinking_ms"] = entry["thinking_ms"] + round((self.clock() - entry["_thinking_from"]) * 1000)
        # A rough live estimate; the provider's count replaces it when the call ends.
        view["estimated_output_tokens"] = (view["thinking_chars"] + view["output_chars"] + view["tool_chars"]) // 4
        if not include_thinking:
            view["thinking"] = ""
        return view

    @staticmethod
    def _stop_thinking(entry, now):
        if entry["_thinking_from"] is not None:
            entry["thinking_ms"] += round((now - entry["_thinking_from"]) * 1000)
            entry["_thinking_from"] = None
