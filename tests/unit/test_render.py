"""The interactive renderer shows reviewable diffs and stays plain where color or symbols are unavailable."""
import io
import json

from voice_agent.presentation.cli.render import Renderer, wiki_display


def test_wiki_read_shows_sources_and_follow_up_without_changing_history():
    fn = {"name": "wiki__read", "arguments": '{"page":"trace.md"}'}
    raw = json.dumps({"page": "trace.md", "text": '<!-- novex-evidence {"sources":{"app.py":"123"}} -->\n# Trace',
                      "version": "a" * 64, "stale": True, "next_offset": 200})
    state = {"direct": True, "status": "done", "message": raw,
             "history": [{"tool_calls": [{"function": fn}]}, {"role": "tool", "content": raw}]}
    text = wiki_display(state)
    assert "app.py" in text and "Warning" in text and "# Trace" in text and "novex-evidence" not in text
    assert '/tool wiki__read {"page": "trace.md", "offset": 200}' in text and state["message"] == raw
    assert wiki_display({**state, "direct": False}) == raw


class Stream(io.StringIO):
    def __init__(self, encoding, tty):
        super().__init__()
        self._encoding, self._tty = encoding, tty

    @property
    def encoding(self):
        return self._encoding

    def isatty(self):
        return self._tty


def test_edit_card_shows_removed_and_added_lines_without_color_off_a_terminal():
    renderer = Renderer(Stream("utf-8", tty=False))
    card = renderer.approval_card({"tool": "repo__edit", "arguments": {
        "path": "README.md", "old_text": "# Novex", "new_text": "# Novex\nCreated by OTE22"}})
    assert "Edit README.md" in card and "   1    1   # Novex" in card and "        2 + Created by OTE22" in card
    assert "- # Novex" not in card and "relative to this change" in card
    assert "\033[" not in card and "[y] yes" in card and "[n] no" in card


def test_shell_card_names_where_the_command_runs():
    renderer = Renderer(Stream("utf-8", tty=False))
    local = renderer.approval_card({"tool": "repo__shell", "arguments": {"command": "git status"}})
    sandbox = renderer.approval_card({"tool": "worker__bash", "arguments": {"command": "ls"}})
    assert "$ git status" in local and "your computer" in local and "isolated sandbox" in sandbox


def test_ascii_terminals_get_ascii_symbols():
    renderer = Renderer(Stream("ascii", tty=False))
    text = renderer.tool_line("repo__read", {"path": "a.py"}) + renderer.approval_card(
        {"tool": "repo__write", "arguments": {"path": "a.py", "text": "x"}})
    text.encode("ascii")
    assert renderer.prompt == "> "


def test_hostile_text_cannot_emit_terminal_controls():
    renderer = Renderer(Stream("utf-8", tty=False))
    output = renderer.answer("# Title\n- item\n```py\nprint(1)\n```\nbad \x1b[2J end")
    assert "\x1b" not in output and "Title" in output and "print(1)" in output and "• item" in output


def test_cards_offer_a_mode_switch_only_when_one_applies_and_badges_name_the_mode():
    renderer = Renderer(io.StringIO(), "plain")
    edit = {"tool": "repo__edit", "arguments": {"path": "a.py", "old_text": "a", "new_text": "b"}}
    assert "[a] yes, and accept edits from now on" in renderer.approval_card(edit, "accept-edits")
    assert "[a] yes, and switch to auto mode" in renderer.approval_card(edit, "auto")
    plain = renderer.approval_card(edit)
    assert "[a]" not in plain.splitlines()[-1] and "/approve" not in plain
    assert renderer.mode_badge("manual") == ""
    assert "auto mode on" in renderer.mode_badge("auto") and "plan mode on" in renderer.mode_badge("plan")
    assert "accept edits on" in renderer.mode_badge("accept-edits")


def test_context_bar_colors_follow_the_compaction_threshold_and_fall_back_to_ascii():
    from voice_agent.presentation.cli.render import money, tokens
    colored = Renderer(Stream("utf-8", True), "dark")
    colored.color = True
    code = lambda token: "\033[" + colored.palette.foreground(colored.palette.rgb(token), colored.depth) + "m"
    assert code("success") in colored.context_bar(0.3) and code("tool") in colored.context_bar(0.7)
    assert code("error") in colored.context_bar(0.9) and colored.context_bar(1.4).count("█") == 10
    plain = Renderer(Stream("ascii", False), "plain")
    assert plain.context_bar(0.5) == "#####....."
    state = {"usage": {"total_tokens": 51300, "cost": 0.0123}, "context": {"used": 0.72},
             "last_call": {"model": "openrouter/x:free", "free": True}}
    footer = plain.footer(state, {})
    assert "x:free (free)" in footer and "72% context" in footer and "51.3k tokens" in footer and "$0.0123" in footer
    footer.encode("ascii")
    assert (tokens(950), tokens(12400), tokens(1_200_000), money(None), money(0), money(2.5)) == (
        "950", "12.4k", "1.2M", "?", "$0", "$2.50")


def test_working_line_thought_summary_and_turn_summary():
    renderer = Renderer(Stream("utf-8", False), "plain")
    line = renderer.working("Thinking", 12.3, {"estimated_output_tokens": 1400, "attempt": 1, "model": "nvidia/glm"})
    assert "Thinking…" in line and "↓ 1.4k tokens" in line and "fallback glm" in line and "esc to interrupt" in line
    assert "Thought for 8.2s" in renderer.thought({"thinking_ms": 8200, "thinking_chars": 4800})
    assert renderer.turn_summary({"turn_usage": {}}) == ""
    summary = renderer.turn_summary({"turn_usage": {"calls": 1, "input": 10, "output": 2, "ms": 500}})
    assert "1 model call ·" in summary and "$" not in summary
    banner = renderer.banner("Novex", {"id": "abc"}, {"model": "p/m", "model_info": {"context": 8192}}, "auto")
    assert "Welcome to Novex" in banner and "8.2k tokens" in banner and "auto" in banner
    assert "\x1b" not in "".join(renderer.thinking_lines("evil \x1b[2J text"))


def test_a_finished_delegation_lists_each_helper_and_subagents_shows_their_rows():
    import json
    from voice_agent.presentation.cli.inspection import helper_line
    renderer = Renderer(Stream("utf-8", tty=False))
    results = [{"objective": "audit login", "role": "security", "answer": "ok", "reads": 3},
               {"objective": "check prices", "error": "The skill 'x' is not installed.", "reads": 0}]
    state = {"history": [
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "delegate_research", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps(results)}], "last_step_ms": 4200}
    text = "\n".join(renderer.result_lines(state))
    assert "1 of 2 helpers answered" in text and "1. security · audit login · 3 reads" in text
    assert "2. check prices · failed: The skill 'x' is not installed." in text
    line = helper_line({"index": 1, "status": "done", "role": "security", "objective": "audit login", "reads": 3,
                        "tokens": 1200, "seconds": 12.34, "stopped": "time"})
    assert line == "1. done · security · audit login · 3 reads · 1,200 tokens · 12.3s · stopped at its time limit"


def test_the_status_bar_counts_working_helpers_and_subagents_sums_them_up():
    from voice_agent.presentation.cli.inspection import helper_summary
    plain = Renderer(Stream("utf-8", tty=False))
    helpers = {"old/1": {"call": "old", "index": 1, "status": "done"},
               "c2/1": {"call": "c2", "index": 1, "status": "working"},
               "c2/2": {"call": "c2", "index": 2, "status": "done"},
               "c2/3": {"call": "c2", "index": 3, "status": "working"}}
    state = {"context": {"used": 0.1}, "usage": {}, "helpers": helpers}
    # Only the latest delegation counts: two of its three helpers are still working.
    assert "2/3 helpers working" in plain.footer(state, {"model": "m"})
    finished = {key: {**row, "status": "done"} for key, row in helpers.items()}
    assert "helper" not in plain.footer({**state, "helpers": finished}, {"model": "m"})
    assert "helper" not in plain.footer({"context": {}, "usage": {}}, {"model": "m"})
    rows = [*helpers.values(), {"call": "c2", "index": 4, "status": "failed"}]
    assert helper_summary(rows) == "5 helpers in this session: 2 working, 2 done, 1 failed"
    from voice_agent.presentation.cli.inspection import helper_line
    line = helper_line({"index": 2, "status": "working", "objective": "survey", "reads": 1, "limit": 4,
                        "doing": {"tool": "repo__read", "target": "docs/learning.md"}})
    assert line == "2. working · survey · 1/4 reads · now: repo__read docs/learning.md"


def test_a_helper_proposal_card_names_its_helper_and_offers_skip():
    renderer = Renderer(Stream("utf-8", tty=False))
    card = renderer.approval_card({"tool": "repo__edit", "proposed_by": "helper 2 (frontend)", "arguments": {
        "path": "web/app.js", "old_text": "'Old'", "new_text": "'New'"}})
    assert "Proposed by helper 2 (frontend)" in card and "[s] skip this one" in card and "[n] no" in card


def test_docker_card_explains_network_and_resolved_command():
    renderer = Renderer(Stream("utf-8", tty=False))
    card = renderer.approval_card({"tool": "repo__verify", "arguments": {"check": "test"},
        "verification": {"command": "pytest -q", "network": True, "image": "python:3.12-slim", "setup": True}})
    assert "Docker copy" in card and "network on" in card and "pytest -q" in card
    assert "setup may run" in card and "Runs on your computer" not in card


def test_banner_footer_and_answer_show_routing_and_stay_plain_without_color():
    plain = Renderer(Stream("utf-8", tty=False))
    state = {"id": "abcdef123456789", "routing": "local", "context": {"used": 0.2}, "usage": {}}
    banner = plain.banner("Novex", state, {"model": "ollama/qwen"}, "manual")
    assert "local only" in banner and "Welcome to Novex" in banner and "\033[" not in banner
    assert "█" not in banner  # the gradient wordmark needs colour
    assert "local only" in plain.footer(state, {"model": "ollama/qwen"})
    text = plain.answer("## Steps\n1. Run it\n> careful\n---\n```sh\nls\n```")
    assert "▍ Steps" in text and "1. Run it" in text and "│ careful" in text and "╭─ sh" in text and "\033[" not in text
    ascii_only = Renderer(Stream("ascii", tty=False)).banner("Novex", state, {"model": "m"})
    ascii_only.encode("ascii")

    colour = Renderer(Stream("utf-8", tty=True))
    colour.color = True
    wordmark = colour.banner("Novex", state, {"model": "m"})
    assert "█" in wordmark and "\033[" in wordmark
