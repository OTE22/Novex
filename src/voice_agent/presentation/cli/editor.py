"""Interactive line editor with slash-command discovery and operator-defined shortcuts."""
import re

from prompt_toolkit.completion import Completer, Completion
from .preferences import settings


class SlashCompleter(Completer):
    """Show matching commands and aliases with their help text while editing a slash command."""

    def __init__(self, commands):
        self.rows = sorted((name, description) for usage, description in commands.items()
                           for name in re.findall(r"(?:^|,\s*)(/[a-z-]+)", usage))

    def get_completions(self, document, complete_event):
        prefix = document.text_before_cursor
        if not prefix.startswith("/") or document.text_after_cursor or any(c.isspace() for c in prefix):
            return
        for name, description in self.rows:
            if name.startswith(prefix):
                yield Completion(name, start_position=-len(prefix), display_meta=description)


def bindings_for(mapping):
    from prompt_toolkit.document import Document
    from prompt_toolkit.key_binding import KeyBindings
    bindings = KeyBindings()
    for key, command in mapping.items():
        def insert(event, text=command):
            event.current_buffer.document = Document(text, cursor_position=len(text))
            event.current_buffer.validate_and_handle()
        bindings.add(key)(insert)
    return bindings


def editor_command(command, arg):
    if command == "/vim":
        current = settings("display").get("vim", "off")
        mode = arg or ("off" if current == "on" else "on")
        if mode not in {"on", "off"}:
            raise ValueError("Use /vim on or /vim off.")
        settings("display", "vim", mode)
        return "Vim mode " + mode
    if not arg:
        return settings("keys")
    parts = arg.split()
    if len(parts) == 3 and parts[0] == "bind" and parts[2] in {"/help", "/sessions", "/status", "/usage", "/history"}:
        bindings_for({parts[1]: parts[2]})
        return settings("keys", parts[1], parts[2])
    if len(parts) == 2 and parts[0] == "unbind":
        return settings("keys", parts[1], remove=True)
    raise ValueError("Use /keymap bind KEY /help|/sessions|/status|/usage|/history or /keymap unbind KEY.")


def mode_bindings():
    """Shift+Tab cycles permission modes, Ctrl+O shows the last thought, and Esc on an empty prompt interrupts."""
    from prompt_toolkit.application import get_app
    from prompt_toolkit.document import Document
    from prompt_toolkit.filters import Condition, vi_mode
    from prompt_toolkit.key_binding import KeyBindings
    bindings = KeyBindings()

    def submit(event, text):
        event.current_buffer.document = Document(text, cursor_position=len(text))
        event.current_buffer.validate_and_handle()

    @bindings.add("s-tab")
    def cycle(event):
        submit(event, "/mode next")

    @bindings.add("c-o")
    def last_thought(event):
        submit(event, "/thinking last")

    # Esc on an empty prompt interrupts the running task; with text it keeps its usual editing meaning.
    # Vim mode keeps Esc for leaving insert mode.
    @bindings.add("escape", filter=Condition(lambda: not get_app().current_buffer.text) & ~vi_mode, eager=True)
    def interrupt(event):
        submit(event, "/interrupt")
    return bindings


def make_editor(prefs, commands, toolbar=None):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.key_binding import merge_key_bindings
    from prompt_toolkit.styles import Style
    keys = merge_key_bindings([mode_bindings(), bindings_for(settings("keys"))])
    return PromptSession(vi_mode=prefs.get("vim") == "on", key_bindings=keys,
                         completer=SlashCompleter(commands), complete_while_typing=True, reserve_space_for_menu=6,
                         bottom_toolbar=toolbar, refresh_interval=0.15 if toolbar else None,
                         style=Style.from_dict({"bottom-toolbar": "noreverse bg:default", "bottom-toolbar.text": ""}))
