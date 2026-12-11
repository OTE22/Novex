"""Keyboard-driven provider, credential and model dialogs for interactive terminals."""
from prompt_toolkit import Application
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.containers import HSplit
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.data_structures import Point
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Dialog, Label, TextArea

from .inspection import model_catalog_path


STYLE = Style.from_dict({"dialog": "bg:#1c2430", "dialog.body": "bg:#1c2430 #ffffff",
                         "dialog frame.label": "bold #87cefa", "selected": "reverse bold",
                         "hint": "#aab8c8", "error": "#ffb5a7"})


def inline(value):
    return "".join(c for c in str(value) if c.isprintable())


def run_dialog(title, field, items, keys):
    @keys.add("escape", eager=True)
    @keys.add("c-c", eager=True)
    def cancel(event):
        event.app.exit(result=None)

    dialog = Dialog(title=title, body=HSplit(items, padding=1), with_background=True)
    return Application(layout=Layout(dialog, focused_element=field), key_bindings=keys,
                       style=STYLE, full_screen=True).run()


def choose(title, rows, notice=""):
    """Filter (ID, label) rows, scroll with arrows and accept the highlighted ID with Enter."""
    search = TextArea(multiline=False, prompt="Filter: ")
    keys = KeyBindings()
    selected = 0
    matches = rows

    def filter_rows(_):
        nonlocal matches, selected
        query = search.text.casefold()
        matches = [row for row in rows if query in row[1].casefold()]
        selected = 0

    search.buffer.on_text_changed += filter_rows

    def render():
        if not matches:
            return [("class:hint", "No matches")]
        lines = []
        for i, (_, label) in enumerate(matches):
            if i:
                lines.append(("", "\n"))
            lines.append(("class:selected", "› " + label) if i == selected else ("", "  " + label))
        return lines

    @keys.add("up", eager=True)
    @keys.add("down", eager=True)
    def move(event):
        nonlocal selected
        step = -1 if event.key_sequence[-1].key == "up" else 1
        selected = max(0, min(len(matches) - 1, selected + step))

    @keys.add("enter", eager=True)
    def accept(event):
        if matches:
            event.app.exit(result=matches[selected][0])

    listing = Window(FormattedTextControl(render, get_cursor_position=lambda: Point(0, selected)),
                     height=min(max(len(rows), 1), 12), always_hide_cursor=True)
    items = [search, listing, Label("↑/↓ move   Enter select   Esc back", style="class:hint")]
    if notice:
        items.insert(0, Label(inline(notice), style="class:error"))
    return run_dialog(title, search, items, keys)


def ask_key(provider):
    field = TextArea(multiline=False, password=True, prompt="API key: ", wrap_lines=False)
    keys = KeyBindings()
    hint = "Paste a key and press Enter."
    if provider["ready"]:
        hint = "Enter uses the configured key. Paste a new key to replace it."
    notice = Label(hint)

    @keys.add("enter", eager=True)
    def accept(event):
        value = field.text.strip()
        if value or provider["ready"]:
            event.app.exit(result=value)
        else:
            notice.text = "Enter an API key, or press Esc to go back."

    items = [notice, field, Label("Esc back", style="class:hint")]
    if provider.get("base_url"):
        items.insert(0, Label(inline(provider["base_url"])))
    return run_dialog(inline(provider["id"]) + " · API key", field, items, keys)


def select_model(request, output):
    notice = ""
    while True:
        providers = request("/models")
        if not providers:
            output("No model providers are configured.")
            return
        by_name = {p["id"]: p for p in providers}
        rows = []
        for p in providers:
            status = "keyless" if not p["token_env"] else ("key configured" if p["ready"] else "API key needed")
            rows.append((p["id"], f"{inline(p['id'])}   {status}"))
        name = choose("Model providers", rows, notice)
        if name is None:
            return
        notice = ""
        provider = by_name[name]
        path = model_catalog_path(name)
        try:
            if provider["token_env"]:
                key = ask_key(provider)
                if key is None:
                    continue
                if key:
                    request(f"/configuration/providers/{name}/key", {"key": key}, method="PUT")
                del key
            models = request(path)
            if not models:
                notice = f"{name} returned no models. Check which models the provider is serving."
                continue
            rows = []
            for model in models:
                label = inline(model["id"])
                if model.get("name") and model["name"] != model["id"].split("/", 1)[-1]:
                    label += "   " + inline(model["name"])
                if model.get("tools"):
                    label += "   tools"
                if model.get("free"):
                    label += "   free"
                rows.append((model["id"], label))
            choice = choose(inline(name) + " · models", rows)
            if choice is not None:
                profile = request("/configuration/model", {"model": choice})
                output("Active model: " + profile["model"])
                return
        except (RuntimeError, ValueError, OSError) as exc:
            notice = str(exc)
