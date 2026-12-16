"""Encode bounded tool output and preserve model function-call/result pairing."""
import json

# Recorded tool results are at most this many characters of JSON.
RESULT_LIMIT = 12000


def record_result(state, call, result):
    content = json.dumps(result, ensure_ascii=False, allow_nan=False)
    if len(content) > RESULT_LIMIT:
        content = content[:RESULT_LIMIT] + " [output truncated]"
    function = {"name": call["tool"], "arguments": json.dumps(call["arguments"])}
    history = state["history"]
    function_call = {"id": call["id"], "type": "function", "function": function}
    index = state.get("tool_batch", {}).get("history_index", len(history))
    if index == len(history):
        history.append({"role": "assistant", "tool_calls": [function_call]})
    else:
        history[index]["tool_calls"].append(function_call)
    history.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    return content
