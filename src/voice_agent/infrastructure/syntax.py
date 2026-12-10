"""Static syntax diagnostics shared by the workspace tools and the Novex language server."""
import importlib
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import tomllib


EXTENSIONS = {
    ".py": "python", ".pyi": "python", ".json": "json", ".toml": "toml",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".sh": "bash", ".bash": "bash", ".css": "css", ".html": "html", ".htm": "html",
    ".yaml": "yaml", ".yml": "yaml",
}
GRAMMARS = {
    "javascript": ("javascript", "language"), "typescript": ("typescript", "language_typescript"),
    "tsx": ("typescript", "language_tsx"), "bash": ("bash", "language"), "css": ("css", "language"),
    "html": ("html", "language"), "yaml": ("yaml", "language"),
}
EDITOR_ALIASES = {"javascriptreact": "javascript", "typescriptreact": "tsx", "shellscript": "bash"}
MAX_BYTES = 65536
MAX_DIAGNOSTICS = 12
_slots = threading.BoundedSemaphore(4)


def diagnostic(message, line=1, column=1, end_line=None, end_column=None):
    """Return one-based Unicode character coordinates for workspace tool clients."""
    return {"message": message[:300], "line": line, "column": column,
            "end_line": end_line or line, "end_column": end_column or column}


def grammar_errors(language, source):
    from tree_sitter import Language, Parser

    module, function = GRAMMARS[language]
    capsule = getattr(importlib.import_module("tree_sitter_" + module), function)()
    data = source.encode("utf-8")
    lines = data.split(b"\n")
    pending = [Parser(Language(capsule)).parse(data).root_node]
    errors = []
    while pending and len(errors) <= MAX_DIAGNOSTICS:
        node = pending.pop()
        if node.is_error or node.is_missing:
            start, end = node.start_point, node.end_point
            column = len(lines[start.row][:start.column].decode("utf-8")) + 1
            end_column = len(lines[end.row][:end.column].decode("utf-8")) + 1
            message = f"Expected {node.type}." if node.is_missing else "Unexpected syntax."
            errors.append(diagnostic(message, start.row + 1, column, end.row + 1, end_column))
        elif node.has_error:
            pending.extend(child for child in reversed(node.children) if child.has_error or child.is_missing)
    return errors


def parse(language, source):
    if language in GRAMMARS:
        return grammar_errors(language, source)
    try:
        if language == "python":
            compile(source, "<document>", "exec", dont_inherit=True)
        elif language == "json":
            def reject_constant(value):
                raise ValueError(f"{value} is not a JSON value.")
            json.loads(source, parse_constant=reject_constant, parse_int=str)
        elif language == "toml":
            tomllib.loads(source)
    except SyntaxError as exc:
        line, column = max(1, exc.lineno or 1), max(1, exc.offset or 1)
        return [diagnostic(exc.msg, line, column, max(line, exc.end_lineno or line),
                           exc.end_offset if exc.end_offset and exc.end_offset > 0 else column)]
    except json.JSONDecodeError as exc:
        return [diagnostic(exc.msg, exc.lineno, exc.colno)]
    except tomllib.TOMLDecodeError as exc:
        match = re.search(r"\(at line (\d+), column (\d+)\)$", str(exc))
        lines = source.split("\n")
        line, column = map(int, match.groups()) if match else (len(lines), len(lines[-1]) + 1)
        return [diagnostic(str(exc), line, column)]
    except ValueError as exc:
        return [diagnostic(str(exc))]
    return []


def check_syntax(path, source, language_id=None):
    """Inspect a buffer with a bounded parser process. Never import or execute the document."""
    language = EXTENSIONS.get(Path(path).suffix.lower()) or EDITOR_ALIASES.get(language_id, language_id)
    if language not in EXTENSIONS.values():
        return {"status": "unsupported", "language": None}
    if len(source) > MAX_BYTES or len(source.encode("utf-8")) > MAX_BYTES:
        return {"status": "unavailable", "language": language, "reason": "The syntax check limit is 64 KiB."}
    try:
        with _slots:
            child = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve()), language],
                input=source.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=5, check=True,
            )
        errors = json.loads(child.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "unavailable", "language": language, "reason": "The parser did not finish."}
    return {"status": "errors" if errors else "clean", "language": language,
            "diagnostics": errors[:MAX_DIAGNOSTICS], "truncated": len(errors) > MAX_DIAGNOSTICS}


if __name__ == "__main__":
    print(json.dumps(parse(sys.argv[1], sys.stdin.buffer.read(MAX_BYTES + 1).decode("utf-8"))))
