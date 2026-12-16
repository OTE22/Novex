"""Project a Novex session snapshot into protocol items, and the change between two snapshots into
notifications.

The journal stores whole session snapshots; the protocol shows them as a list of items with stable ids, so a
client renders each item once and updates it in place. Item ids: a tool call keeps the model's call id,
messages use their position in the history (``u12``, ``a13``), and a context summary is ``summary-N``."""
import json

from voice_agent.presentation.protocol.models import (AgentMessage, ApprovalRequested, CommandResult, ContextSummary,
                                                      Folder, Helper, ItemEvent, Thread, ThreadStatus, ToolCall,
                                                      TurnCompleted, Usage, UserMessage)

RESULT_CHARACTERS = 12000  # tool results are stored at most this long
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
    if isinstance(value, dict) and value.get("declined"):
        return "skipped", None
    if isinstance(value, dict) and value.get("error"):
        return ("denied" if value.get("blocked_by") else "failed"), str(value["error"])[:500]
    if isinstance(value, dict) and value.get("passed") is False:
        return "failed", None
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
                                reason=pending.get("review_reason"), upgrade=pending.get("upgrade"),
                                boundary=pending.get("boundary"), proposedBy=pending.get("proposed_by")))
    return out


def usage(state):
    """Cost and context use, when known."""
    context = state.get("context") or {}
    window = context.get("window_tokens") if isinstance(context.get("window_tokens"), int) else None
    used = context.get("prompt_tokens") if context.get("source") == "tokens" else None
    if not isinstance(used, int) and window:
        used = round(float(context.get("used") or 0) * window)
    cost = (state.get("usage") or {}).get("cost")
    if window is None and not isinstance(cost, (int, float)):
        return None
    return Usage(costUsd=round(cost, 6) if isinstance(cost, (int, float)) else None,
                 contextTokens=max(min(used, window), 0) if isinstance(used, int) and window else None,
                 contextWindowTokens=window)


def helpers(state):
    """The latest delegation's helpers."""
    rows = list((state.get("helpers") or {}).values())
    if not rows:
        return []
    latest = [row for row in rows if row.get("call") == rows[-1].get("call")]
    out = []
    for row in latest:
        doing = row.get("doing") if isinstance(row.get("doing"), dict) else {}
        out.append(Helper(index=row.get("index") or 0, role=row.get("role"),
                          objective=" ".join(str(row.get("objective") or "").split())[:300],
                          status=str(row.get("status") or "working"),
                          doingTool=doing.get("tool") or ("thinking" if row.get("doing") == "thinking" else None),
                          doingTarget=doing.get("target"),
                          error=str(row["error"])[:300] if row.get("error") else None))
    return out


def thread(state):
    shared = state.get("shared_path") or {}
    learned = state.get("learning_result") or {}
    return Thread(id=state["id"], title=state.get("name"), status=state["status"], revision=state["revision"],
                  sequence=state["sequence"],
                  mode="plan" if state.get("plan_mode") else state.get("approval_mode", "manual"),
                  message=state.get("message"), items=items(state),
                  folder=Folder(kind=shared["kind"], path=shared["path"]) if shared.get("path") else None,
                  usage=usage(state), helpers=helpers(state),
                  result=CommandResult(command=learned.get("command"), summary=str(learned.get("summary") or ""),
                                       lines=[str(line) for line in learned.get("lines") or []])
                  if learned else None,
                  budgetPaused=bool(state.get("budget_paused")))


FINAL = {"completed", "failed", "denied", "uncertain", "skipped"}


def status(state):
    """The thread/status notification for a snapshot (everything about the thread except its items)."""
    view = thread(state)
    return ThreadStatus(threadId=view.id, status=view.status, revision=view.revision, sequence=view.sequence,
                        message=view.message, mode=view.mode, title=view.title, folder=view.folder,
                        usage=view.usage, helpers=view.helpers, result=view.result, budgetPaused=view.budgetPaused)


def same(a, b):
    """Two status notifications that differ only in their journal sequence are the same."""
    return a.model_dump(exclude={"sequence"}) == b.model_dump(exclude={"sequence"})


def changes(previous, state):
    """Notifications (method, params) for moving from the previous snapshot (or None) to state."""
    sid = state["id"]
    before = {item.id: item for item in (items(previous) if previous else [])}
    out = []
    if previous is None or not same(status(previous), status(state)):
        out.append(("thread/status", status(state)))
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
