"""Theme depth detection, tool cards, numbered diffs, highlighted fences, approval choices and the scripted demo."""
import io

from voice_agent.presentation.cli.demo import DemoScenario
from voice_agent.presentation.cli.render import ANSI, Renderer, badge_for, git_place, visible
from voice_agent.presentation.cli.syntax import fence_label
from voice_agent.presentation.cli.theme import Palette, detect_depth
from voice_agent.presentation.cli.view import TerminalView, session_edits


class Stream(io.StringIO):
    def __init__(self, tty=True, encoding="utf-8"):
        super().__init__()
        self._tty, self._encoding = tty, encoding

    @property
    def encoding(self):
        return self._encoding

    def isatty(self):
        return self._tty


def test_colour_depth_follows_the_terminal_and_turns_off_for_no_color_pipes_and_plain():
    tty = Stream()
    assert detect_depth(tty, "dark", {"COLORTERM": "truecolor"}) == "truecolor"
    assert detect_depth(tty, "dark", {"WT_SESSION": "1"}) == "truecolor"
    assert detect_depth(tty, "dark", {"NO_COLOR": "1", "COLORTERM": "truecolor"}) == "none"
    assert detect_depth(Stream(tty=False), "dark", {"COLORTERM": "truecolor"}) == "none"
    assert detect_depth(tty, "plain", {"COLORTERM": "truecolor"}) == "none"
    dark, light = Palette("dark", "truecolor"), Palette("light", "truecolor")
    assert dark.paint("x", ("accent",)) == "\033[38;2;56;189;248mx\033[0m"
    assert dark.paint("x", ("accent",)) != light.paint("x", ("accent",))
    assert Palette("dark", "256").paint("x", ("accent",)).startswith("\033[38;5;")
    assert Palette("dark", "16").paint("x", ("error",)) in {"\033[31mx\033[0m", "\033[91mx\033[0m"}
    assert Palette("dark", "none").paint("x", ("accent", "bold")) == "x"
    # Older style names follow the theme.
    assert dark.codes(["cyan"]) == dark.codes(["accent"]) and dark.codes(["red", "bold"])[-1] == "1"


def test_badges_name_each_tool_family():
    assert [badge_for(n) for n in ("repo__read", "worker__ls", "repo__search", "repo__shell", "worker__bash",
                                   "worker__run_python", "repo__verify", "repo__edit", "worker__write",
                                   "browser__browser_navigate", "delegate_research", "utility__calculate")] == [
        "READ", "READ", "SEARCH", "EXEC", "EXEC", "EXEC", "EXEC", "EDIT", "EDIT", "MCP", "AGENT", "TOOL"]


def test_cards_show_status_right_aligned_duration_and_clip_long_output():
    renderer = Renderer(Stream(tty=False))
    output = "\n".join(f"line {n}" for n in range(1, 41))
    card = renderer.tool_card("repo__shell", {"command": "uv run pytest -q"}, {"exit_code": 1, "output": output}, 2412)
    assert card[0].startswith("╭─ ✗ [EXEC] Shell(uv run pytest -q)") and card[0].endswith(" 2.4s ─╮")
    assert len(card[0]) == renderer.width() - 2 and card[-1].endswith("╯")
    assert "│ exit 1" in card and "│ line 15" in card and "│ line 16" not in card
    assert "│ … (+25 lines hidden)" in card
    ok = renderer.tool_card("repo__read", {"path": "a.py"}, {"text": "a\nb"}, 38)
    assert ok[0].startswith("╭─ ✓ [READ] Read(a.py)") and ok[0].endswith(" 38ms ─╮") and "│ 2 lines" in ok
    failed = renderer.tool_card("repo__read", {"path": "a.py"}, {"error": "missing"}, None)
    assert failed[0].startswith("╭─ ✗") and "│ Error: missing" in failed and "\033[" not in "".join(failed)


def test_diffs_number_lines_from_the_local_file_or_label_relative_numbers(tmp_path):
    (tmp_path / "app.py").write_text("import os\n\n\ndef run():\n    return 1\n", encoding="utf-8")
    renderer = Renderer(Stream(tty=False))
    edit = {"path": "app.py", "old_text": "def run():\n    return 1", "new_text": "def run():\n    return 2"}
    relative = [plain for plain, _ in renderer.edit_rows("repo__edit", edit, False)]
    assert relative[0] == "line numbers are relative to this change"
    assert "   1    1   def run():" in relative and "   2      -     return 1" in relative
    renderer.root = tmp_path
    real = [plain for plain, _ in renderer.edit_rows("repo__edit", edit, False)]
    assert real == ["   4    4   def run():", "   5      -     return 1", "        5 +     return 2"]
    # Sandbox tools never read the local folder.
    assert renderer.edit_rows("worker__edit", edit, False)[0][0] == "line numbers are relative to this change"
    rows = renderer.diff_lines("", "\n".join(str(n) for n in range(60)), "a.txt", 1)
    assert len(rows) == 41 and rows[-1][0] == "… (+20 lines hidden)"


def test_highlighted_fences_keep_their_text_and_name_language_and_path():
    assert fence_label("py:src/app.py") == ("py", "src/app.py")
    assert fence_label("python path=src/app.py") == ("python", "src/app.py")
    assert fence_label("src/app.py") == ("", "src/app.py") and fence_label("") == ("", "")
    source = "```python path=a.py\ndef f(x):\n    return 'y'  # done\n```"
    plain = Renderer(Stream(tty=False)).answer(source)
    assert "╭─ python · a.py" in plain and "│ def f(x):" in plain and "│     return 'y'  # done" in plain
    colored = Renderer(Stream(), "dark")
    colored.color, colored.truecolor = True, True
    text = colored.answer(source)
    assert ANSI.sub("", text) == plain and colored.paint("def", "accent") in text


def test_approval_box_offers_always_only_with_an_upgrade_and_shows_key_chips_in_color():
    renderer = Renderer(Stream(tty=False))
    call = {"tool": "repo__shell", "arguments": {"command": "git status"}}
    card = renderer.approval_card(call)
    assert card.startswith("┏━ ⚠ Permission required · [EXEC]") and "$ git status" in card
    assert card.splitlines()[-1] == "  Allow this action?  [y] yes  [s] skip this one  [n] no"
    assert "[a] yes, and switch to auto mode" in renderer.approval_card(call, "auto")
    colored = Renderer(Stream(), "dark")
    colored.color = True
    assert colored.chip("y", "success") in colored.approval_card(call) and "[y]" not in colored.approval_card(call)


def test_view_maps_journal_events_and_lists_session_edits():
    out = []
    view = TerminalView(Renderer(Stream(tty=False)), out.append)
    pending = {"tool": "repo__read", "arguments": {"path": "a.py"}}
    assert view.journal("approved", {"status": "approved", "pending": pending}) == ["● [READ] Read(a.py)"]
    assert view.journal("answered", {"status": "done", "pending": None}) == []
    history = [{"role": "assistant", "tool_calls": [
        {"id": "1", "function": {"name": "repo__edit", "arguments": '{"path":"a.py","old_text":"a","new_text":"b"}'}},
        {"id": "2", "function": {"name": "repo__edit", "arguments": '{"path":"b.py","old_text":"a","new_text":"b"}'}}]},
        {"role": "tool", "tool_call_id": "1", "content": '{"edited": true, "replacements": 1}'},
        {"role": "tool", "tool_call_id": "2", "content": '{"error": "no match"}'}]
    assert session_edits({"history": history}) == [("repo__edit", {"path": "a.py", "old_text": "a", "new_text": "b"})]
    view.diffs({"history": history})
    assert "[EDIT] Edit(a.py)" in out[-1] and "- a" in out[-1] and "+ b" in out[-1]
    view.diffs({"history": []})
    assert "No file edits" in out[-1]


def test_status_bar_shows_folder_and_branch_and_drops_low_priority_pieces_when_narrow(monkeypatch, tmp_path):
    renderer = Renderer(Stream(tty=False))
    renderer.place = {"name": "acme", "branch": "main", "dirty": True}
    state = {"usage": {"total_tokens": 1200, "cost": 0.5}, "context": {"used": 0.4}, "routing": "balanced"}
    wide = renderer.footer(state, {"model": "p/model"})
    assert "acme ⎇ main*" in wide and "1.2k tokens" in wide and "$0.50" in wide
    monkeypatch.setattr(Renderer, "width", staticmethod(lambda: 60))
    narrow = renderer.footer(state, {"model": "p/model"})
    assert "tokens" not in narrow and "$0.50" in narrow and "40% context" in narrow and len(narrow) <= 58
    # A folder outside any repository has no branch, even when the test's temporary folder sits inside one.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert git_place(tmp_path)["name"] == tmp_path.name and "branch" not in git_place(tmp_path)


def test_demo_plays_every_state_plainly_and_in_color_without_a_service():
    plain = Stream(tty=False)
    assert DemoScenario(plain, None, fast=True).run() == 0
    text = plain.getvalue()
    for part in ("Welcome to Novex", "[READ]", "[SEARCH]", "[AGENT]", "Helpers · 2 of 2 working", "#1 tests",
                 "2 of 2 helpers answered", "Permission required",
                 "[EDIT]", "✗ [EXEC]", "lines hidden)", "[DIFF] src/auth/limits.py", "48 passed",
                 "╭─ python · src/auth/limits.py", "acme-api ⎇ feat/login-limit*", "$0.0426"):
        assert part in text, part
    assert "\033[" not in text
    colored = Stream()
    demo = DemoScenario(colored, "light", fast=True)
    demo.renderer.color = True
    assert demo.run() == 0 and "\033[" in colored.getvalue() and "\r\033[2K" not in colored.getvalue()


def test_the_answer_being_written_fills_the_free_rows_and_keeps_open_code_highlighted():
    from voice_agent.application.harness.live_progress import LiveProgress
    live = LiveProgress()
    live.start("o", "s", 1)
    for chunk in ("Here is the fix:\n\n```python path=app.py\n", "def run():\n", "    return 2\n"):
        live.feed("o", "s", {"output": chunk})
    view = live.get("o", "s", include_thinking=False)
    assert view["output"].endswith("    return 2\n") and view["phase"] == "responding"
    renderer = Renderer(Stream(tty=False))
    shown = renderer.preview(view["output"], 10)
    assert "  Here is the fix:" in shown and "    ╭─ python · app.py" in shown and "    │ def run():" in shown
    # Only the newest rows fit; an open code block cut off above is reopened so the rest still reads as code.
    long = "```python\n" + "\n".join(f"x = {n}" for n in range(100))
    tail = renderer.preview(long, 5)
    assert len(tail) == 5 and tail[-1] == "    │ x = 99" and renderer.preview("", 5) == []
    colored = Renderer(Stream(), "dark")
    colored.color = True
    assert visible(colored.cut(colored.paint("y" * 300, "accent"), 50)) == 50


def test_live_progress_keeps_only_a_bounded_answer_tail():
    from voice_agent.application.harness.live_progress import OUTPUT_TAIL, LiveProgress
    live = LiveProgress()
    live.start("o", "s", 1)
    live.feed("o", "s", {"output": "a" * (OUTPUT_TAIL + 500)})
    view = live.get("o", "s")
    assert len(view["output"]) == OUTPUT_TAIL and view["output_chars"] == OUTPUT_TAIL + 500


def test_the_helper_panel_shows_what_each_helper_does_with_its_gauge_and_time():
    from datetime import datetime, timezone
    now = 1_800_000_000.0
    started = datetime.fromtimestamp(now - 18, timezone.utc).isoformat(timespec="seconds")
    path = "src/voice_agent/presentation/api/server.py"
    helpers = {
        "c/1": {"call": "c", "index": 1, "status": "working", "role": "security", "objective": "Audit login",
                "doing": {"tool": "repo__read", "target": path}, "reads": 2, "limit": 4, "tokens": 12400,
                "started_at": started},
        "c/2": {"call": "c", "index": 2, "status": "working", "objective": "Survey docs", "doing": "thinking",
                "reads": 0, "limit": 4, "tokens": 0, "started_at": started},
        "c/3": {"call": "c", "index": 3, "status": "done", "objective": "Find tests", "reads": 4, "limit": 4,
                "tokens": 21000, "seconds": 31.2},
        "c/4": {"call": "c", "index": 4, "status": "failed", "objective": "Prices", "error": "No skill x.",
                "reads": 0, "limit": 4, "seconds": 2.0}}
    plain = Renderer(Stream(tty=False))
    lines = plain.helper_panel({"helpers": helpers}, 0.0, now)
    text = "\n".join(lines)
    assert "Helpers · 2 of 4 working" in lines[0] and len(lines) == 6
    assert "#1 security" in text and "[READ]" in text and "server.py" in text and "▰▰▱▱ 2/4 · 12.4k · 18s" in text
    assert "thinking…" in text and "✓ #3" in text and "done" in text and "✗ #4" in text and "failed: No skill x." in text
    assert len({visible(line) for line in lines}) == 1 and "\033[" not in text
    # A long path keeps its file name when the terminal is narrow.
    narrow = Renderer(Stream(tty=False))
    narrow.width = lambda: 80
    first = narrow.helper_panel({"helpers": helpers}, 0.0, now)[1]
    assert "…" in first and "server.py" in first and "src/voice" not in first
    # Nothing is drawn once every helper of the latest delegation has finished, or without helpers.
    finished = {key: {**row, "status": "done"} for key, row in helpers.items()}
    assert plain.helper_panel({"helpers": finished}, 0.0, now) == [] and plain.helper_panel({}, 0.0, now) == []
    ascii_only = Renderer(Stream(tty=False, encoding="ascii"))
    "\n".join(ascii_only.helper_panel({"helpers": helpers}, 0.0, now)).encode("ascii")
    colour = Renderer(Stream())
    colour.color = True
    assert "\033[" in "".join(colour.helper_panel({"helpers": helpers}, 0.0, now))


def test_a_helper_row_keeps_what_it_is_doing_only_while_it_works():
    from voice_agent.application.helper_tasks import track_helper
    state = {}
    row = track_helper(state, "c/1", "c", 1, "started", {"objective": "x"})
    track_helper(state, "c/1", "c", 1, "working", {"doing": "thinking", "limit": 4, "reads": 0})
    assert row["doing"] == "thinking" and row["limit"] == 4
    track_helper(state, "c/1", "c", 1, "working", {"doing": {"tool": "repo__read", "target": "a\nb.py"}})
    assert row["doing"] == {"tool": "repo__read", "target": "a b.py"}
    track_helper(state, "c/1", "c", 1, "completed", {"reads": 1})
    assert "doing" not in row and row["status"] == "done"
