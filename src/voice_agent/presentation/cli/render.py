"""Render agent activity, approvals and answers for an interactive terminal without changing session data."""
import json
import os
import re
import shutil
import sys

from voice_agent.application.tool_activity import completed_tool, result_metrics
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

    def pill(self, text, token):
        """A bracketed badge such as [EXEC], bold in its semantic colour."""
        return self.paint("[" + text + "]", token, "bold")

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

    def footer(self, state, profile, badge=""):
        """Bottom status: mode, model and tier, the context gauge, and session tokens and cost."""
        usage = state.get("usage") or {}
        call = state.get("last_call") or {}
        model = clean(call.get("model") or profile.get("model") or "no model").split("/")[-1]
        tier = "free" if call.get("free") else self.tier(profile, call.get("model"))
        context = state.get("context") or {}
        used = context.get("used", 0)
        sep = self.paint(" · ", "gray")
        pieces = [badge] if badge else []
        pieces.append(self.paint(model, "bold") + (self.paint(f" ({tier})", "gray") if tier else ""))
        routing = state.get("routing")
        if routing:
            label = ROUTING_LABELS.get(routing, clean(routing))
            pieces.append(self.paint(label, "green" if routing == "local" else "magenta", "bold"))
        pieces.append(self.context_bar(used) + " " + self.paint(f"{round(used * 100)}% context", "gray"))
        spent = tokens(usage.get("total_tokens") or usage.get("input", 0) + usage.get("output", 0))
        cost = usage.get("cost")
        pieces.append(self.paint(f"{spent} tokens", "gray") + (sep + self.paint(money(cost), "gray") if cost is not None else ""))
        return self.fit(" " + sep.join(pieces))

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

    def tool_line(self, name, arguments):
        return self.fit(self.paint(self.bullet, "cyan") + " " + self.title(name, arguments))

    def result_lines(self, state):
        fn, result = completed_tool(state)
        name = fn.get("name", "")
        metrics = result_metrics(result)
        duration = state.get("last_step_ms")
        timing = f" · {duration / 1000:.1f}s" if isinstance(duration, (int, float)) else ""
        lead = "  " + self.paint(self.branch, "gray") + "  "
        if isinstance(result, dict) and result.get("error"):
            return [self.fit(lead + self.paint("Error: " + clean(result["error"])[:300], "red"))]
        if "exit_code" in metrics:
            code = metrics["exit_code"]
            status = self.paint(f"exit {code}", "green" if code == 0 else "red")
            if isinstance(result, dict) and result.get("timed_out"):
                status += self.paint(" · timed out", "red")
            lines = [lead + status + self.paint(timing, "gray")]
            output = result.get("output") if isinstance(result, dict) else None
            if isinstance(output, str) and output.strip():
                shown = output.rstrip().splitlines()
                for line in shown[:6]:
                    lines.append("     " + self.paint(clean(line)[:self.width() - 6], "gray"))
                if len(shown) > 6:
                    lines.append("     " + self.paint(f"… {len(shown) - 6} more lines", "gray"))
            return [self.fit(line) for line in lines]
        if isinstance(result, dict) and isinstance(result.get("entries"), list):
            summary = f"{len(result['entries'])} entries"
        elif isinstance(result, dict) and isinstance(result.get("text"), str):
            summary = f"{result['text'].count(chr(10)) + 1} lines"
            if result.get("next_offset"):
                summary += " (more available)"
        elif isinstance(result, dict) and result.get("edited"):
            count = result.get("replacements", 1)
            summary = f"Edited · {count} replacement{'s' if count != 1 else ''}"
        elif isinstance(result, dict) and result.get("written"):
            summary = f"Wrote {result.get('bytes', 0)} bytes"
        elif name == "delegate_research" and isinstance(result, list):
            done = sum(isinstance(row, dict) and "answer" in row for row in result)
            summary = f"{done} of {len(result)} helpers answered"
            lines = [lead + summary + self.paint(timing, "gray")]
            for number, row in enumerate(result[:6], 1):
                if not isinstance(row, dict):
                    continue
                role = f"{clean(str(row['role']))} · " if row.get("role") else ""
                topic = " ".join(clean(str(row.get("objective", ""))).split())[:self.width() - 30]
                changes = row.get("changes") if isinstance(row.get("changes"), list) else []
                proposed = f" · {len(changes)} change{'s' if len(changes) != 1 else ''} proposed" if changes else ""
                if isinstance(row.get("shared"), list) and row["shared"]:
                    proposed += f" · shared {len(row['shared'])} finding{'s' if len(row['shared']) != 1 else ''}"
                mark = (self.paint("failed: " + clean(str(row["error"]))[:80], "red") if row.get("error")
                        else self.paint(f"{row.get('reads', 0)} reads{proposed}", "gray"))
                lines.append(f"     {number}. {role}{topic} · {mark}")
            return [self.fit(line) for line in lines]
        elif name == "delegate_research":
            summary = "Research complete"
        else:
            summary = "Done"
        return [self.fit(lead + summary + self.paint(timing, "gray"))]

    def rejected_lines(self, state):
        fn, result = completed_tool(state)
        error = result.get("error", "") if isinstance(result, dict) else ""
        arguments = {}
        try:
            arguments = json.loads(fn.get("arguments", "{}"))
        except ValueError:
            pass
        title = self.title(fn.get("name", "tool"), arguments if isinstance(arguments, dict) else {})
        return [self.fit(self.paint(self.bullet, "yellow") + " " + title),
                self.fit("  " + self.paint(self.branch, "gray") + "  " + self.paint("Invalid call, asking the model to fix it: ", "yellow")
                         + self.paint(clean(error)[:240], "gray"))]

    # Approval ------------------------------------------------------------------------------------------------

    def approval_card(self, call, always=None):
        """Show a proposal for review. ``always`` names the mode that answer ``a`` switches to, if any helps."""
        name, arguments = call["tool"], call.get("arguments") or {}
        width = self.width() - 2
        top = "╭─ " if self.unicode else "+- "
        side = "│ " if self.unicode else "| "
        bottom = "╰" if self.unicode else "+"
        rule = "─" if self.unicode else "-"
        heading = clean(VERBS.get(name, name))
        if isinstance(arguments.get("path"), str):
            heading += " " + clean(arguments["path"])
        lines = [self.paint(top + heading + " " + rule * max(width - len(heading) - 4, 2), "yellow")]
        def row(text="", *styles):
            text = clean(text).replace("\t", "    ")
            if len(text) > width - 2:
                text = text[:width - 3] + "…"
            lines.append(self.paint(side, "yellow") + self.paint(text, *styles))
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
            for line in ("$ " + command).splitlines():
                for start in range(0, len(line), width - 2):
                    row(line[start:start + width - 2], "bold")
            for item in [*arguments.get("edits", []), *arguments.get("files", [])]:
                row("Candidate change in copy: " + item["path"], "yellow")
        elif name.endswith("__edit"):
            old = str(arguments.get("old_text", "")).splitlines() or [""]
            new = str(arguments.get("new_text", "")).splitlines() or [""]
            for line in old[:20]:
                row("- " + line, "red")
            if len(old) > 20:
                row(f"  … {len(old) - 20} more removed lines", "gray")
            for line in new[:20]:
                row("+ " + line, "green")
            if len(new) > 20:
                row(f"  … {len(new) - 20} more added lines", "gray")
            if arguments.get("replace_all"):
                row("Replaces every match.", "yellow")
        elif name.endswith("__write"):
            text = str(arguments.get("text", "")).splitlines()
            row(("Overwrites the existing file." if arguments.get("overwrite") else "Creates a new file.")
                + f" {len(text)} lines.", "gray")
            for line in text[:15]:
                row("+ " + line, "green")
            if len(text) > 15:
                row(f"  … {len(text) - 15} more lines", "gray")
        elif isinstance(arguments.get("command"), str):
            for index, line in enumerate(arguments["command"].splitlines()[:15]):
                row(("$ " if index == 0 else "  ") + line, "bold")
            where = "your computer, in the shared folder" if name.startswith("repo__") else "the isolated sandbox"
            row(f"Runs on {where}.", "gray")
        elif isinstance(arguments.get("source"), str):
            for line in arguments["source"].splitlines()[:15]:
                row(line)
            row("Runs in the isolated sandbox.", "gray")
        else:
            for line in json.dumps(arguments, ensure_ascii=False, indent=2).splitlines()[:20]:
                row(line)
        lines.append(self.paint(bottom + rule * (width - 1), "yellow"))
        choices = "  " + self.paint("Allow this action?", "bold") + "  " + self.paint("y", "green", "bold") + " yes  "
        if always:
            label = "yes, and accept edits from now on" if always == "accept-edits" else "yes, and switch to auto mode"
            choices += self.paint("a", "cyan", "bold") + f" {label}  "
        choices += self.paint("s", "yellow", "bold") + " skip this one  "
        lines.append(choices + self.paint("n", "red", "bold") + " no")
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
        out, fenced = [], False
        bar = "│" if self.unicode else "|"
        for line in clean(text).splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                fenced = not fenced
                label = stripped[3:].strip()
                if fenced:
                    tab = ("╭─ " if self.unicode else "+- ") + (label or "code") + " "
                    out.append(self.paint("  " + tab, "gray") if not label else
                               self.paint("  " + tab[:3], "gray") + self.paint(label, "orange", "bold"))
                else:
                    out.append(self.paint("  ╰─" if self.unicode else "  +-", "gray"))
                continue
            if fenced:
                out.append(self.paint("  " + bar + " ", "gray") + self.paint(line, "cyan"))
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
