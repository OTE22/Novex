"""Optional interactive line editor with Vim mode and operator-defined command shortcuts."""
from .preferences import settings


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
    try:
        import prompt_toolkit
    except ImportError as exc:
        raise ValueError("Install the optional editor with uv sync --extra terminal.") from exc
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


def make_editor(prefs):
    from prompt_toolkit import PromptSession
    return PromptSession(vi_mode=prefs.get("vim") == "on", key_bindings=bindings_for(settings("keys")))
