"""Every Novex command has exactly one name, in the terminal and in the shell."""
import re
import subprocess
import sys

from voice_agent.presentation.cli.commands import RENAMED as SHELL_RENAMED, parser
from voice_agent.presentation.cli.terminal import COMMANDS, DEFERRED, RENAMED


def test_each_terminal_command_has_one_name_and_former_names_only_point_to_it():
    names = []
    for usage in COMMANDS:
        found = re.findall(r"(?:^|,\s*)(/[a-z-]+)", usage)
        assert len(found) <= 1, f"{usage} lists more than one name"
        names += found
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)
    assert not set(RENAMED) & set(names) and not set(DEFERRED) & set(names)
    for target in RENAMED.values():
        assert target.split()[0] in names, target


def test_each_shell_command_has_one_name():
    choices = parser()._subparsers._group_actions[0].choices
    assert len(choices) == len(set(id(p) for p in choices.values())), "a subcommand has an alias"
    assert not set(SHELL_RENAMED) & set(choices) and set(SHELL_RENAMED.values()) <= set(choices)
    result = subprocess.run([sys.executable, "-m", "voice_agent.cli", "agents"], capture_output=True, text=True,
                            timeout=60)
    assert result.returncode and "novex agents is now novex list" in result.stderr


def test_every_command_shows_how_to_use_it_with_an_example():
    from prompt_toolkit.document import Document
    from prompt_toolkit.layout.processors import TransformationInput
    from voice_agent.presentation.cli.command_help import EXAMPLES, entries, usage_lines
    from voice_agent.presentation.cli.editor import ArgumentHint, SlashCompleter
    rows = entries(COMMANDS)
    assert {name for name, *_ in rows} == set(EXAMPLES)
    for name, _, _, example in rows:
        assert example.split()[0] == name, example
    completions = {c.text: c for c in SlashCompleter(COMMANDS).get_completions(Document("/res"), None)}
    resume = completions["/resume "]
    assert resume.display_text == "/resume ID" and "e.g. /resume 3e04068b45da" in resume.display_meta_text
    assert "/cost" in {c.text for c in SlashCompleter(COMMANDS).get_completions(Document("/co"), None)}

    def hint(text):
        document = Document(text)
        result = ArgumentHint(COMMANDS).apply_transformation(TransformationInput(
            buffer_control=None, document=document, lineno=0, source_to_display=lambda i: i,
            fragments=[("", text)], width=80, height=1))
        return "".join(fragment[1] for fragment in result.fragments[1:])
    assert hint("/resume ") == "ID   e.g. /resume 3e04068b45da"
    assert hint("/cd ") == "DIR   e.g. /cd src" and hint("/resume 3e0") == "" and hint("/unknown ") == ""
    lines = usage_lines(COMMANDS)
    assert "/export FILE" in lines[[i for i, l in enumerate(lines) if l.startswith("/export")][0]]
    assert any(line.strip() == "e.g. /export notes.md" for line in lines)
