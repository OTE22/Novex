"""Project a Novex session snapshot into protocol items, and the change between two snapshots into
notifications.

The journal stores whole session snapshots; the protocol shows them as a list of items with stable ids, so a
client renders each item once and updates it in place. Item ids: a tool call keeps the model's call id,
messages use their position in the history (``u12``, ``a13``), and a context summary is ``summary-N``."""
import json

from voice_agent.presentation.protocol.models import (AgentMessage, ApprovalRequested, ContextSummary, ItemEvent,
                                                      Thread, ThreadStatus, ToolCall, TurnCompleted, UserMessage)

RESULT_CHARACTERS = 4000
WAITING = {"awaiting_approval": "awaitingApproval", "approved": "approved", "executing": "running"}
TURN_ENDS = {"done", "failed", "uncertain", "cancelled", "ended"}


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def result_status(content):
    try:
        value = json.loads(content)
    except (TypeError, ValueError):
        return "completed", None
    if isinstance(value, dict) and value.get("error"):
        return ("denied" if value.get("blocked_by") else "failed"), str(value["error"])[:500]
    return "completed", None


def items(state):
    """The session's items, oldest first."""
    out, calls = [], {}
    summary = (state.get("compaction") or {})
    summary_at = summary.get("summary_through") if summary.get("summary") else None
    for index, message in enumerate(state.get("history", [])):
        if summary_at is not None and index == summary_at:
            out.append(ContextSummary(id=f"summary-{summary.get('count', 1)}", text=summary["summary"]))
        role = message.get("role")
        if role == "user":
            out.append(UserMessage(id=f"u{index}", text=text_of(message.get("content"))))
        elif role == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                item = ToolCall(id=call["id"], tool=function.get("name", ""),
                                arguments=arguments if isinstance(arguments, dict) else {}, status="running")
                calls[call["id"]] = item
                out.append(item)
            if text := text_of(message.get("content")):
                out.append(AgentMessage(id=f"a{index}", text=text))
        elif role == "tool" and message.get("tool_call_id") in calls:
            item = calls[message["tool_call_id"]]
            content = message.get("content") or ""
            item.status, item.reason = result_status(content)
            item.result = content[:RESULT_CHARACTERS]
    if summary_at is not None and summary_at >= len(state.get("history", [])):
        out.append(ContextSummary(id=f"summary-{summary.get('count', 1)}", text=summary["summary"]))
    pending = state.get("pending")
    if pending and pending.get("id") not in calls:
        status = WAITING.get(state.get("status"))
        if state.get("status") == "uncertain":
            status = "uncertain"
        if status:
            out.append(ToolCall(id=pending["id"], tool=pending["tool"], arguments=pending.get("arguments") or {},
                                status=status, approval=pending.get("approval"),
                                reason=pending.get("review_reason")))
    return out


def thread(state):
    return Thread(id=state["id"], title=state.get("name"), status=state["status"], revision=state["revision"],
                  sequence=state["sequence"],
                  mode="plan" if state.get("plan_mode") else state.get("approval_mode", "manual"),
                  message=state.get("message"), items=items(state))


FINAL = {"completed", "failed", "denied", "uncertain"}


def changes(previous, state):
    """Notifications (method, params) for moving from the previous snapshot (or None) to state."""
    sid = state["id"]
    before = {item.id: item for item in (items(previous) if previous else [])}
    out = []
    if (previous is None or previous["status"] != state["status"] or previous["revision"] != state["revision"]):
        out.append(("thread/status", ThreadStatus(threadId=sid, status=state["status"], revision=state["revision"],
                                                  sequence=state["sequence"], message=state.get("message"))))
    for item in items(state):
        old = before.get(item.id)
        if old == item:
            continue
        final = not isinstance(item, ToolCall) or item.status in FINAL
        if old is None and not final:
            out.append(("item/started", ItemEvent(threadId=sid, item=item)))
        elif old is None or final:
            out.append(("item/completed", ItemEvent(threadId=sid, item=item)))
        else:
            out.append(("item/started", ItemEvent(threadId=sid, item=item)))
        if isinstance(item, ToolCall) and item.status == "awaitingApproval" and (
                old is None or old.status != "awaitingApproval" or previous["revision"] != state["revision"]):
            out.append(("approval/requested", ApprovalRequested(
                threadId=sid, revision=state["revision"], item=item,
                upgrade=(state.get("pending") or {}).get("upgrade"))))
    if state["status"] in TURN_ENDS and (previous is None or previous["status"] != state["status"]):
        out.append(("turn/completed", TurnCompleted(threadId=sid, status=state["status"], revision=state["revision"])))
    return out
