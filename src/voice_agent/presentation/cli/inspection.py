"""Inspect harness capabilities and perform explicit terminal-local actions."""
import json
import os
import re
from urllib.parse import quote, urlencode, urlsplit

from .workspace import clipboard, git, transcript, working_diff


HELP = {
    "/config": "Inspect the service configuration and enabled features.",
    "/mcp": "List MCP servers with their token status and allowed tools. Add servers with novex mcp add.",
    "/models [PROVIDER [SEARCH]]": "Connect a provider and select a model, or list models by provider.",
    "/subagents": "Count this session's helpers and list each one's status.",
    "/warnings": "Show failure and uncertain-outcome events for this session.",
    "/doctor": "Check service liveness and readiness.",
    "/voice": "Open this session's voice controls using the printed dashboard link.",
    "/recap": "Show recent conversation and pending work.",
    "/export FILE": "Save the transcript as a new Markdown file.",
    "/diagnostics FILE": "Save local diagnostics without conversation text.",
    "/copy": "Copy the latest completed assistant message to the local clipboard.",
    "/pwd": "Show this terminal session's workspace.",
    "/cd DIR": "Change this terminal session's workspace.",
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


def helper_summary(rows):
    """One line above the helper list: how many helpers the session ran and how many work, finished or failed."""
    counts = {}
    for row in rows:
        counts[row.get("status", "?")] = counts.get(row.get("status", "?"), 0) + 1
    order = ["working", "done", "failed", "cancelled"]
    parts = [f"{counts[name]} {name}" for name in order + sorted(set(counts) - set(order)) if counts.get(name)]
    return f"{len(rows)} helper{'s' if len(rows) != 1 else ''} in this session: " + ", ".join(parts)


def helper_line(row):
    """One delegated assistant: number, status, role, objective, reads, tokens, seconds and any stop or error."""
    parts = [f"{row.get('index', '?')}. {row.get('status', '?')}"]
    if row.get("role"):
        parts.append(str(row["role"]))
    parts.append(" ".join(str(row.get("objective", "")).split())[:70])
    if isinstance(row.get("reads"), int):
        parts.append(f"{row['reads']}{'/' + str(row['limit']) if row.get('limit') else ''} "
                     f"read{'s' if (row.get('limit') or row['reads']) != 1 else ''}")
    doing = row.get("doing")
    if doing == "thinking":
        parts.append("now: thinking")
    elif isinstance(doing, dict):
        parts.append(f"now: {doing.get('tool')} {' '.join(str(doing.get('target', '')).split())[:60]}".rstrip())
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


def preferences(arg, request, output):
    """/memory set LABEL TEXT and /memory forget LABEL: edit saved preferences."""
    action, _, rest = arg.partition(" ")
    label, _, value = rest.partition(" ")
    if label and label not in {".", ".."} and "/" not in label and action == "set" and value:
        output(request("/memory/" + quote(label, safe=""), {"value": value}, method="PUT"))
    elif label and label not in {".", ".."} and "/" not in label and action == "forget" and not value:
        output(request("/memory/" + quote(label, safe=""), method="DELETE"))
    else:
        raise ValueError("Use /memory, /memory set LABEL TEXT or /memory forget LABEL.")


def inspect_command(command, arg, path, request, workspace, output):
    sid = path.rsplit("/", 1)[-1]
    root = workspace.root(sid)
    if command == "/config" and not arg:
        profile = request("/configuration")
        try:
            profile = {**profile, "speech": request("/speech")}
        except RuntimeError:
            pass
        output(profile)
    elif command == "/models":
        provider, _, search = arg.partition(" ")
        output(request(model_catalog_path(provider, search.strip())))
    elif command == "/mcp" and not arg:
        from .mcp_setup import describe
        try:
            rows = request("/configuration/mcp")
        except RuntimeError:
            output(request("/configuration").get("servers", []))
        else:
            output("\n".join(describe(row) for row in rows) or "No MCP servers yet. Add one with: novex mcp add NAME URL")
    elif command == "/subagents" and not arg:
        state = request(path)
        rows = list((state.get("helpers") or {}).values())
        findings = [f"   shared by {item.get('helper')}: {' '.join(str(item.get('text', '')).split())[:160]}"
                    for item in state.get("findings") or []]
        output("\n".join([helper_summary(rows)] + [helper_line(row) for row in rows]
                          + (["Findings:"] + findings if findings else []))
               if rows else state.get("children") or "No child tasks recorded.")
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
    elif command == "/doctor" and not arg:
        output({kind: request("/health/" + kind)["status"] for kind in ("live", "ready")})
    elif command == "/voice" and not arg:
        base = urlsplit(os.environ.get("VOICE_AGENT_URL", "http://127.0.0.1:8765"))
        if base.username or base.password or base.query or base.fragment:
            raise ValueError("Use a service URL without embedded credentials, query or fragment.")
        output("Sign in and select the microphone: " + base.geturl().rstrip("/") + "/?" + urlencode({"session": sid}))
    elif command == "/recap" and not arg:
        state = request(path)
        recent = [m for m in state["history"] if m["role"] in {"user", "assistant"} and m.get("content")]
        output({"status": state["status"], "recent": recent[-4:], "pending": state["pending"], "goal": state.get("goal")})
    elif command in {"/export", "/diagnostics"} and arg:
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
    elif command == "/pwd" and not arg:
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


def case_line(row):
    """One saved case: ID, request, checks and its last result."""
    result = row.get("result")
    mark = "not run" if not result else "passed" if result["passed"] else "FAILED"
    checks = []
    for field, label in (("tools_include", "uses"), ("tools_exclude", "avoids"), ("contains", "answer has"),
                         ("excludes", "answer lacks")):
        checks += [f"{label} {value}" for value in row["checks"].get(field, [])]
    line = f"{row['id']}  {mark:7}  {row['prompt'][:60]!r}  ({'; '.join(checks) or 'status only'})"
    if result and not result["passed"]:
        failed = [name for name, ok in result.get("checks", {}).items() if not ok]
        line += "\n    failed: " + (", ".join(failed) or result.get("error") or "see the report")
        if result.get("error"):
            line += f" ({result['error']})"
    return line


def run_cases_command(request, operation, case=None, wait=2.0):
    """`novex cases`: list saved cases, run them and wait for the results, or remove one."""
    from time import sleep
    if operation == "remove":
        if not case:
            raise ValueError("Use novex cases remove ID.")
        request("/cases/" + case, method="DELETE")
        print(f"Removed {case}.")
        return
    if operation == "run":
        started = request("/cases/run", {})
        print(f"Running {started['total']} saved case(s) with the current model. This uses model calls.", flush=True)
        while True:
            status = request("/cases")["run"]
            if not status.get("running"):
                break
            sleep(wait)
        if status.get("error"):
            raise RuntimeError("The run stopped: " + status["error"])
        print(f"{len(status.get('passed', []))} passed, {len(status.get('failed', []))} failed.")
        if status.get("broke"):
            print("Broke since the last run: " + ", ".join(status["broke"]))
        if status.get("fixed"):
            print("Fixed since the last run: " + ", ".join(status["fixed"]))
    rows = request("/cases")["cases"]
    if not rows:
        print("No saved test cases. After a request that went wrong, type /case save in the chat.")
        return
    for row in rows:
        print(case_line(row))
    if operation == "run" and any(row["result"] and not row["result"]["passed"] for row in rows):
        raise SystemExit(1)

