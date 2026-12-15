"""How to use each terminal command: its argument form and one example, shown in the picker, as a placeholder and in /help."""
import re

# One realistic example per command. Placeholders in capitals are filled with sample values.
EXAMPLES = {
    "/rate": "/rate good fast and correct", "/reflect": "/reflect", "/learn": "/learn missed the failing test",
    "/learning": "/learning", "/improvements": "/improvements", "/regressions": "/regressions",
    "/rollback": "/rollback 7f3a91c2", "/case": '/case save --uses repo__verify --contains "tests pass"', "/help": "/help codex", "/new": "/new", "/sessions": "/sessions archived",
    "/reconcile": "/reconcile", "/resume": "/resume 3e04068b45da", "/status": "/status", "/history": "/history",
    "/steps": "/steps", "/model": "/model openrouter/anthropic/claude-sonnet", "/rename": "/rename Login rate limit",
    "/archive": "/archive", "/unarchive": "/unarchive", "/delete": "/delete", "/fork": "/fork",
    "/side": "/side what does this regex match?", "/mode": "/mode accept-edits",
    "/plan": "/plan add rate limiting to login", "/goal": "/goal ship the login fix with tests",
    "/permissions": "/permissions read-only", "/raw": "/raw", "/presets": "/presets save brief Answer in 3 bullets",
    "/theme": "/theme light", "/edits": "/edits", "/attach": "/attach screenshot.png", "/statusline": "/statusline status revision",
    "/title": "/title Novex · api", "/tui": "/tui fullscreen", "/vim": "/vim on", "/keymap": "/keymap bind c-g /cost",
    "/pet": "/pet cat", "/ps": "/ps job-42", "/stop": "/stop job-42", "/config": "/config", "/mcp": "/mcp",
    "/models": "/models openrouter claude", "/subagents": "/subagents", "/warnings": "/warnings", "/doctor": "/doctor",
    "/voice": "/voice", "/recap": "/recap", "/export": "/export notes.md", "/diagnostics": "/diagnostics report.json",
    "/copy": "/copy", "/pwd": "/pwd", "/cd": "/cd src", "/diff": "/diff src/app.py", "/review": "/review src/app.py",
    "/mention": "/mention README.md", "/init": "/init", "/worktree": "/worktree ../api-fix", "/tools": "/tools verbose",
    "/repo": '/repo "C:\\code\\api"', "/tool": '/tool repo__read {"path": "README.md"}',
    "/skills": "/skills search pdf", "/knowledge": "/knowledge search rate limit",
    "/wiki": "/wiki search tracing", "/compact": "/compact", "/reset": "/reset", "/cost": "/cost", "/context": "/context explain",
    "/web": "/web qr", "/verify": "/verify http://localhost:3000", "/checkpoints": "/checkpoints", "/rewind": "/rewind 2",
    "/memory": "/memory set language English", "/thinking": "/thinking full", "/budget": "/budget raise",
    "/end": "/end", "/exit": "/exit",
}


def entries(commands):
    """(name, argument form, description, example) for each command in the help table."""
    rows = []
    for usage, description in commands.items():
        match = re.match(r"(/[a-z-]+)\s*(.*)$", usage)
        if match:
            rows.append((match.group(1), match.group(2).strip(), description, EXAMPLES.get(match.group(1), "")))
    return rows


def usage_lines(commands, width=100):
    """/help: each command with its argument form, what it does and an example."""
    lines = []
    for usage, description in commands.items():
        name = re.match(r"(/[a-z-]+)", usage)
        example = EXAMPLES.get(name.group(1)) if name else None
        lines.append(f"{usage:24} {description}")
        if example and example != usage:
            lines.append(f"{'':24} e.g. {example}")
    return lines
