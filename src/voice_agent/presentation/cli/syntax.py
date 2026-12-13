"""Syntax highlighting for terminal code blocks and diffs, painted with the renderer's semantic theme tokens."""
from pathlib import PurePosixPath
import re

try:
    from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
    from pygments.token import Comment, Keyword, Name, Number, Operator, String, Token
    from pygments.util import ClassNotFound
except ImportError:  # Highlighting is cosmetic; plain code is still shown.
    get_lexer_by_name = None

# Pygments token families, most specific first, mapped to theme styles.
STYLES = () if get_lexer_by_name is None else (
    (Comment, ("muted", "italic")), (Keyword, ("accent",)), (String, ("success",)), (Number, ("tool",)),
    (Name.Function, ("agent",)), (Name.Class, ("agent", "bold")), (Name.Decorator, ("agent",)),
    (Name.Builtin, ("accent",)), (Name.Tag, ("accent",)), (Name.Attribute, ("tool",)),
    (Operator.Word, ("accent",)), (Token.Generic.Inserted, ("success",)), (Token.Generic.Deleted, ("error",)),
)
ALIASES = {"sh": "bash", "shell": "bash", "zsh": "bash", "ps1": "powershell", "pwsh": "powershell", "py": "python",
           "js": "javascript", "ts": "typescript", "yml": "yaml", "md": "markdown", "console": "bash"}


def fence_label(tag):
    """Split a fence tag such as ``python``, ``py:src/app.py`` or ``python path=src/app.py`` into (language, path)."""
    language, path = "", ""
    for word in (tag or "").split():
        key, _, value = word.partition("=")
        if value and key in {"path", "file", "title"}:
            path = value.strip("'\"")
        elif not language and ":" in word and not re.match(r"^[A-Za-z]:[\\/]", word):
            language, _, path = word.partition(":")
        elif not language and ("/" in word or "\\" in word or re.search(r"\.\w{1,6}$", word)):
            path = word
        elif not language:
            language = word
    return language.lower(), path


def lexer_for(language="", path=""):
    """A Pygments lexer for a language name or file name, or None when neither is known."""
    if get_lexer_by_name is None:
        return None
    for attempt in (lambda: get_lexer_by_name(ALIASES.get(language, language)) if language else None,
                    lambda: get_lexer_for_filename(PurePosixPath(path.replace("\\", "/")).name) if path else None):
        try:
            lexer = attempt()
        except ClassNotFound:
            lexer = None
        if lexer is not None:
            lexer.stripnl = lexer.stripall = False
            lexer.ensurenl = False
            return lexer
    return None


def style_of(kind):
    for family, styles in STYLES:
        if kind in family:
            return styles
    return ()


def highlight(renderer, code, language="", path=""):
    """Return one painted line per source line. Text is unchanged, so plain terminals see the code as written."""
    lines = code.split("\n")
    lexer = lexer_for(language, path) if renderer.color else None
    if lexer is None:
        return lines
    out, current = [], ""
    for kind, value in lexer.get_tokens(code):
        parts = value.split("\n")
        for index, part in enumerate(parts):
            if index:
                out.append(current)
                current = ""
            if part:
                current += renderer.paint(part, *style_of(kind)) if style_of(kind) else part
    out.append(current)
    # Lexers may add or drop a trailing empty line; keep the caller's line count.
    out = out[:len(lines)]
    return out + lines[len(out):]
