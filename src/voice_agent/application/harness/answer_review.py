"""An optional second opinion on the final answer before a request is marked done (AgentConfig.review_answers).

Anthropic's harness research found that agents rate their own work too generously, and that a separate
evaluator catches answers that claim more than the tools showed. When the model gives its final answer, one
reviewer call (no tools) sees the request, the tool calls and results of this request (abridged) and the draft
answer, and replies with a JSON verdict. "revise" sends the feedback back to the agent once per request, which
may use tools again before answering; "pass", an unreadable verdict or a failed call keeps the answer. The
review's tokens and cost count in the session's usage and budget like any model call."""
import json
import logging
from time import monotonic

from voice_agent.application.harness.retrieval import objective
from voice_agent.application.tool_activity import turn_tool_results
from voice_agent.application.usage import budget_stop

PROMPT = (
    "You review an AI coding agent's final answer before the user sees it. Judge only from the evidence given: "
    "the user's request, the tool calls and their results, and the draft answer. Say \"revise\" when the answer "
    "claims something the results do not show (for example tests passing that were never run, or a change that "
    "failed), skips part of the request, or ignores a failed step. Otherwise say \"pass\". Reply with JSON only: "
    "{\"verdict\": \"pass\" | \"revise\", \"feedback\": \"what exactly to fix, in one or two sentences\"}.")
EVIDENCE_CHARACTERS = 12000


def evidence(state, answer):
    steps = []
    for function, result in turn_tool_results(state["history"]):
        steps.append(f"- {function.get('name')} {function.get('arguments', '')[:300]}\n  -> {result[:600]}")
    text = "\n".join(steps) or "(no tool calls in this request)"
    if len(text) > EVIDENCE_CHARACTERS:
        text = text[:EVIDENCE_CHARACTERS] + "\n[evidence truncated]"
    return (f"User request:\n{objective(state)[:4000]}\n\nTool calls and results:\n{text}\n\n"
            f"Draft answer:\n{answer[:6000]}")


def verdict(reply):
    """(verdict, feedback) from the reviewer's reply text; ("pass", "") when it cannot be read."""
    text = (reply or {}).get("content") or ""
    start, end = text.find("{"), text.rfind("}")
    try:
        value = json.loads(text[start:end + 1]) if start >= 0 else {}
    except ValueError:
        value = {}
    if value.get("verdict") == "revise" and isinstance(value.get("feedback"), str) and value["feedback"].strip():
        return "revise", value["feedback"].strip()[:1000]
    return "pass", ""


def review(harness, state, answer):
    """Feedback for the agent when the reviewer asks for a revision, else None."""
    if harness.model is None or budget_stop(state, harness.budget):
        return None
    selector, info = harness._model_facts()
    started = monotonic()
    try:
        reply = harness.model.respond([{"role": "system", "content": PROMPT},
                                       {"role": "user", "content": evidence(state, answer)}], {})
    except Exception as exc:
        logging.getLogger(__name__).warning("Answer review skipped (%s)", type(exc).__name__)
        return None
    harness._record_summary(state, {"reply": reply, "model": selector, "info": info,
                                    "ms": (monotonic() - started) * 1000})
    decision, feedback = verdict(reply)
    state["answer_review"] = {"verdict": decision, "feedback": feedback}
    return feedback if decision == "revise" else None


def feedback_message(pending):
    """The transient instruction that carries a review back to the agent (not stored in the history)."""
    return {"role": "user", "content": (
        "Before your answer reached the user, a reviewer checked it against the tool results and asked for a "
        f"revision: {pending['feedback']}\nYour draft answer was:\n{pending['draft'][:3000]}\n"
        "Fix what the reviewer found (use tools if needed), or explain plainly why the draft was right, "
        "then give your final answer.")}
