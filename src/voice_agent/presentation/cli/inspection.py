"""Inspect harness capabilities and perform explicit terminal-local actions."""
import json
import os
import re
from urllib.parse import quote, urlencode, urlsplit

from .workspace import clipboard, git, transcript, working_diff


HELP = {
    "/config, /debug-config": "Inspect the service configuration.",
    "/apps": "List configured MCP connector names.",
    "/mcp [verbose]": "List discovered tools or show schemas and grants.",
    "/models [PROVIDER [SEARCH]]": "Connect a provider and select a model, or list models by provider.",
    "/subagents": "Show recorded child task IDs and phases.",
    "/memories [set LABEL TEXT | forget LABEL]": "Inspect or edit your saved preferences.",
    "/warnings": "Show failure and uncertain-outcome events for this session.",
    "/daemon": "Check service liveness and readiness.",
    "/voice": "Open this session's voice controls using the printed dashboard link.",
    "/experimental": "Inspect enabled service features.",
    "/recap": "Show recent conversation and pending work.",
    "/export FILE": "Save the transcript as a new Markdown file.",
    "/feedback FILE": "Save local diagnostics without conversation text.",
    "/copy": "Copy the latest completed assistant message to the local clipboard.",
    "/pwd, /cwd, /cd DIR": "Show or change this terminal session's workspace.",
    "/diff [PATH]": "Show staged and unstaged diffs and untracked filenames.",
    "/review [PATH]": "Send a working-tree diff to the agent for review.",
    "/mention FILE | --clear": "Attach a UTF-8 file to the next ordinary turn, or detach it.",
    "/init": "Create an AGENTS.md scaffold in the workspace.",
    "/worktree NEW_DIR": "Create a detached Git worktree and select it locally.",
}


def model_catalog_path(provider="", search=""):
    if not provider and not search:
        return "/models"
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", provider):
        raise ValueError("Choose a provider from /models before searching.")
    return "/models/" + provider + ("?" + urlencode({"search": search}) if search else "")


def helper_line(row):
    """One delegated assistant: number, status, role, objective, reads, tokens, seconds and any stop or error."""
    parts = [f"{row.get('index', '?')}. {row.get('status', '?')}"]
    if row.get("role"):
        parts.append(str(row["role"]))
    parts.append(" ".join(str(row.get("objective", "")).split())[:70])
    if isinstance(row.get("reads"), int):
        parts.append(f"{row['reads']} read{'s' if row['reads'] != 1 else ''}")
    if row.get("tokens"):
        parts.append(f"{row['tokens']:,} tokens")
    if row.get("proposed"):
        parts.append(f"{row['proposed']} change{'s' if row['proposed'] != 1 else ''} proposed")
    if isinstance(row.get("seconds"), (int, float)):
        parts.append(f"{row['seconds']:.1f}s")
    if row.get("stopped"):
        parts.append(f"stopped at its {row['stopped']} limit")
    if row.get("error"):
        parts.append(str(row["error"])[:120])
    return " · ".join(parts)


def inspect_command(command, arg, path, request, workspace, output):
    sid = path.rsplit("/", 1)[-1]
    root = workspace.root(sid)
    if command in {"/config", "/debug-config", "/apps"} and not arg:
        profile = request("/configuration")
        output(profile.get("servers", []) if command == "/apps" else profile)
    elif command == "/models":
        provider, _, search = arg.partition(" ")
        output(request(model_catalog_path(provider, search.strip())))
    elif command == "/mcp" and arg in {"", "verbose"}:
        tools = request("/tools")
        output(tools if arg else [item["name"] for item in tools])
    elif command == "/subagents" and not arg:
        state = request(path)
        rows = list((state.get("helpers") or {}).values())
        findings = [f"   shared by {item.get('helper')}: {' '.join(str(item.get('text', '')).split())[:160]}"
                    for item in state.get("findings") or []]
        output("\n".join([helper_line(row) for row in rows] + (["Findings:"] + findings if findings else []))
               if rows else state.get("children") or "No child tasks recorded.")
    elif command == "/memories":
        action, _, rest = arg.partition(" ")
        label, _, value = rest.partition(" ")
        if not arg:
            output(request("/memory"))
        elif label and label not in {".", ".."} and "/" not in label and action == "set" and value:
            output(request("/memory/" + quote(label, safe=""), {"value": value}, method="PUT"))
        elif label and label not in {".", ".."} and "/" not in label and action == "forget" and not value:
            output(request("/memory/" + quote(label, safe=""), method="DELETE"))
        else:
            raise ValueError("Use /memories, /memories set LABEL TEXT or /memories forget LABEL.")
    elif command == "/warnings" and not arg:
        after = 0
        last = request(path)["sequence"]
        warnings = []
        while after < last:
            events = request(path + f"/events?after={after}")
            if not events:
                break
            warnings.extend((e["sequence"], e["state"]["message"]) for e in events
                            if e["sequence"] <= last and e["kind"] in {"failed", "uncertain", "subagent_failed"})
            after = events[-1]["sequence"]
        output(warnings or "No recorded warnings.")
    elif command == "/daemon" and not arg:
        output({kind: request("/health/" + kind)["status"] for kind in ("live", "ready")})
    elif command == "/experimental" and not arg:
        profile = request("/configuration")
        output({"delegation": profile.get("delegation", False), "speech": request("/speech")})
    elif command == "/voice" and not arg:
        base = urlsplit(os.environ.get("VOICE_AGENT_URL", "http://127.0.0.1:8765"))
        if base.username or base.password or base.query or base.fragment:
            raise ValueError("Use a service URL without embedded credentials, query or fragment.")
        output("Sign in and select the microphone: " + base.geturl().rstrip("/") + "/?" + urlencode({"session": sid}))
    elif command == "/recap" and not arg:
        state = request(path)
        recent = [m for m in state["history"] if m["role"] in {"user", "assistant"} and m.get("content")]
        output({"status": state["status"], "recent": recent[-4:], "pending": state["pending"], "goal": state.get("goal")})
    elif command in {"/export", "/feedback"} and arg:
        state = request(path)
        content = transcript(state) if command == "/export" else json.dumps({
            "status": state["status"], "revision": state["revision"], "sequence": state["sequence"],
            "live": request("/health/live"), "ready": request("/health/ready")}, indent=2)
        output(str(workspace.write_new(sid, arg, content)))
    elif command == "/copy" and not arg:
        history = request(path)["history"]
        latest = next((m["content"] for m in reversed(history) if m["role"] == "assistant" and m.get("content")), None)
        if not latest:
            raise ValueError("No completed assistant response to copy.")
        clipboard(latest)
        output("Copied.")
    elif command in {"/pwd", "/cwd"} and not arg:
        output(str(root))
    elif command == "/cd" and arg:
        output(str(workspace.change(sid, arg)))
    elif command == "/diff":
        output(working_diff(root, arg) or "No working-tree changes.")
    elif command == "/mention" and arg:
        if arg == "--clear":
            workspace.mentions.pop(sid, None)
            output("Attachment cleared.")
        else:
            workspace.mention(sid, arg)
            output("File attached to your next ordinary turn.")
    elif command == "/init" and not arg:
        output(str(workspace.write_new(sid, "AGENTS.md",
                   "# Repository instructions\n\n## Purpose\n\n## Development commands\n\n## Verification\n")))
    elif command == "/worktree" and arg:
        target = (root / arg).resolve()
        if target.exists():
            raise ValueError("Choose a new worktree directory.")
        git(root, "worktree", "add", "--detach", "--", str(target), "HEAD")
        output(str(workspace.change(sid, target)))
    else:
        return False
    return True
