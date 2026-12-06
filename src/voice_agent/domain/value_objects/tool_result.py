"""Encode bounded tool output and preserve model function-call/result pairing."""
import json


def record_result(state, call, result):
    content = json.dumps(result, ensure_ascii=False, allow_nan=False)
    if len(content) > 12000:
        content = content[:12000] + " [output truncated]"
    function = {"name": call["tool"], "arguments": json.dumps(call["arguments"])}
    state["history"].extend([
        {"role": "assistant", "tool_calls": [{"id": call["id"], "type": "function", "function": function}]},
        {"role": "tool", "tool_call_id": call["id"], "content": content}])
    return content
