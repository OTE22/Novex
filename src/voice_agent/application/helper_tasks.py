"""Helper tasks: one bounded row per delegated assistant in the session, for the terminal, dashboard and replay."""
from datetime import datetime, timezone

KEEP = 24
STATUS = {"started": "working", "working": "working", "shared": "working", "completed": "done", "failed": "failed"}
KEEP_FINDINGS = 40


def track_helper(state, key, call_id, index, phase, detail):
    """Update the row for helper ``index`` of tool call ``call_id``. Rows are pure session data: the objective,
    role, skills, status, reads used and allowed, tokens, changes proposed, seconds, why it stopped early, its error,
    and while it works what it is doing now ("thinking" or the tool and its target).
    Only the newest ``KEEP`` rows are kept."""
    helpers = state.setdefault("helpers", {})
    row = helpers.get(key)
    if row is None:
        row = helpers[key] = {"call": call_id, "index": index, "status": "working",
                              "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        for old in list(helpers)[:-KEEP]:
            del helpers[old]
            state.get("children", {}).pop(old, None)
    row["status"] = STATUS.get(phase, phase)
    if phase == "started":
        row["assigned"] = detail.get("assigned") is True
    for field, limit in (("objective", 300), ("role", 32), ("error", 300), ("stopped", 16)):
        if isinstance(detail.get(field), str):
            row[field] = detail[field][:limit]
    if isinstance(detail.get("skills"), list):
        row["skills"] = [str(name)[:80] for name in detail["skills"][:4]]
    activity = detail.get("doing")
    if activity == "thinking":
        row["doing"] = "thinking"
    elif isinstance(activity, dict) and isinstance(activity.get("tool"), str):
        row["doing"] = {"tool": activity["tool"][:64], "target": " ".join(str(activity.get("target") or "").split())[:160]}
    if row["status"] != "working":
        row.pop("doing", None)
    for field in ("reads", "tokens", "proposed", "limit"):
        if isinstance(detail.get(field), int) and not isinstance(detail.get(field), bool):
            row[field] = detail[field]
    if isinstance(detail.get("seconds"), (int, float)) and not isinstance(detail.get("seconds"), bool):
        row["seconds"] = detail["seconds"]
    return row


def record_finding(state, call_id, index, detail):
    """Keep a finding one helper shared with the others: who shared it, in which delegation, and the text.
    Only the newest ``KEEP_FINDINGS`` are kept."""
    if not isinstance(detail.get("finding"), str):
        return None
    finding = {"call": call_id, "helper": index, "text": detail["finding"][:500],
               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if isinstance(detail.get("role"), str):
        finding["role"] = detail["role"][:32]
    findings = state.setdefault("findings", [])
    findings.append(finding)
    del findings[:-KEEP_FINDINGS]
    row = (state.get("helpers") or {}).get(f"{call_id}/{index}")
    if row is not None:
        row["shared"] = row.get("shared", 0) + 1
    return finding


def cancel_helpers(state):
    """Fence the visible task rows when a turn is cancelled, replaced or ended."""
    for key, row in (state.get("helpers") or {}).items():
        if row.get("status") == "working":
            row["status"] = "cancelled"
            state.setdefault("children", {})[key] = "cancelled"
