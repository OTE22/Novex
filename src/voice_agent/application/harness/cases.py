"""Save a turn that went wrong as a test case, so later changes to Novex are checked against it.

A case keeps the request, a small copy of the files the turn read or changed (as they were before its edits)
and checks the owner chose or the turn's rating suggests. Cases stay in the owner's database; nothing is
sent anywhere. ``novex cases run`` replays them against the current model in a throwaway copy."""
from hashlib import sha256
import json
import os
import shlex

from voice_agent.application.tool_activity import turn_tool_results
from voice_agent.domain import Conflict
from .learning import eligible, reflect, scope

COMMAND = "/case"
# What a saved copy of the workspace may hold: enough to reproduce a turn, never a whole project.
MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES = 20, 256 * 1024, 1024 * 1024
PATH_TOOLS = {"repo__read", "repo__edit", "repo__write", "repo__ls"}
EDITS = {"repo__edit", "repo__write"}
# Files that commonly hold secrets are never copied into a case.
SECRET_NAMES = (".env", ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_ed25519", "credentials", "secrets")
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
OPTIONS = {"--contains": "contains", "--excludes": "excludes", "--uses": "tools_include", "--avoids": "tools_exclude"}
USAGE = ('Use /case save [--contains TEXT] [--excludes TEXT] [--uses TOOL] [--avoids TOOL], /case list '
         'or /case remove ID.')


def secret(path):
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.startswith(SECRET_NAMES) or name.endswith(SECRET_SUFFIXES)


def prompt_of(history):
    """The text of the turn's request (images are not kept)."""
    for message in reversed(history):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            return str(content or "").strip()
    return ""


def parse_options(text):
    """Checks the owner asked for, as evaluator fields."""
    try:
        words = shlex.split(text, posix=os.name != "nt") if text else []
    except ValueError as exc:
        raise ValueError("Close the quotes around the text. " + USAGE) from exc
    words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]
    checks = {}
    while words:
        flag = words.pop(0)
        if flag not in OPTIONS or not words or not words[0].strip():
            raise ValueError(USAGE)
        value = words.pop(0).strip()[:300]
        checks.setdefault(OPTIONS[flag], []).append(value)
    return checks


def suggested(rating, facts):
    """Checks that follow from the reason the turn was rated for, confirmed by what the turn did."""
    reason = (rating or {}).get("reason")
    checks = {}
    if reason == "verify" and facts["edits"]:
        checks["tools_include"] = ["repo__verify"]
    if reason == "execution":
        checks["status"] = ["done"]
    return checks


def touched_paths(history):
    """Files the turn named, in order, with whether it changed them."""
    paths = {}
    for function, _ in turn_tool_results(history):
        if function.get("name") not in PATH_TOOLS:
            continue
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except ValueError:
            continue
        path = arguments.get("path")
        if isinstance(path, str) and path.strip() and function["name"] != "repo__ls":
            paths[path] = paths.get(path, False) or function["name"] in EDITS
    return paths


def snapshot(harness, state):
    """A copy of the turn's files as they were before it changed them: {path: text}, plus skipped paths."""
    selection = state.get("shared_path") or {}
    if selection.get("kind") != "folder" or not harness.chat_files:
        return {}, []
    files = harness.chat_files(None, selection)
    turn = sum(m.get("role") == "user" for m in state["history"])
    before = {}
    for entry in state.get("checkpoints", []):
        if entry["turn"] == turn:
            before.setdefault(entry["path"], entry["before"])
    kept, skipped, total = {}, [], 0
    for path, changed in touched_paths(state["history"]).items():
        if len(kept) >= MAX_FILES or secret(path):
            skipped.append(path)
            continue
        try:
            if path in before:
                # Created by this turn: the case starts without it.
                if before[path] is None:
                    continue
                data = harness.checkpoints.content(state["id"], before[path]) if harness.checkpoints else None
            elif changed:
                data = None
            else:
                target = files._target(path)
                data = target.read_bytes() if target.is_file() and target.stat().st_size <= MAX_FILE_BYTES else None
            text = data.decode("utf-8") if data is not None and len(data) <= MAX_FILE_BYTES else None
        except (OSError, ValueError, UnicodeDecodeError):
            text = None
        if text is None or total + len(data) > MAX_TOTAL_BYTES:
            skipped.append(path)
            continue
        total += len(data)
        kept[path.replace("\\", "/")] = text
    return kept, skipped


def build(state, rating, facts, chosen, files, mode):
    prompt = prompt_of(state["history"])
    if not prompt or prompt.startswith("/"):
        raise Conflict("The last request was a command. Save a case after a normal request.")
    checks = suggested(rating, facts)
    for field, values in chosen.items():
        checks[field] = sorted(set(checks.get(field, [])) | set(values))
    if not any(checks.get(field) for field in ("contains", "excludes", "tools_include", "tools_exclude")):
        raise ValueError('Say what a good answer does, for example /case save --contains "TEXT", '
                         '--uses repo__verify or --avoids repo__shell.')
    identity = "case-" + sha256(f"{state['id']}:{state['turn_started_ns']}".encode()).hexdigest()[:12]
    case = {"id": identity, "prompt": prompt, "tools_include": checks.pop("tools_include", []), **checks}
    case.setdefault("status", ["done", "awaiting_approval"])
    if files:
        # Edits run only on the throwaway copy; commands still stop for approval, which ends the case.
        case["mode"] = "accept-edits"
        case["files"] = files
    case["source"] = {"session": state["id"], "rating": (rating or {}).get("rating"),
                      "reason": (rating or {}).get("reason"), "mode": mode}
    return case


def describe(case, result=None):
    checks = []
    for field, label in (("tools_include", "uses"), ("tools_exclude", "avoids"), ("contains", "answer has"),
                         ("excludes", "answer lacks")):
        checks += [f"{label} {value}" for value in case.get(field, [])]
    last = "not run yet" if not result else ("passed" if result.get("passed") else "failed") + " on last run"
    files = len(case.get("files", {}))
    return (f"{case['id']} · {case['prompt'][:70]!r} · {'; '.join(checks) or 'status only'} · "
            f"{files} file{'s' if files != 1 else ''} · {last}")


def execute(harness, owner, sid, text, revision, key, remote):
    """Run /case through the journal: save the latest turn, list or remove saved cases."""
    if remote or owner != "local":
        raise Conflict("Save test cases from a local Novex client.")
    _, _, rest = text.strip().partition(" ")
    action, _, arg = rest.strip().partition(" ")
    action = action or "list"
    if action not in {"save", "list", "remove"}:
        raise ValueError(USAGE)
    state = harness.get(owner, sid)
    lines = []
    if action == "save" and not harness.store.received(owner, key):
        if state["revision"] != revision:
            raise Conflict("Session changed. Review the current revision.")
        if not state.get("turn_started_ns") or state["status"] not in {"done", "failed", "cancelled", "ended"} \
                or state.get("pending"):
            raise Conflict("Save a case after a request has finished.")
        chosen = parse_options(arg)
        rows = harness.store.learning_items(owner, scope(state))
        rating = max((r for r in rows if r["status"] == "rating" and r.get("session") == sid),
                     key=lambda r: r["version"], default=None)
        if rating and state.get("rated_turn") != state["turn_started_ns"]:
            rating = None
        files, skipped = snapshot(harness, state)
        mode = "plan" if state.get("plan_mode") else state.get("approval_mode") or "manual"
        case = build(state, rating, reflect(state), chosen, files, mode)
        harness.store.save_case(owner, case)
        lines = [f"Saved test case {case['id']}.", describe(case)]
        if skipped:
            lines.append("Not copied (too large, binary, changed or possibly secret): " + ", ".join(skipped[:10]))
        lines.append("Run your saved cases with: novex cases run")
    elif action == "remove":
        if not arg.strip():
            raise ValueError(USAGE)
        if not harness.store.received(owner, key):
            removed = harness.store.remove_case(owner, arg.strip())
            lines = [f"Removed test case {arg.strip()}." if removed else f"No saved case {arg.strip()}."]
    elif action == "list":
        saved = harness.store.eval_cases(owner)
        lines = [f"{len(saved)} saved test case{'s' if len(saved) != 1 else ''}."] + [
            describe(row["case"], row["result"]) for row in saved]
        if not saved:
            lines.append("After a request that went wrong, type /case save with what a good answer does.")

    def apply(current):
        if current["revision"] != revision:
            raise Conflict("Session changed. Review the current revision.")
        current["learning_result"] = {"command": COMMAND, "revision": revision + 1, "scope": "test cases",
                                      "summary": lines[0], "lines": lines[1:], "items": []}
        current["revision"] = revision + 1
        return current, "case_" + action

    return harness.store.command(owner, sid, key, ["case", sid, revision, sha256(text.encode()).hexdigest()], apply)
