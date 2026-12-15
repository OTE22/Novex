"""A scripted walk through every terminal state, for previewing the interface without a service or a model."""
import sys
from datetime import datetime, timezone
from time import monotonic, sleep, time

from .render import Renderer
from .view import TerminalView

LOGIN = '''def login(request):
    user = authenticate(request.form["email"], request.form["password"])
    if user is None:
        return error(401, "Invalid credentials")
    return issue_session(user)'''
LIMITED = '''@rate_limit(per_minute=5, key=client_address)
def login(request):
    user = authenticate(request.form["email"], request.form["password"])
    if user is None:
        return error(401, "Invalid credentials")
    return issue_session(user)'''
FAILURE = "\n".join(["============================= test session starts =============================",
                     "collected 48 items", "",
                     "tests/test_auth.py ....F..................", "tests/test_limits.py ...F.", "",
                     "================================== FAILURES ===================================",
                     "____________________ test_sixth_attempt_is_rejected ____________________",
                     "    def test_sixth_attempt_is_rejected(client):",
                     "        for _ in range(5):",
                     "            client.post('/login', data=BAD)",
                     ">       assert client.post('/login', data=BAD).status_code == 429",
                     "E       assert 401 == 429",
                     "E        +  where 401 = <Response 401>.status_code", "",
                     "tests/test_limits.py:18: AssertionError",
                     "____________________ test_limit_is_per_client ____________________",
                     "E       KeyError: 'REMOTE_ADDR'",
                     "src/auth/limits.py:9: KeyError",
                     "=========================== short test summary info ===========================",
                     "FAILED tests/test_limits.py::test_sixth_attempt_is_rejected - assert 401 == 429",
                     "FAILED tests/test_limits.py::test_limit_is_per_client - KeyError: 'REMOTE_ADDR'",
                     "========================= 2 failed, 46 passed in 2.41s ========================="])
ANSWER = """# Login is now rate limited

Failed sign-ins are capped at **5 per minute** for each client address. The sixth attempt gets `429 Too Many Requests`.

## What changed
1. `src/auth/login.py` uses the new `@rate_limit` decorator.
2. `src/auth/limits.py` reads the client address from the forwarded header, then falls back to `REMOTE_ADDR`.
3. Two tests cover the limit and confirm it applies per client.

```python path=src/auth/limits.py
def client_address(request):
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.environ.get("REMOTE_ADDR", "unknown")
```

> The limiter keeps counts in memory. With several workers, point it at Redis.

---
All **48 tests** pass."""


class DemoScenario:
    """Plays a fixed coding task through TerminalView with realistic pacing. It calls no service and no model."""

    def __init__(self, stream=None, theme=None, fast=False, answer=None):
        self.stream = stream or sys.stdout
        self.renderer = Renderer(self.stream, theme)
        self.view = TerminalView(self.renderer, self.print)
        self.interactive = self.renderer.color and getattr(self.stream, "isatty", lambda: False)() and not fast
        self.fast = fast
        # How an approval is answered: a callable that returns y, a, s or n. Without a terminal it allows.
        self.answer = answer or (self.ask if self.interactive and sys.stdin.isatty() else lambda: "y")
        self.state = {"id": "demo7f3a91c2e4", "routing": "balanced", "context": {"used": 0.08},
                      "usage": {"total_tokens": 0, "cost": 0.0},
                      "shared_path": {"name": "acme-api", "path": "~/code/acme-api", "kind": "folder"}}
        self.profile = {"model": "anthropic/claude-sonnet", "model_info": {"context": 200_000},
                        "fallbacks": ["openai/gpt-mini"]}
        self.renderer.place = {"name": "acme-api", "branch": "feat/login-limit", "dirty": False}

    def print(self, text=""):
        self.stream.write(text + "\n")
        self.stream.flush()

    def pause(self, seconds):
        if not self.fast:
            sleep(seconds)

    def ask(self):
        try:
            choice = input("  " + self.renderer.paint("Your choice [y/a/s/n]: ", "tool", "bold")).strip().lower()
        except EOFError:
            choice = "y"
        return choice[:1] or "y"

    def spin(self, name, arguments, seconds):
        """A live spinner on one line, redrawn in place and cleared, so nothing is left in the scrollback."""
        r = self.renderer
        if not self.interactive:
            return
        started = monotonic()
        while (elapsed := monotonic() - started) < seconds:
            line = (" " + r.paint(r.spinner(elapsed), "tool") + " " + r.badge(name) + " " + r.title(name, arguments)
                    + r.paint(f" · {elapsed:.1f}s", "muted"))
            self.stream.write("\r\033[2K" + line)
            self.stream.flush()
            sleep(0.08)
        self.stream.write("\r\033[2K")
        self.stream.flush()

    def team_at(self, elapsed, now):
        """The two demo helpers' rows ``elapsed`` seconds into their delegation: what each does, reads, tokens."""
        started = datetime.fromtimestamp(now - elapsed, timezone.utc).isoformat(timespec="seconds")
        plans = (("tests", "How do tests create requests?", 3.0,
                  ((0.5, "thinking"), (1.3, ("repo__read", "tests/conftest.py")), (2.1, ("repo__search", "client.post(")),
                   (2.6, ("repo__read", "tests/test_login.py")), (3.0, "thinking"))),
                 ("config", "Is a limiter already configured?", 2.5,
                  ((0.8, "thinking"), (1.5, ("repo__read", "src/auth/limits.py")),
                   (2.1, ("repo__read", "config/settings.py")), (2.5, "thinking"))))
        rows = {}
        for index, (role, objective, finish, steps) in enumerate(plans, 1):
            row = {"call": "demo", "index": index, "role": role, "objective": objective, "limit": 4,
                   "started_at": started}
            reads = sum(1 for until, step in steps if step != "thinking" and until <= elapsed)
            if elapsed >= finish:
                row.update(status="done", reads=reads, tokens=reads * 2_900 + 1_100, seconds=finish)
            else:
                step = next(step for until, step in steps if elapsed < until)
                row.update(status="working", reads=reads, tokens=int(elapsed * 2_300),
                           doing=step if step == "thinking" else {"tool": step[0], "target": step[1]})
            rows[f"demo/{index}"] = row
        return {"helpers": rows}

    def team(self, seconds):
        """The live helper panel, redrawn in place while the helpers work, then cleared."""
        r, now = self.renderer, time()
        if not self.interactive:
            self.print("\n".join(r.helper_panel(self.team_at(1.4, now), 0.0, now)))
            return
        started, drawn = monotonic(), 0
        while (elapsed := monotonic() - started) < seconds:
            lines = r.helper_panel(self.team_at(elapsed, now + elapsed), elapsed, now + elapsed)
            if not lines:
                break
            self.stream.write(("\033[%dF" % drawn if drawn else "") + "\033[J" + "\n".join(lines) + "\n")
            self.stream.flush()
            drawn = len(lines)
            sleep(0.08)
        self.stream.write(("\033[%dF" % drawn if drawn else "") + "\033[J")
        self.stream.flush()

    def stream_text(self, text):
        """Thinking arrives word by word on a terminal, and all at once elsewhere."""
        r = self.renderer
        if not self.interactive:
            self.view.on_thinking(text)
            return
        for line in text.splitlines():
            self.stream.write("  ")
            for word in line.split(" "):
                self.stream.write(r.paint(word + " ", "thinking", "italic"))
                self.stream.flush()
                sleep(0.025)
            self.stream.write("\n")

    def spend(self, tokens, cost, used):
        usage = self.state["usage"]
        usage["total_tokens"] += tokens
        usage["cost"] = round(usage["cost"] + cost, 4)
        self.state["context"]["used"] = used

    def status(self):
        self.print(self.renderer.paint("─" * (self.renderer.width() - 2) if self.renderer.unicode else
                                       "-" * (self.renderer.width() - 2), "chrome"))
        self.print(self.view.on_status(self.state, self.profile, self.renderer.mode_badge("manual")))

    def run(self):
        r, view = self.renderer, self.view
        self.print(r.banner("Novex", self.state, self.profile, "manual"))
        self.status()
        self.print()
        prompt = "Add rate limiting to the login endpoint and make sure the tests pass."
        self.print(r.paint(r.prompt, "accent", "bold") + prompt)
        self.pause(0.6)
        self.print()
        self.print(r.paint(("∴ " if r.unicode else ":. ") + "Thinking", "thinking", "bold"))
        self.stream_text("The login handler has no throttling. I should read it, find any existing limiter,\n"
                         "and check how tests build requests before proposing an edit.")
        self.spend(2_100, 0.0063, 0.11)
        self.pause(0.3)

        read = {"path": "src/auth/login.py"}
        self.spin("repo__read", read, 0.7)
        view.on_tool_end("repo__read", read, {"text": LOGIN}, 38)
        search = {"query": "rate_limit"}
        self.spin("repo__search", search, 0.9)
        view.on_tool_end("repo__search", search, {"entries": ["src/auth/limits.py", "tests/test_limits.py"]}, 112)

        helpers = {"objectives": ["How do tests create requests?", "Is a limiter already configured?"]}
        self.print(" " + r.badge("delegate_research") + " " + r.title("delegate_research", helpers))
        self.team(3.2)
        view.on_tool_end("delegate_research", helpers, [
            {"objective": "How do tests create requests?", "role": "tests", "answer": "Flask test client", "reads": 4},
            {"objective": "Is a limiter already configured?", "role": "config", "answer": "Yes, unused", "reads": 3}],
            4_820)
        self.spend(5_400, 0.0162, 0.19)

        edit = {"path": "src/auth/login.py", "old_text": LOGIN, "new_text": LIMITED}
        view.on_approval({"tool": "repo__edit", "arguments": edit, "boundary": "local repository"}, "accept-edits")
        choice = self.answer()
        self.print(r.notice("ok" if choice in {"y", "a"} else "info",
                            {"y": "Allowed once.", "a": "Allowed. Accepting edits for the rest of this session.",
                             "s": "Skipped this edit.", "n": "Declined."}.get(choice, "Allowed once.")))
        if choice in {"y", "a"}:
            view.on_tool_end("repo__edit", edit, {"edited": True, "replacements": 1}, 21)

        test = {"command": "uv run pytest -q"}
        self.spin("repo__shell", test, 2.4)
        view.on_tool_end("repo__shell", test, {"exit_code": 1, "output": FAILURE}, 2_412)
        view.on_error("2 tests failed. Reading the limiter to fix the client address.", "warn")
        self.spend(3_900, 0.0117, 0.27)

        view.on_diff("src/auth/limits.py", 'def client_address(request):\n    return request.environ["REMOTE_ADDR"]',
                     'def client_address(request):\n    forwarded = request.headers.get("X-Forwarded-For", "")\n'
                     '    return forwarded.split(",")[0].strip() or request.environ.get("REMOTE_ADDR", "unknown")', 7)
        self.spin("repo__shell", test, 2.0)
        view.on_tool_end("repo__shell", test, {"exit_code": 0, "output": "48 passed in 2.37s"}, 2_371)
        self.spend(2_800, 0.0084, 0.31)
        self.renderer.place["dirty"] = True

        view.on_answer(ANSWER, r.turn_summary({"turn_usage": {"calls": 6, "input": 12_400, "output": 1_800,
                                                              "reasoning": 900, "cost": 0.0426, "ms": 14_200}}))
        self.status()
        return 0


def run_demo(theme=None, fast=False, stream=None):
    return DemoScenario(stream, theme, fast).run()
