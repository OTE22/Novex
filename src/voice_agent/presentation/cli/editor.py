"""Interactive line editor with slash-command discovery and operator-defined shortcuts."""
import re

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.layout.processors import Processor, Transformation
from .command_help import entries
from .preferences import settings


DISPLAY_WIDTH = 28


def required(arguments):
    """Whether a command's argument form starts with a required argument, such as ID or FILE."""
    return bool(arguments) and not arguments.startswith("[")


class SlashCompleter(Completer):
    """Show matching commands with their argument form, what they do and an example while typing a slash command.

    A command that needs an argument completes with a trailing space, so its placeholder shows next."""

    def __init__(self, commands):
        self.rows = sorted(entries(commands))

    def get_completions(self, document, complete_event):
        prefix = document.text_before_cursor
        if not prefix.startswith("/") or document.text_after_cursor or any(c.isspace() for c in prefix):
            return
        for name, arguments, description, example in self.rows:
            if name.startswith(prefix):
                meta = description + (f"  e.g. {example}" if example and example != name else "")
                # A short name column leaves room for the explanation; long argument lists are shortened here
                # and shown in full in the placeholder and /help.
                form = (name + " " + arguments).strip()
                form = form if len(form) <= DISPLAY_WIDTH else form[:DISPLAY_WIDTH - 1] + "…"
                yield Completion(name + (" " if required(arguments) else ""), start_position=-len(prefix),
                                 display=form, display_meta=meta)


class ArgumentHint(Processor):
    """After "/command ", show the expected arguments and an example in grey. The hint is never part of the text."""

    def __init__(self, commands):
        self.forms = {name: (arguments, example) for name, arguments, _, example in entries(commands)}

    def apply_transformation(self, transformation_input):
        document = transformation_input.document
        fragments = transformation_input.fragments
        match = re.fullmatch(r"(/[a-z-]+) ", document.text)
        if (not match or match.group(1) not in self.forms or not document.is_cursor_at_the_end
                or transformation_input.lineno != document.line_count - 1):
            return Transformation(fragments)
        arguments, example = self.forms[match.group(1)]
        hint = " ".join(part for part in (arguments, f"  e.g. {example}" if example != match.group(1) else "") if part)
        return Transformation(fragments + [("class:argument-hint", hint)] if hint else fragments)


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
    if len(parts) == 3 and parts[0] == "bind" and parts[2] in {"/help", "/sessions", "/status", "/cost", "/history"}:
        bindings_for({parts[1]: parts[2]})
        return settings("keys", parts[1], parts[2])
    if len(parts) == 2 and parts[0] == "unbind":
        return settings("keys", parts[1], remove=True)
    raise ValueError("Use /keymap bind KEY /help|/sessions|/status|/cost|/history or /keymap unbind KEY.")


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


def completion_bindings():
    """Enter on a highlighted command that needs an argument inserts it, so the argument can be typed next."""
    from prompt_toolkit.application import get_app
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    bindings = KeyBindings()

    def needs_argument():
        state = get_app().current_buffer.complete_state
        current = state.current_completion if state else None
        return bool(current and current.text.endswith(" "))

    @bindings.add("enter", filter=Condition(needs_argument), eager=True)
    def insert(event):
        buffer = event.current_buffer
        buffer.apply_completion(buffer.complete_state.current_completion)
    return bindings


def make_editor(prefs, commands, toolbar=None):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.key_binding import merge_key_bindings
    from prompt_toolkit.styles import Style
    keys = merge_key_bindings([mode_bindings(), completion_bindings(), bindings_for(settings("keys"))])
    return PromptSession(vi_mode=prefs.get("vim") == "on", key_bindings=keys, input_processors=[ArgumentHint(commands)],
                         completer=SlashCompleter(commands), complete_while_typing=True, reserve_space_for_menu=6,
                         bottom_toolbar=toolbar, refresh_interval=0.15 if toolbar else None,
                         style=Style.from_dict({"bottom-toolbar": "noreverse bg:default", "bottom-toolbar.text": "",
                                                **menu_style(prefs.get("theme"))}))


def menu_style(theme):
    """Slash-command menu colours from the terminal theme; plain keeps prompt_toolkit's defaults."""
    if theme == "plain":
        return {"argument-hint": "italic"}
    from .theme import DARK, LIGHT
    colors = LIGHT if theme == "light" else DARK
    panel = "#E2E8F0" if theme == "light" else "#1E293B"
    return {"argument-hint": f"{colors['muted']} italic",
            "completion-menu.completion": f"bg:{panel} {colors['text']}",
            "completion-menu.completion.current": f"bg:{colors['accent']} #0F172A bold",
            "completion-menu.meta.completion": f"bg:{panel} {colors['muted']}",
            "completion-menu.meta.completion.current": f"bg:{colors['accent']} #0F172A",
            "scrollbar.background": f"bg:{panel}", "scrollbar.button": f"bg:{colors['chrome']}"}
