"""Record a model's replies once and replay them later, so agent tests run against real model behaviour
without network calls, keys or cost.

A cassette is a JSON file of the model calls of one run, in order. Each call keeps a *fingerprint* of its
request (the user messages and the tools called so far, not tool output, ids or the system prompt, which holds
the time) and the reply. Replay returns the recorded replies in order and stops with ``ReplayMismatch`` when
the harness asks something different, which means behaviour changed and the cassette should be re-recorded
(``--record``). Nothing secret is stored beyond what the replies contain: no keys, headers or system prompt."""
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock

VERSION = 1


class ReplayMismatch(RuntimeError):
    """The harness sent a request the cassette did not record at this point."""


def shape(messages, tools):
    """The parts of a request that must match on replay."""
    steps = []
    for message in messages:
        role = message.get("role")
        if role == "user":
            content = message.get("content")
            steps.append(["user", content if isinstance(content, str) else json.dumps(content, sort_keys=True)])
        elif role == "assistant" and message.get("tool_calls"):
            steps.append(["calls", [c.get("function", {}).get("name") for c in message["tool_calls"]]])
        elif role == "assistant":
            steps.append(["answer"])
    return {"steps": steps, "tools": sorted(tools or {})}


def fingerprint(messages, tools):
    return sha256(json.dumps(shape(messages, tools), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def portable(reply):
    """The reply without private continuation state; it must survive JSON."""
    return json.loads(json.dumps({k: v for k, v in reply.items() if not k.startswith("_")}, default=str))


class RecordingModel:
    """Wraps a model and appends every call and reply to a cassette file."""

    def __init__(self, inner, path):
        self.inner, self.path = inner, Path(path)
        self.calls, self._lock = [], Lock()

    def settings(self):
        return self.inner.settings() if hasattr(self.inner, "settings") else {"model": "unknown"}

    def respond(self, messages, tools, on_text=None, **options):
        reply = self.inner.respond(messages, tools, on_text, **options) if on_text else \
            self.inner.respond(messages, tools, **options)
        with self._lock:
            self.calls.append({"fingerprint": fingerprint(messages, tools), "request": shape(messages, tools),
                               "reply": portable(reply)})
            self.save()
        return reply

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        document = {"version": VERSION, "model": self.settings().get("model"), "calls": self.calls}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(document, indent=1, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)


class ReplayModel:
    """Answers from a cassette in order; a different request raises ReplayMismatch."""

    def __init__(self, path):
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        if document.get("version") != VERSION:
            raise ValueError(f"Cassette {path} has an unsupported version; record it again.")
        self.path, self.model = Path(path), document.get("model")
        self.calls, self.position, self._lock = document["calls"], 0, Lock()

    def settings(self):
        return {"model": f"replay:{self.model}"}

    def respond(self, messages, tools, on_text=None, **options):
        with self._lock:
            if self.position >= len(self.calls):
                raise ReplayMismatch(f"The cassette {self.path.name} has only {len(self.calls)} model calls; "
                                     "the harness asked for another. Record it again with --record.")
            recorded = self.calls[self.position]
            if recorded["fingerprint"] != fingerprint(messages, tools):
                raise ReplayMismatch(
                    f"Model call {self.position + 1} of {self.path.name} differs from the recording.\n"
                    f"Recorded: {json.dumps(recorded['request'], ensure_ascii=False)[:600]}\n"
                    f"Now:      {json.dumps(shape(messages, tools), ensure_ascii=False)[:600]}\n"
                    "Behaviour changed; record the cassette again with --record if that was intended.")
            self.position += 1
            return json.loads(json.dumps(recorded["reply"]))

    @property
    def finished(self):
        return self.position == len(self.calls)
