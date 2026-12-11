"""Render a session's working memory as markdown, the way coding assistants keep a per-session memory file."""
from datetime import datetime, timezone


def render_session_memory(state):
    """Markdown for sessions/<id>.md: what the session is about and what compaction has summarized so far.

    The session journal remains the source of truth; this is a readable mirror of it."""
    compaction = state.get("compaction") or {}
    shared = state.get("shared_path") or {}
    goal = (state.get("goal") or {}).get("text")
    usage = state.get("usage") or {}
    context = state.get("context") or {}
    lines = [f"# Session {state.get('name') or state['id']}", "",
             f"- Session ID: `{state['id']}`",
             f"- Updated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
             f"- Shared folder: {shared.get('path', 'none')}",
             f"- Permission mode: {'plan' if state.get('plan_mode') else state.get('approval_mode') or 'manual'}",
             f"- Messages: {len(state.get('history', []))}, compacted through message {compaction.get('through', 0)}"
             f" ({compaction.get('count', 0)} compaction{'s' if compaction.get('count', 0) != 1 else ''})",
             f"- Context used: {round(context.get('used', 0) * 100)}%",
             f"- Tokens so far: {usage.get('total_tokens', 0)}"]
    if goal:
        lines += ["", "## Session goal", "", goal]
    lines += ["", "## Summary", ""]
    if compaction.get("summary"):
        lines.append(compaction["summary"])
    else:
        lines.append("No model summary yet. Earlier exchanges are kept as short excerpts:")
        for excerpt in compaction.get("excerpts", []):
            request = str(excerpt.get("request", "")).replace("\n", " ")[:200]
            answer = str(excerpt.get("assistant") or excerpt.get("tool") or "").replace("\n", " ")[:240]
            lines.append(f"- **Request:** {request}" + (f"\n  **Answer:** {answer}" if answer else ""))
    return "\n".join(lines) + "\n"
