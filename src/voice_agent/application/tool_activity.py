"""Recover the completed call from its journal snapshot and summarize its result."""
import json

from voice_agent.application.artifacts import tool_payload


def turn_tool_results(history):
    """Pair calls with observed results in the current user turn, including multi-call replies."""
    start = next((i + 1 for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "user"), 0)
    functions = {}
    results = []
    for message in history[start:]:
        for call in message.get("tool_calls", []):
            functions[call["id"]] = call["function"]
        if message["role"] == "tool" and (fn := functions.get(message["tool_call_id"])):
            results.append((fn, message["content"]))
    return results


def untested_changes(history):
    """Whether a file edit in the current turn succeeded after the turn's last sandbox check (or with none).

    A declined or failed edit changed nothing, and a skipped or failed check still counts as the check, so the
    user is never asked twice for the same changes."""
    changed = False
    for fn, content in turn_tool_results(history):
        if fn["name"] == "repo__verify":
            changed = False
        elif fn["name"] in {"repo__edit", "repo__write"}:
            try:
                result = json.loads(content)
            except (TypeError, ValueError):
                result = None
            changed = changed or not (isinstance(result, dict) and "error" in result)
    return changed


def repeated_repository_reads(proposals, results):
    """Recognize a batch that would only repeat already confirmed, identical reads."""
    if not proposals or any(p["tool"] not in {"repo__ls", "repo__read"} for p in proposals):
        return False
    for proposal in proposals:
        matches = [content for fn, content in results if fn["name"] == proposal["tool"]
                   and json.loads(fn["arguments"]) == proposal["arguments"]]
        if len(matches) < 2 or matches[-1] != matches[-2]:
            return False
    return True


def incomplete_answer(reason, results):
    """Describe observed tool activity when the provider cannot supply a final answer."""
    if not results:
        raise ValueError("The model returned no final text after a retry. Retry the prompt or select another model.")
    names = dict.fromkeys(fn["name"] for fn, _ in results)
    return (f"Partial result: {len(results)} tool calls returned ({', '.join(names)}). "
            f"{reason} The model did not provide a final explanation. "
            "The results are available in /history.")


def completed_tool(state):
    history = state.get("history", [])
    if not history or history[-1]["role"] != "tool":
        return {}, None
    message = history[-1]
    function = next((call["function"] for item in reversed(history[:-1])
                     for call in item.get("tool_calls", []) if call["id"] == message["tool_call_id"]), {})
    try:
        result = tool_payload(json.loads(message["content"]))
    except (ValueError, TypeError):
        result = None
    return function, result


def result_metrics(result):
    """Include only counters and status codes suitable for metadata-only telemetry."""
    metrics = {}
    if isinstance(result, dict):
        if type(result.get("exit_code")) is int:
            metrics["exit_code"] = result["exit_code"]
        if isinstance(result.get("entries"), list):
            metrics["entries"] = len(result["entries"])
        if isinstance(result.get("text"), str):
            metrics["characters_read"] = len(result["text"])
        if isinstance(result.get("output"), str):
            metrics["output_characters"] = len(result["output"])
        if result.get("error") or result.get("status") in ("failed", "cancelled"):
            metrics["tool_error"] = True
    return metrics
