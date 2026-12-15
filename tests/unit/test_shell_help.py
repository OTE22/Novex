"""`novex --help` and `novex help COMMAND` explain every command without the source code."""
import argparse
import subprocess
import sys

from voice_agent.presentation.cli.cli_guide import GROUPS, GUIDE
from voice_agent.presentation.cli.commands import main, parser


def subcommands():
    return parser()._subparsers._group_actions[0].choices


def test_every_command_is_grouped_once_and_explains_every_argument_with_examples():
    commands = subcommands()
    grouped = [name for _, names in GROUPS for name in names]
    assert sorted(grouped) == sorted(commands) == sorted(GUIDE), "overview groups and guide must cover every command"
    for name, command in commands.items():
        assert command.description and len(command.description) > 40, name
        assert command.epilog.startswith("Examples:"), name
        examples = [line.split() for line in command.epilog.splitlines()[1:]]
        assert all(words[0] == "novex" for words in examples), (name, examples)
        assert any(words[1:2] == [name] for words in examples), (name, examples)
        for action in command._actions:
            if not isinstance(action, argparse._HelpAction):
                assert action.help, f"novex {name} {action.dest} has no help"


def test_overview_lists_commands_by_task_and_help_topic_prints_the_full_page(capsys):
    text = parser().format_help()
    for title, names in GROUPS:
        assert title + ":" in text
        for name in names:
            assert f"  {name} " in text
    assert "{serve," not in text, "the raw choice list should not hide the overview"
    main(["help", "mcp"])
    page = capsys.readouterr().out
    assert "add NAME URL" in page and "Examples:" in page and "novex mcp add github" in page
    main(["help", "e"])
    assert "Run one prompt" in capsys.readouterr().out, "former names lead to the current page"
    result = subprocess.run([sys.executable, "-m", "voice_agent.cli", "help", "nope"], capture_output=True,
                            text=True, timeout=60)
    assert result.returncode and "Unknown command nope" in result.stderr
