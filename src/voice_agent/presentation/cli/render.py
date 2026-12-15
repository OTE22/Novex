"""Render agent activity, approvals and answers for an interactive terminal without changing session data."""
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime
import time
from time import monotonic

from voice_agent.application.tool_activity import completed_tool, result_metrics
from voice_agent.presentation.cli.syntax import fence_label, highlight
from voice_agent.presentation.cli.theme import Palette, detect_depth


VERBS = {
    "repo__ls": "List", "repo__read": "Read", "repo__write": "Write", "repo__edit": "Edit", "repo__shell": "Shell",
    "worker__ls": "List (sandbox)", "worker__read": "Read (sandbox)", "worker__write": "Write (sandbox)",
    "worker__edit": "Edit (sandbox)", "worker__bash": "Bash (sandbox)", "worker__run_python": "Python (sandbox)",
    "worker__start_python": "Python job (sandbox)", "worker__cd": "Change folder (sandbox)",
    "worker__pwd": "Folder (sandbox)", "worker__diagnostics": "Diagnostics (sandbox)",
    "utility__calculate": "Calculate", "utility__date_time": "Time", "utility__json_lookup": "JSON lookup",
    "delegate_research": "Delegate research", "repo__verify": "Verify in Docker",
}
SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
ASCII_SPINNER = ("-", "\\", "|", "/")
# Two-row half-block wordmark; each row has the same width so a column gradient lines up.
WORDMARK = ("█▄ █ █▀█ █ █ █▀▀ ▀▄▀", "█ ▀█ █▄█ ▀▄▀ ██▄ █ █")
ANSI = re.compile(r"\033\[[0-9;]*m")
CARD_LINES = 15
DIFF_LINES = 40
# Each helper keeps one colour in the live panel, by its number.
HELPER_COLOURS = ("accent", "agent", "success", "tool", "thinking", "brand")
BADGE_TOKENS = {"READ": "accent", "SEARCH": "accent", "EXEC": "tool", "EDIT": "tool", "MCP": "agent",
                "AGENT": "agent", "TOOL": "muted"}
ROUTING_LABELS = {"local": "local only", "quality": "auto · quality", "balanced": "auto · balanced",
                  "economy": "auto · economy"}


def blend(stops, t):
    """Interpolate an RGB colour at position t (0..1) along evenly spaced gradient stops."""
    t = max(0.0, min(1.0, t)) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    f = t - i
    return tuple(round(a + (b - a) * f) for a, b in zip(stops[i], stops[i + 1]))


def tokens(count):
    """Compact token counts: 950, 12.4k, 1.2M."""
    count = count or 0
    if count < 1000:
        return str(int(count))
    if count < 1_000_000:
        return f"{count / 1000:.1f}k".replace(".0k", "k")
    return f"{count / 1_000_000:.1f}M".replace(".0M", "M")


def knowledge_display(result):
    """Show retrieval health and per-hit evidence without printing documents, vectors or user queries."""
    action = result.get("action", "status")
    lines = ["Knowledge · " + ("last model selection" if action == "explain" else action)]
    for kind, label in (("skill", "Skills"), ("wiki", "Wiki")):
        if kind not in result:
            continue
        group = result[kind]
        stats = group["stats"]
        mode = stats["mode"]
        if stats.get("model"):
            mode += " · " + stats["model"]
        lines.append(f"{label} · {stats.get('available', 0)} available · {mode} · {stats.get('elapsed_ms', 0)} ms")
        if stats.get("problem"):
            lines.append("  " + stats["problem"])
        elif stats.get("model"):
            lines.append(f"  {stats['cached']} cached · {stats['embedded']} embedded · {stats['pending']} pending"
                         f" · {stats['embedding_tokens']} embedding tokens")
        for hit in group["matches"]:
            reasons = ["exact name"] if hit.get("exact") else []
            if hit["keyword_rank"]:
                reasons.append(f"keyword rank {hit['keyword_rank']}")
            if hit["similarity"] is not None:
                reasons.append(f"cosine {hit['similarity']:.3f}")
            lines.append("  " + hit["name"] + " · " + ", ".join(reasons))
    if action == "explain" and len(lines) == 1:
        lines.append("No model selection recorded yet.")
    elif action == "search" and not result.get("compiled", {}).get("pages") and not any(
            result.get(k, {}).get("matches") for k in ("skill", "wiki")):
        lines.append("No matching skills or pages.")
    if action in {"status", "rebuild"}:
        lines.append("Use /knowledge search WORDS or /knowledge explain.")
    return "\n".join(lines)


def wiki_display(current):
    """Render direct wiki results for a person while retaining structured JSON in the journal."""
    raw = current.get("message") or ""
    if not current.get("direct") or current["status"] != "done":
        return raw
    history = current.get("history", [])
    calls = history[-2].get("tool_calls") if len(history) >= 2 else None
    if not calls or not calls[0]["function"]["name"].startswith(("wiki__", "knowledge__")):
        return raw
    fn = calls[0]["function"]
    try:
        result = json.loads(raw)
        args = json.loads(fn["arguments"])
    except (ValueError, TypeError):
        return raw
    if not isinstance(result, dict) or not isinstance(args, dict):
        return raw
    if fn["name"] == "knowledge__inspect":
        if "error" in result:
            return "Knowledge · " + str(result["error"])
        compiled = result.get("compiled")
        extra = "\n" + (compiled.get("context") or json.dumps(compiled, ensure_ascii=False, indent=2)) if compiled else ""
        return knowledge_display(result) + extra
    if fn["name"].startswith("knowledge__"):
        if "jobs" in result:
            lines = [f"{r['job']} · {r['status']} · {r.get('metrics', {})} {r.get('failures', [])}" for r in result["jobs"]]
            lines.extend(f"{e['job'][:8]} · {e['kind']} {e['metrics']}" for e in result.get("events", [])[:10])
            if result.get("truncated"):
                lines.append("Showing recent activity. Use /knowledge jobs ID for one job.")
            return "\n".join(lines) or "No knowledge jobs."
        return result.get("context") or json.dumps(result, ensure_ascii=False, indent=2)
    if "error" in result:
        return "Wiki · " + str(result["error"])
    name = fn["name"]
    if name == "wiki__search" and isinstance(result.get("pages"), list):
        if not result["pages"]:
            return "No matching wiki pages." if args.get("query") else "No wiki pages yet. Try /wiki learn after verified work."
        lines = [f"Project wiki · {result['total']} matching pages", *("  " + p for p in result["pages"]),
                 "Use /wiki read PAGE or /wiki links PAGE."]
    elif name == "wiki__read" and "text" in result:
        text = result["text"]
        lines = [result["page"] + " · " + result["version"][:12]]
        if result.get("stale"):
            lines.append("Warning · Evidence changed or is unavailable. Recheck the source files.")
        if text.startswith("<!-- novex-evidence ") and " -->" in text:
            header, _, text = text.partition(" -->")
            try:
                sources = json.loads(header.removeprefix("<!-- novex-evidence "))["sources"]
                lines.append("Sources · " + ", ".join(sources))
            except (KeyError, TypeError, ValueError):
                pass
        lines.append(text.lstrip("\r\n"))
    elif name == "wiki__links" and "backlinks" in result:
        lines = ["Links · " + (", ".join(result["links"]) or "none"),
                 "Backlinks · " + (", ".join(result["backlinks"]) or "none")]
    elif name == "wiki__lint" and "issue_count" in result:
        lines = [f"Wiki · {result['pages']} pages · {result['issue_count']} issues · {result['skipped']} skipped",
                 *("  " + " · ".join(issue) for issue in result["issues"])]
    else:
        return raw
    if result.get("next_offset") is not None:
        lines.append("Continue with /tool " + name + " " + json.dumps({**args, "offset": result["next_offset"]}))
    return "\n".join(lines)


def visible(text):
    """Printed width of painted text."""
    return len(ANSI.sub("", text))


def badge_for(name):
    """The tool-family badge shown on cards: READ, SEARCH, EXEC, EDIT, MCP, AGENT or TOOL."""
    server, _, short = name.rpartition("__")
    if name == "delegate_research" or name.startswith("subagent"):
        return "AGENT"
    if short in {"edit", "write", "propose", "promote", "remember"} or short.startswith(("edit_", "write_")):
        return "EDIT"
    if short in {"shell", "bash", "run_python", "start_python", "verify", "run", "exec"} or "shell" in short:
        return "EXEC"
    if "search" in short or "find" in short or short in {"grep", "glob", "related"}:
        return "SEARCH"
    if short in {"read", "ls", "pwd", "cd", "snapshot", "diagnostics", "inspect", "gaps"} or \
            short.startswith(("read", "list", "get", "browser_snapshot")) or server in {"wiki", "knowledge"}:
        return "READ"
    if server in {"", "repo", "worker", "utility"}:
        return "TOOL"
    return "MCP"


def duration(ms):
    if not isinstance(ms, (int, float)):
        return ""
    return f"{int(ms)}ms" if ms < 1000 else seconds(ms)


def locate(root, path, text):
    """The 1-based line where text starts in a local file, or None when the file or text cannot be found."""
    if not root or not isinstance(path, str) or not text:
        return None
    try:
        base = Path(root).resolve()
        target = (base / path).resolve()
        if not target.is_relative_to(base) or not target.is_file() or target.stat().st_size > 2_000_000:
            return None
        content = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    except (OSError, ValueError, RuntimeError):
        return None
    index = content.find(text.replace("\r\n", "\n"))
    return None if index < 0 else content.count("\n", 0, index) + 1


PLACES = {}


def git_place(root, ttl=5.0):
    """Folder name, Git branch and whether tracked files changed, for the status bar. Cached; one-second timeout."""
    root = str(root)
    now = monotonic()
    cached = PLACES.get(root)
    if cached and now - cached[0] < ttl:
        return cached[1]
    place = {"name": Path(root).name or root}
    try:
        result = subprocess.run(["git", "-C", root, "--no-optional-locks", "status", "--porcelain=v1", "--branch",
                                 "--untracked-files=no"], capture_output=True, encoding="utf-8", errors="replace",
                                timeout=1, stdin=subprocess.DEVNULL)
        if result.returncode == 0 and result.stdout.startswith("## "):
            lines = result.stdout.splitlines()
            head = lines[0][3:]
            branch = head.removeprefix("No commits yet on ").split("...")[0].split(" ")[0]
            place.update(branch="detached" if branch == "HEAD" else branch, dirty=len(lines) > 1)
    except (OSError, subprocess.SubprocessError):
        pass
    PLACES[root] = (now, place)
    return place


def money(value):
    """Dollar amounts with enough precision for small model calls."""
    if value is None:
        return "?"
    if value == 0:
        return "$0"
    return f"${value:.4f}" if value < 1 else f"${value:.2f}"


def seconds(ms):
    value = (ms or 0) / 1000
    return f"{value:.1f}s" if value < 10 else f"{int(value)}s" if value < 60 else f"{int(value // 60)}m {int(value % 60)}s"


def enable_windows_ansi():
    """Turn on virtual terminal processing for a Windows console; report whether ANSI output is safe."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(mode.value & 0x0004 or kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def clean(value):
    """Render remote text without letting control characters act on the terminal."""
    return "".join(c if c.isprintable() or c in "\n\t" else ascii(c)[1:-1] for c in str(value))


class Renderer:
    """Formats harness snapshots as compact agent-style terminal output with safe color and symbol fallbacks."""

    def __init__(self, stream=None, theme=None):
        stream = stream or sys.stdout
        encoding = getattr(stream, "encoding", None) or "ascii"
        self.encoding = encoding
        try:
            "●⎿✓✗╭─╮│╰╯❯⠋".encode(encoding)
            self.unicode = True
        except (UnicodeEncodeError, LookupError):
            self.unicode = False
        depth = detect_depth(stream, theme)
        if depth != "none" and not enable_windows_ansi():
            depth = "none"
        self.palette = Palette(theme, depth)
        self.theme = "plain" if theme == "plain" else self.palette.name
        self.color = depth != "none"
        self.bullet = "●" if self.unicode else "*"
        self.branch = "⎿" if self.unicode else "`-"
        self.ok = "✓" if self.unicode else "+"
        self.fail = "✗" if self.unicode else "x"
        self.prompt = "❯ " if self.unicode else "> "
        self.truecolor = depth == "truecolor"
        # A local folder the agent's repo tools act on, for real diff line numbers, and the status-bar place.
        self.root = None
        self.place = None

    def fit(self, text):
        """Replace symbols, then any character, that the output encoding cannot show."""
        if self.unicode:
            return text
        for symbol, plain in (("·", "-"), ("…", "..."), ("•", "-"), ("✻", "*")):
            text = text.replace(symbol, plain)
        return text.encode(self.encoding, "replace").decode(self.encoding)

    @property
    def depth(self):
        """The colour depth in use. A caller may force colour on, which then uses at least 256 colours."""
        if not self.color:
            return "none"
        if self.truecolor:
            return "truecolor"
        return self.palette.depth if self.palette.depth in {"16", "256"} else "256"

    def paint(self, text, *styles):
        """Apply semantic tokens (accent, tool, success, …), legacy colour names and attributes."""
        if not self.color or not styles:
            return text
        return self.palette.paint(text, styles, self.depth)

    def rgb(self, text, color, bold=False):
        """Paint text in an exact colour, reduced to the terminal's colour depth."""
        if not self.color:
            return text
        return "\033[" + ("1;" if bold else "") + self.palette.foreground(color, self.depth) + "m" + text + "\033[0m"

    def gradient(self, text, bold=False, offset=0.0, span=None):
        """Colour each visible character along the accent-to-agent gradient of the theme."""
        if not self.color:
            return text
        stops = (self.palette.rgb("accent"), self.palette.rgb("thinking"), self.palette.rgb("agent"))
        span = span or max(len(text) - 1, 1)
        return "".join(c if c == " " else self.rgb(c, blend(stops, (i + offset) / span), bold)
                       for i, c in enumerate(text))

    def key(self, text):
        """A keyboard shortcut shown as a small inverse chip."""
        if not self.color:
            return text
        return self.paint(" " + text + " ", "inverse", "muted")

    @staticmethod
    def width():
        return max(40, min(shutil.get_terminal_size((100, 24)).columns, 120))

    def spinner(self, elapsed):
        frames = SPINNER if self.unicode else ASCII_SPINNER
        return frames[int(elapsed * 8) % len(frames)]

    # Header and status ---------------------------------------------------------------------------------------

    def box(self, rows, color="orange", title=""):
        """Draw rows of (plain text, painted text) inside a rounded frame sized to the widest row.

        A title sits in the top border, like a window caption."""
        width = min(max([len(plain) for plain, _ in rows] + [len(title) + 6]) + 4, self.width() - 2)
        h, v = ("─", "│") if self.unicode else ("-", "|")
        tl, tr, bl, br = ("╭", "╮", "╰", "╯") if self.unicode else ("+", "+", "+", "+")
        if title:
            caption = " " + title + " "
            out = [self.paint(tl + h * 2, color) + self.gradient(caption, bold=True)
                   + self.paint(h * max(width - 4 - len(caption), 0) + tr, color)]
        else:
            out = [self.paint(tl + h * (width - 2) + tr, color)]
        for plain, painted in rows:
            if len(plain) > width - 4:
                cut = width - 5
                plain, painted = plain[:cut] + "…", clean(plain[:cut]) + "…"
            out.append(self.paint(v, color) + " " + painted + " " * (width - 3 - len(plain)) + self.paint(v, color))
        out.append(self.paint(bl + h * (width - 2) + br, color))
        return out

    def tier(self, profile, model=None):
        """"free", a price per million tokens, or "" when the catalog has not said."""
        info = profile.get("model_info") or {}
        model = model or profile.get("model") or ""
        if info.get("free") or model.endswith((":free", "-free")):
            return "free"
        rates = info.get("usd_per_token") or {}
        try:
            return f"${float(rates['prompt']) * 1e6:.2f}/${float(rates['completion']) * 1e6:.2f} per M"
        except (KeyError, TypeError, ValueError):
            return ""

    def banner(self, name, state, profile, mode="manual"):
        star = "✻ " if self.unicode else "* "
        model = clean(profile.get("model") or "no model configured")
        tier = self.tier(profile)
        rows = []
        if self.unicode and self.color and clean(name).lower() == "novex" and self.width() >= 60:
            span = len(WORDMARK[0]) - 1
            for line in WORDMARK:
                rows.append(("  " + line, "  " + self.gradient(line, bold=True, span=span)))
            rows.append(("", ""))
        dot = "●" if self.unicode else "*"
        live = self.paint(dot, "green") if model != "no model configured" else self.paint(dot, "yellow")
        rows += [(star + "Welcome to " + clean(name) + "  " + dot + " ready",
                  self.paint(star, "orange") + self.paint("Welcome to " + clean(name), "bold") + "  " + live
                  + self.paint(" ready", "gray")), ("", "")]
        facts = [("model", model + (f"  ({tier})" if tier else "")), ("mode", mode)]
        if state.get("routing"):
            facts.append(("routing", ROUTING_LABELS.get(state["routing"], clean(state["routing"]))))
        window = (profile.get("model_info") or {}).get("context")
        if window:
            facts.append(("context", f"{tokens(window)} tokens"))
        shared = state.get("shared_path")
        if shared:
            facts.append(("folder", clean(shared.get("path", shared.get("name", "")))))
        facts.append(("session", state["id"][:12]))
        for label, value in facts:
            rows.append((f"  {label:<9} {value}", self.paint(f"  {label:<9} ", "gray") + value))
        lines = self.box(rows, title=clean(name) if self.unicode else "")
        hints = (("/", "commands"), ("shift+tab", "mode"), ("esc", "interrupt"), ("ctrl+o", "last thought"),
                 ("/model auto", "routing"))
        if self.color:
            lines.append("  " + "  ".join(self.key(k) + " " + self.paint(v, "gray") for k, v in hints))
        else:
            lines.append("  " + " · ".join(f"{k} {v}" for k, v in hints))
        return self.fit("\n".join(lines))

    # Live status, context and usage ---------------------------------------------------------------------------

    def context_bar(self, used, width=10):
        """A colored gauge of context use: green, then yellow from 60%, red from the 85% auto-compact point."""
        used = max(0.0, min(float(used or 0), 1.0))
        filled = round(used * width)
        full, empty = ("█", "░") if self.unicode else ("#", ".")
        color = "green" if used < 0.6 else "yellow" if used < 0.85 else "red"
        return self.paint(full * filled, color) + self.paint(empty * (width - filled), "gray")

    def working(self, label, elapsed, live=None, extra=""):
        """The live working line: spinner, verb, time, streamed tokens and the interrupt hint."""
        live = live or {}
        parts = [seconds(elapsed * 1000)]
        estimate = live.get("estimated_output_tokens")
        if estimate:
            parts.append(("↓ " if self.unicode else "out ") + tokens(estimate) + " tokens")
        if live.get("attempt"):
            parts.append("fallback " + clean(str(live.get("model") or "")).split("/")[-1])
        parts.append("esc to interrupt")
        star = self.paint(self.spinner(elapsed), "orange")
        return self.fit(f"{star} {self.paint(label + '…', 'orange', 'bold')} {self.paint('(' + ' · '.join(parts) + ')', 'gray')}{extra}")

    def cut(self, line, width):
        """Shorten painted text to a printed width, keeping its colour codes intact."""
        if visible(line) <= width:
            return line
        out, shown, index = [], 0, 0
        while index < len(line) and shown < width - 1:
            match = ANSI.match(line, index)
            if match:
                out.append(match.group())
                index = match.end()
                continue
            out.append(line[index])
            shown += 1
            index += 1
        return "".join(out) + "…" + ("\033[0m" if self.color else "")

    def preview(self, text, rows):
        """The newest lines of an answer being written, rendered like the final answer, at most ``rows`` lines.

        Shown in the live area above the prompt, so the space fills as text and code arrive; the finished answer
        is printed once, in full, when the turn completes."""
        if rows < 1 or not text.strip():
            return []
        lines = clean(text).split("\n")
        tail, dropped = lines[-rows * 3:], lines[:-rows * 3]
        # Inside an open code block, reopen it so the visible part is still highlighted as code.
        fences = [line.strip() for line in dropped if line.strip().startswith("```")]
        if len(fences) % 2:
            tail = [fences[-1]] + tail
        rendered = [line for line in self.answer("\n".join(tail)).split("\n")]
        while rendered and not rendered[0].strip():
            rendered.pop(0)
        width = self.width() - 4
        return ["  " + self.cut(line, width) for line in rendered[-rows:]]

    def pad(self, painted, width):
        """Painted text cut or padded with spaces to exactly ``width`` printed columns."""
        text = self.cut(painted, width) if visible(painted) > width else painted
        return text + " " * max(width - visible(text), 0)

    def helper_panel(self, state, clock, now=None):
        """The live helper panel: a frame with one row per helper of the latest delegation while any still works.

        Each row has a spinner (or a ✓/✗ once finished) in the helper's own colour, its number and role, the
        objective, what it is doing now, a gauge of reads used against its limit, tokens and elapsed time.
        ``clock`` drives the spinners; ``now`` (epoch seconds) measures elapsed time. Returns [] otherwise."""
        rows = list((state.get("helpers") or {}).values())
        if not rows:
            return []
        latest = [row for row in rows if row.get("call") == rows[-1].get("call")]
        working = sum(row.get("status") == "working" for row in latest)
        if not working:
            return []
        now = time.time() if now is None else now
        width = self.width() - 2
        h, v = ("─", "│") if self.unicode else ("-", "|")
        tl, tr, bl, br = ("╭", "╮", "╰", "╯") if self.unicode else ("+", "+", "+", "+")
        title = f" Helpers · {working} of {len(latest)} working "
        top = (self.paint(tl + h * 2, "chrome") + self.gradient(title, bold=True)
               + self.paint(h * max(width - 4 - len(title), 0) + tr, "chrome"))
        inner = width - 4
        stats = [self.helper_stats(row, now) for row in latest]
        stats_width = min(max(visible(text) for text in stats), 30)
        left_width = 14
        flexible = max(inner - left_width - stats_width - 2, 12)
        objective_width = max(flexible * 2 // 5, 8)
        activity_width = flexible - objective_width - 1
        out = [top]
        for row, stat in zip(latest, stats):
            index = int(row.get("index") or 0)
            colour = HELPER_COLOURS[(index - 1) % len(HELPER_COLOURS)]
            status = row.get("status")
            if status == "working":
                icon = self.paint(self.spinner(clock + index * 0.37), colour, "bold")
            elif status == "done":
                icon = self.paint(self.ok, "success", "bold")
            elif status == "failed":
                icon = self.paint(self.fail, "error", "bold")
            else:
                icon = self.paint("-", "muted")
            name = f"#{index}" + (f" {clean(row['role'])}" if row.get("role") else "")
            left = icon + " " + self.paint(name, colour, "bold")
            objective = self.paint(" ".join(clean(str(row.get("objective", ""))).split()), "text")
            doing = row.get("doing")
            if status == "done":
                activity = self.paint("done", "success")
            elif status == "failed":
                activity = self.paint("failed: " + clean(str(row.get("error", ""))), "error")
            elif status == "cancelled":
                activity = self.paint("cancelled", "muted")
            elif isinstance(doing, dict):
                badge = self.badge(doing["tool"])
                target = " ".join(clean(doing.get("target") or VERBS.get(doing["tool"], doing["tool"])).split())
                room = activity_width - visible(badge) - 1
                if len(target) > room > 4 and ("/" in target or "\\" in target):
                    # A path keeps its end: the file name says more than the folders above it.
                    target = ("…" if self.unicode else "...") + target[-(room - 1):]
                activity = badge + " " + self.paint(target, "text")
            else:
                activity = self.paint("thinking…", "thinking", "italic")
            body = (self.pad(left, left_width) + self.pad(objective, objective_width) + " "
                    + self.pad(activity, activity_width) + " " + self.pad(stat, stats_width))
            out.append(self.paint(v, "chrome") + " " + self.pad(body, inner) + " " + self.paint(v, "chrome"))
        out.append(self.paint(bl + h * (width - 2) + br, "chrome"))
        return [self.fit(line) for line in out]

    def helper_stats(self, row, now):
        """A helper's gauge of reads used against its limit, then its tokens and elapsed time."""
        index = int(row.get("index") or 0)
        colour = HELPER_COLOURS[(index - 1) % len(HELPER_COLOURS)]
        reads, limit = int(row.get("reads") or 0), int(row.get("limit") or 0)
        if limit:
            gauge_width = min(limit, 8)
            filled = min(round(reads / limit * gauge_width), gauge_width)
            full, empty = ("▰", "▱") if self.unicode else ("#", ".")
            gauge = self.paint(full * filled, colour) + self.paint(empty * (gauge_width - filled), "muted")
            gauge += self.paint(f" {reads}/{limit}", "muted")
        else:
            gauge = self.paint(f"{reads} read{'s' if reads != 1 else ''}", "muted")
        if isinstance(row.get("seconds"), (int, float)):
            spent = row["seconds"] * 1000
        else:
            try:
                started = datetime.fromisoformat(str(row.get("started_at"))).timestamp()
            except ValueError:
                started = now
            spent = max(now - started, 0) * 1000
        return gauge + self.paint(f" · {tokens(row.get('tokens'))} · {seconds(spent)}", "muted")

    def helpers_badge(self, state):
        """Helpers of the latest delegation while any of them still works, as "working/started", else ""."""
        rows = list((state.get("helpers") or {}).values())
        if not rows:
            return ""
        latest = [row for row in rows if row.get("call") == rows[-1].get("call")]
        working = sum(row.get("status") == "working" for row in latest)
        if not working:
            return ""
        return self.paint(f"{working}/{len(latest)} helper{'s' if len(latest) != 1 else ''} working", "agent", "bold")

    def footer(self, state, profile, badge=""):
        """Bottom status: mode, model and tier, the context gauge, and session tokens and cost."""
        usage = state.get("usage") or {}
        call = state.get("last_call") or {}
        model = clean(call.get("model") or profile.get("model") or "no model").split("/")[-1]
        tier = "free" if call.get("free") else self.tier(profile, call.get("model"))
        context = state.get("context") or {}
        used = context.get("used", 0)
        sep = self.paint(" · ", "gray")
        # (priority, text): when the line is too wide, the lowest-priority pieces are dropped first: tokens,
        # routing, then the folder and branch.
        pieces = [(9, badge)] if badge else []
        helpers = self.helpers_badge(state)
        if helpers:
            pieces.append((9, helpers))
        pieces.append((10, self.paint(model, "accent", "bold") + (self.paint(f" ({tier})", "gray") if tier else "")))
        place = self.place or {}
        if place.get("name"):
            text = self.paint(clean(place["name"]), "text")
            if place.get("branch"):
                text += " " + self.paint(("⎇ " if self.unicode else "@") + clean(place["branch"])
                                         + ("*" if place.get("dirty") else ""), "agent")
            pieces.append((5, text))
        routing = state.get("routing")
        if routing:
            label = ROUTING_LABELS.get(routing, clean(routing))
            pieces.append((4, self.paint(label, "green" if routing == "local" else "magenta", "bold")))
        pieces.append((8, self.paint("[", "chrome") + self.context_bar(used) + self.paint("]", "chrome") + " "
                       + self.paint(f"{round(used * 100)}% context", "gray")))
        spent = tokens(usage.get("total_tokens") or usage.get("input", 0) + usage.get("output", 0))
        pieces.append((3, self.paint(f"{spent} tokens", "gray")))
        cost = usage.get("cost")
        if cost is not None:
            pieces.append((7, self.paint(money(cost), "success")))
        limit = self.width() - 2
        while len(pieces) > 1 and visible(" " + sep.join(text for _, text in pieces)) > limit:
            pieces.remove(min(pieces, key=lambda piece: piece[0]))
        return self.fit(" " + sep.join(text for _, text in pieces))

    def thought(self, live):
        """The collapsed record of a finished thinking phase."""
        mark = "∴" if self.unicode else ":."
        size = tokens(live.get("thinking_chars", 0) // 4)
        return self.fit(self.paint(f"{mark} Thought for {seconds(live.get('thinking_ms'))}", "gray", "italic")
                        + self.paint(f" · ~{size} tokens · ctrl+o to show", "gray"))

    def thinking_lines(self, text):
        """Thinking text, dim and indented, wrapped to the terminal."""
        out = []
        width = self.width() - 4
        for line in clean(text).splitlines():
            while len(line) > width:
                out.append(self.paint("  " + line[:width], "gray", "italic"))
                line = line[width:]
            out.append(self.paint("  " + line, "gray", "italic"))
        return [self.fit(line) for line in out]

    def turn_summary(self, state):
        """One dim line after an answer: steps, tokens in and out, thinking, cost and time."""
        turn = state.get("turn_usage") or {}
        if not turn.get("calls"):
            return ""
        parts = [f"{turn['calls']} model call{'s' if turn['calls'] != 1 else ''}",
                 f"{tokens(turn.get('input'))} in", f"{tokens(turn.get('output'))} out"]
        if turn.get("reasoning"):
            parts.append(f"{tokens(turn['reasoning'])} thinking")
        if "cost" in turn:
            parts.append(money(turn["cost"]))
        parts.append(seconds(turn.get("ms")))
        return self.fit(self.paint("  " + self.branch + "  " + " · ".join(parts), "gray"))

    def cost_report(self, state, profile, accounts=None):
        """The /cost view: session totals, the last call, the context gauge, budgets and provider credit."""
        usage, call, context = state.get("usage") or {}, state.get("last_call") or {}, state.get("context") or {}
        rows = [("Session", f"{tokens(usage.get('input', usage.get('prompt_tokens', 0)))} in · "
                            f"{tokens(usage.get('output', usage.get('completion_tokens', 0)))} out · "
                            f"{tokens(usage.get('reasoning', 0))} thinking · {tokens(usage.get('cached', 0))} cached"),
                ("Cost", money(usage.get("cost")) + (f" ({usage['unpriced_calls']} calls without a price)"
                                                     if usage.get("unpriced_calls") else "")),
                ("Model calls", str(usage.get("calls", 0)))]
        if call:
            rows.append(("Last call", f"{clean(call.get('model'))} · {tokens(call.get('input'))} in · "
                                      f"{tokens(call.get('output'))} out · {money(call.get('cost'))} · {seconds(call.get('ms'))}"
                                      + ("" if call.get("reported") else " · provider sent no usage")))
        if context:
            window = context.get("window_tokens")
            rows.append(("Context", f"{self.context_bar(context.get('used', 0), 20)} {round(context.get('used', 0) * 100)}%"
                                    + (f" of {tokens(window)} tokens" if window else
                                       f" of {tokens(context.get('budget_characters', 0))} characters")
                                    + " · compacts at 85%"))
        budget = profile.get("budget") or {}
        if budget:
            rows.append(("Budget", ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in budget.items())
                         + (f" · raised {state['budget_raises']}x" if state.get("budget_raises") else "")))
        for account in (accounts or {}).get("accounts", []):
            if account.get("error"):
                rows.append((account["provider"], account["error"]))
            else:
                limit = account.get("limit_usd")
                rows.append((account["provider"], ("free tier" if account.get("free_tier") else "paid tier")
                             + f" · {money(account.get('usage_usd'))} used"
                             + (f" of {money(limit)} · {money(account.get('remaining_usd'))} left" if limit else "")))
        return [self.fit(self.paint(f"  {label:<12}", "gray") + value) for label, value in rows]

    def title(self, name, arguments):
        verb = VERBS.get(name, name)
        detail = next((arguments[k] for k in ("command", "path", "query", "source", "expression")
                       if isinstance(arguments.get(k), str)), None)
        if detail is None and name.endswith(("__ls", "__pwd")):
            detail = "."
        if name == "delegate_research" and isinstance(arguments.get("objectives"), list):
            detail = f"{len(arguments['objectives'])} objectives"
        if detail is None:
            return self.paint(verb, "bold")
        detail = " ".join(clean(detail).split())
        limit = self.width() - len(verb) - 8
        if len(detail) > limit:
            detail = detail[:max(limit - 1, 10)] + "…"
        return self.paint(verb, "bold") + self.paint("(", "gray") + detail + self.paint(")", "gray")

    def pill(self, text, token):
        """A bracketed badge such as [EXEC], bold in its semantic colour."""
        return self.paint("[" + text + "]", token, "bold")

    def badge(self, name):
        label = badge_for(name)
        return self.pill(label, BADGE_TOKENS[label])

    def tool_line(self, name, arguments):
        """The line printed when a call starts: bullet, family badge and the call's title."""
        token = BADGE_TOKENS[badge_for(name)]
        return self.fit(self.paint(self.bullet, token) + " " + self.badge(name) + " " + self.title(name, arguments))

    def card(self, heading, body, status="ok", ms=None):
        """A framed card: status icon, heading and right-aligned duration on top, then body rows.

        Rows are (plain, painted) pairs; a row longer than the card is cut and keeps the colour of its prefix."""
        width = self.width() - 2
        h, v = ("─", "│") if self.unicode else ("-", "|")
        tl, tr, bl, br = ("╭", "╮", "╰", "╯") if self.unicode else ("+", "+", "+", "+")
        icon = {"ok": self.paint(self.ok, "success", "bold"), "error": self.paint(self.fail, "error", "bold"),
                "warn": self.paint(self.fail, "tool", "bold")}[status]
        took = duration(ms)
        tail = (" " + self.paint(took, "muted") + " ") if took else ""
        room = width - 4 - visible(icon) - 1 - visible(tail) - 3
        if visible(heading) > room:
            heading = ANSI.sub("", heading)[:max(room - 1, 8)] + "…"
        fill = width - (3 + visible(icon) + 1 + visible(heading) + 1) - visible(tail) - 2
        lines = [self.paint(tl + h + " ", "chrome") + icon + " " + heading + " "
                 + self.paint(h * max(fill, 1), "chrome") + tail + self.paint(h + tr, "chrome")]
        for plain, painted in body:
            if len(plain) > width - 3:
                painted = self.paint(plain[:width - 4] + "…", *(("muted",) if painted == plain else ()))
            lines.append(self.paint(v, "chrome") + " " + painted)
        lines.append(self.paint(bl + h * (width - 2) + br, "chrome"))
        return [self.fit(line) for line in lines]

    def clipped(self, rows, limit=CARD_LINES):
        """Keep the first rows and count the rest, as '… (+N lines hidden)'."""
        if len(rows) <= limit:
            return rows
        hidden = f"… (+{len(rows) - limit} lines hidden)"
        return rows[:limit] + [(hidden, self.paint(hidden, "muted", "italic"))]

    def diff_lines(self, old, new, path="", start=None, limit=DIFF_LINES):
        """Unified diff rows with old and new line numbers, as (plain, painted) pairs.

        ``start`` is where the old text begins in its file; without it numbering starts at 1 for the change."""
        old_lines = old.replace("\r\n", "\n").split("\n") if old else []
        new_lines = new.replace("\r\n", "\n").split("\n") if new else []
        shown_old = highlight(self, "\n".join(old_lines), path=path) if old_lines else []
        shown_new = highlight(self, "\n".join(new_lines), path=path) if new_lines else []
        base = start or 1
        rows = []
        groups = list(difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_grouped_opcodes(3))
        for group in groups:
            if rows:
                gap = "     ⋯" if self.unicode else "     ..."
                rows.append((gap, self.paint(gap, "muted")))
            for tag, i1, i2, j1, j2 in group:
                if tag == "equal":
                    for k in range(i2 - i1):
                        rows.append(self.diff_row(base + i1 + k, base + j1 + k, " ", old_lines[i1 + k], shown_old[i1 + k]))
                    continue
                for k in range(i1, i2):
                    rows.append(self.diff_row(base + k, None, "-", old_lines[k]))
                for k in range(j1, j2):
                    rows.append(self.diff_row(None, base + k, "+", new_lines[k]))
        if not rows:
            rows.append(("No change.", self.paint("No change.", "muted")))
        return self.clipped(rows, limit)

    def diff_row(self, old, new, marker, text, painted=None):
        text = clean(text).replace("\t", "    ")
        gutter = f"{old or '':>4} {new or '':>4} "
        plain = gutter + marker + " " + text
        if marker == "-":
            body = self.paint(marker + " " + text, "error")
        elif marker == "+":
            body = self.paint(marker + " " + text, "success")
        else:
            body = "  " + (painted if painted is not None and self.color else text)
        return plain, self.paint(gutter, "chrome" if marker == " " else "muted") + body

    def edit_rows(self, name, arguments, applied):
        """Diff rows for an edit or write. ``applied`` says whether the file already holds the new text."""
        path = arguments.get("path") if isinstance(arguments.get("path"), str) else ""
        local = self.root if name.startswith("repo__") else None
        if name.endswith("__edit"):
            old, new = str(arguments.get("old_text", "")), str(arguments.get("new_text", ""))
            start = locate(local, path, new if applied else old)
        else:
            old, new, start = "", str(arguments.get("text", "")), 1
        rows = self.diff_lines(old, new, path, start)
        if start is None:
            note = "line numbers are relative to this change"
            rows.insert(0, (note, self.paint(note, "muted", "italic")))
        return rows

    def code_rows(self, code, language="", path="", prefix=""):
        """Highlighted code as (plain, painted) rows."""
        code = clean(code).replace("\t", "    ")
        lines = code.split("\n")
        painted = highlight(self, code, language, path)
        return [(prefix + plain, (self.paint(prefix, "muted") if prefix else "") + shown)
                for plain, shown in zip(lines, painted)]

    def result_lines(self, state):
        """The call that just completed in a snapshot, as one card."""
        fn, result = completed_tool(state)
        try:
            arguments = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            arguments = {}
        return self.tool_card(fn.get("name", ""), arguments if isinstance(arguments, dict) else {}, result,
                              state.get("last_step_ms"))

    def tool_card(self, name, arguments, result, ms=None):
        """A completed call: status, badge, title, duration and a short, clipped result."""
        metrics = result_metrics(result)
        heading = self.badge(name) + " " + self.title(name, arguments)
        text = lambda value, *styles: (value, self.paint(value, *styles))
        if isinstance(result, dict) and result.get("error"):
            return self.card(heading, [text("Error: " + clean(result["error"])[:300], "error")], "error", ms)
        if "exit_code" in metrics:
            code = metrics["exit_code"]
            status = f"exit {code}" + (" · timed out" if isinstance(result, dict) and result.get("timed_out") else "")
            body = [text(status, "success" if code == 0 and "timed out" not in status else "error", "bold")]
            output = result.get("output") if isinstance(result, dict) else None
            if isinstance(output, str) and output.strip():
                body += self.clipped([text(clean(line).replace("\t", "    "), "muted")
                                      for line in output.rstrip().splitlines()])
            return self.card(heading, body, "ok" if code == 0 and "timed out" not in status else "error", ms)
        if name == "delegate_research" and isinstance(result, list):
            done = sum(isinstance(row, dict) and "answer" in row for row in result)
            body = [text(f"{done} of {len(result)} helpers answered", "bold")]
            for number, row in enumerate(result[:6], 1):
                if not isinstance(row, dict):
                    continue
                role = f"{clean(str(row['role']))} · " if row.get("role") else ""
                topic = " ".join(clean(str(row.get("objective", ""))).split())[:self.width() - 30]
                changes = row.get("changes") if isinstance(row.get("changes"), list) else []
                proposed = f" · {len(changes)} change{'s' if len(changes) != 1 else ''} proposed" if changes else ""
                if isinstance(row.get("shared"), list) and row["shared"]:
                    proposed += f" · shared {len(row['shared'])} finding{'s' if len(row['shared']) != 1 else ''}"
                lead = f"{number}. {role}{topic} · "
                if row.get("error"):
                    mark = "failed: " + clean(str(row["error"]))[:80]
                    body.append((lead + mark, self.paint(f"{number}.", "agent", "bold") + lead[len(str(number)) + 1:]
                                 + self.paint(mark, "error")))
                else:
                    mark = f"{row.get('reads', 0)} reads{proposed}"
                    body.append((lead + mark, self.paint(f"{number}.", "agent", "bold") + lead[len(str(number)) + 1:]
                                 + self.paint(mark, "muted")))
            return self.card(heading, body, "ok" if done or not result else "error", ms)
        if isinstance(result, dict) and result.get("edited"):
            count = result.get("replacements", 1)
            body = [text(f"Edited · {count} replacement{'s' if count != 1 else ''}", "success")]
            return self.card(heading, body + self.edit_rows(name, arguments, True)[:CARD_LINES + 1], "ok", ms)
        if isinstance(result, dict) and result.get("written"):
            body = [text(f"Wrote {result.get('bytes', 0)} bytes", "success")]
            return self.card(heading, body + self.edit_rows(name, arguments, True)[:CARD_LINES + 1], "ok", ms)
        if isinstance(result, dict) and isinstance(result.get("entries"), list):
            summary = f"{len(result['entries'])} entries"
        elif isinstance(result, dict) and isinstance(result.get("text"), str):
            summary = f"{result['text'].count(chr(10)) + 1} lines"
            if result.get("next_offset"):
                summary += " (more available)"
        elif name == "delegate_research":
            summary = "Research complete"
        else:
            summary = "Done"
        return self.card(heading, [text(summary, "muted")], "ok", ms)

    def rejected_lines(self, state):
        """A refused call: the model is asked to correct it, nothing ran."""
        fn, result = completed_tool(state)
        error = result.get("error", "") if isinstance(result, dict) else ""
        arguments = {}
        try:
            arguments = json.loads(fn.get("arguments", "{}"))
        except ValueError:
            pass
        name = fn.get("name", "tool")
        heading = self.badge(name) + " " + self.title(name, arguments if isinstance(arguments, dict) else {})
        lead = "Invalid call, asking the model to fix it: "
        detail = clean(error)[:240]
        return self.card(heading, [(lead + detail, self.paint(lead, "tool") + self.paint(detail, "muted"))], "warn")

    # Approval ------------------------------------------------------------------------------------------------

    def chip(self, key, token):
        """A keyboard choice: an inverse key cap with colour, or [k] on plain output."""
        if not self.color:
            return "[" + key + "]"
        return self.paint(" " + key.upper() + " ", "inverse", token, "bold")

    def approval_card(self, call, always=None):
        """Show a proposal for review. ``always`` names the mode that answer ``a`` switches to, if any helps."""
        name, arguments = call["tool"], call.get("arguments") or {}
        width = self.width() - 2
        top, side, bottom, rule = ("┏━ ", "┃ ", "┗", "━") if self.unicode else ("+= ", "| ", "+", "=")
        warn = "⚠" if self.unicode else "!"
        caption = f"{warn} Permission required · "
        lines = [self.paint(top + caption, "tool", "bold") + self.badge(name) + " "
                 + self.paint(rule * max(width - len(top) - len(caption) - len(badge_for(name)) - 3, 2), "tool")]

        def add(plain, painted):
            if len(plain) > width - 2:
                painted = self.paint(plain[:width - 3] + "…")
            lines.append(self.paint(side, "tool") + painted)

        def row(text="", *styles):
            text = clean(text).replace("\t", "    ")
            add(text, self.paint(text, *styles))

        heading = clean(VERBS.get(name, name))
        if isinstance(arguments.get("path"), str):
            heading += " " + clean(arguments["path"])
        row(heading, "bold")
        if call.get("boundary"):
            row("Execution boundary: " + call["boundary"], "gray")
        if isinstance(call.get("proposed_by"), str):
            row(f"Proposed by {call['proposed_by']}", "gray")
        if call.get("knowledge_review"):
            review = json.dumps({"request": arguments, "review": call["knowledge_review"]}, ensure_ascii=False, indent=2)
            for line in review.splitlines():
                for start in range(0, len(line), max(1, width - 2)):
                    row(line[start:start + width - 2])
        elif name in {"wiki__propose", "wiki__promote"}:
            if name == "wiki__promote":
                label = "Share with ALL projects. Review for private data. Source " + arguments["page"]
            else:
                mode = "Replace" if arguments.get("version") else "Create"
                scope = "team checkout" if arguments["page"].startswith("@team/") else "private project wiki"
                label = f"{mode} in {scope} · {arguments['page']}"
            sources = arguments.get("sources", [])
            for line in [label, *arguments["text"].splitlines(), *(["Sources", *sources] if sources else [])]:
                for start in range(0, max(len(line), 1), max(1, width - 2)):
                    row(line[start:start + width - 2])
        elif name == "repo__verify":
            review = call.get("verification") or {}
            network = "on" if review.get("network") else "off"
            row(f"Disposable Docker copy, network {network}.", "gray")
            image_policy = "Docker may pull it" if review.get("network") or review.get("setup") else "preloaded image only"
            row("Image: " + review.get("image", "unknown") + " (" + image_policy + ").", "gray")
            if review.get("setup"):
                row("Image setup may run with network access.", "yellow")
            if "check" in arguments:
                row("Configured check: " + arguments["check"])
            command = review.get("command") or arguments.get("command", "")
            for plain, painted in self.code_rows(command, "bash", prefix="$ "):
                add(plain, painted)
            for item in [*arguments.get("edits", []), *arguments.get("files", [])]:
                row("Candidate change in copy: " + item["path"], "yellow")
        elif name.endswith("__edit"):
            for plain, painted in self.edit_rows(name, arguments, False):
                add(plain, painted)
            if arguments.get("replace_all"):
                row("Replaces every match.", "yellow")
        elif name.endswith("__write"):
            text = str(arguments.get("text", "")).splitlines()
            row(("Overwrites the existing file." if arguments.get("overwrite") else "Creates a new file.")
                + f" {len(text)} lines.", "gray")
            for plain, painted in self.edit_rows(name, arguments, False):
                add(plain, painted)
        elif isinstance(arguments.get("command"), str):
            commands = arguments["command"].splitlines()
            for index, (plain, painted) in enumerate(self.code_rows("\n".join(commands[:15]), "bash")):
                lead = "$ " if index == 0 else "  "
                add(lead + plain, self.paint(lead, "muted") + painted)
            where = "your computer, in the shared folder" if name.startswith("repo__") else "the isolated sandbox"
            row(f"Runs on {where}.", "gray")
        elif isinstance(arguments.get("source"), str):
            for plain, painted in self.code_rows("\n".join(arguments["source"].splitlines()[:15]), "python"):
                add(plain, painted)
            row("Runs in the isolated sandbox.", "gray")
        else:
            for plain, painted in self.code_rows("\n".join(
                    json.dumps(arguments, ensure_ascii=False, indent=2).splitlines()[:20]), "json"):
                add(plain, painted)
        lines.append(self.paint(bottom + rule * (width - 1), "tool"))
        choices = "  " + self.paint("Allow this action?", "bold") + "  " + self.chip("y", "success") + " yes  "
        if always:
            label = "yes, and accept edits from now on" if always == "accept-edits" else "yes, and switch to auto mode"
            choices += self.chip("a", "accent") + f" {label}  "
        choices += self.chip("s", "tool") + " skip this one  "
        lines.append(choices + self.chip("n", "error") + " no")
        return self.fit("\n".join(lines))

    # Answers and notices -------------------------------------------------------------------------------------

    def mode_badge(self, mode):
        """Toolbar text for a permission mode; manual mode shows nothing, like other coding agents."""
        arrows = "⏵⏵ " if self.unicode else ">> "
        text = {"accept-edits": (arrows + "accept edits on", "magenta"), "auto": (arrows + "auto mode on", "yellow"),
                "plan": ("‖ plan mode on" if self.unicode else "|| plan mode on", "cyan")}.get(mode)
        if not text:
            return ""
        return self.fit(self.paint(text[0], text[1], "bold") + self.paint(" (shift+tab to cycle)", "gray"))

    def answer(self, text):
        out, fenced, block, language, path = [], False, [], "", ""
        bar = "│" if self.unicode else "|"

        def flush():
            for shown in highlight(self, "\n".join(block), language, path) if block else []:
                out.append(self.paint("  " + bar + " ", "chrome") + shown)
            block.clear()

        for line in clean(text).splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                fenced = not fenced
                if fenced:
                    language, path = fence_label(stripped[3:].strip())
                    title = " · ".join(part for part in (language, path) if part) or "code"
                    out.append(self.paint("  " + ("╭─ " if self.unicode else "+- "), "chrome")
                               + (self.paint(title, "accent", "bold") if language or path else self.paint(title, "muted")))
                else:
                    flush()
                    out.append(self.paint("  ╰─" if self.unicode else "  +-", "chrome"))
                continue
            if fenced:
                block.append(line.replace("\t", "    "))
                continue
            heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
            if heading:
                level = len(heading.group(1))
                if level == 1:
                    out.append(self.gradient(heading.group(2), bold=True))
                else:
                    mark = ("▍ " if self.unicode else "# ") if level == 2 else ""
                    out.append(self.paint(mark, "orange") + self.paint(heading.group(2), "bold"))
                continue
            if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
                out.append(self.paint(("─" if self.unicode else "-") * min(self.width() - 4, 48), "gray"))
                continue
            quote = re.match(r"^\s*>\s?(.*)$", line)
            if quote:
                out.append(self.paint("  " + bar + " ", "orange") + self.paint(self.inline(quote.group(1)), "italic"))
                continue
            bullet = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
            if bullet:
                line = bullet.group(1) + self.paint("• " if self.unicode else "- ", "orange") + bullet.group(2)
            numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
            if numbered:
                line = numbered.group(1) + self.paint(numbered.group(2) + ".", "orange", "bold") + " " + numbered.group(3)
            out.append(self.inline(line))
        flush()
        return self.fit("\n".join(out))

    def inline(self, line):
        if not self.color:
            return line
        line = re.sub(r"\*\*(.+?)\*\*", lambda m: self.paint(m.group(1), "bold"), line)
        line = re.sub(r"(?<![*\w])\*([^*\s][^*]*?)\*(?![*\w])", lambda m: self.paint(m.group(1), "italic"), line)
        line = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                      lambda m: self.paint(m.group(1), "blue") + self.paint(" (" + m.group(2) + ")", "gray"), line)
        return re.sub(r"`([^`]+)`", lambda m: self.paint(m.group(1), "cyan"), line)

    def notice(self, kind, text):
        styles = {"ok": ("green",), "error": ("red",), "warn": ("yellow",), "info": ("gray",)}[kind]
        mark = {"ok": self.ok, "error": self.fail, "warn": "▲" if self.unicode else "!", "info": self.branch}[kind]
        return self.fit(self.paint(mark, *styles, "bold") + " " + self.paint(clean(text), *(styles if kind != "ok" else ())))
