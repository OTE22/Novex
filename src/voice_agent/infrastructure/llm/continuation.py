"""Keep provider-specific tool-call state private and return it only to its issuing model."""
import json


def continuation_for(message, origin):
    calls = message.get("tool_calls")
    if not calls:
        return None
    fields = {key: message[key] for key in ("content", "reasoning_content", "reasoning_details")
              if message.get(key)}
    bindings = [{k: c[k] for k in ("id", "extra_content") if c.get(k)} for c in calls]
    if not fields and not any(bindings):
        return None
    result = {"origin": origin, "calls": bindings, "fields": fields}
    if len(json.dumps(result)) > 256_000:
        raise ValueError("Model tool continuation exceeded the size limit.")
    return result


def wire_messages(messages, origin):
    outgoing = []
    ids = {}
    for message in messages:
        msg = dict(message)
        state = msg.pop("_novex_continuation", None)
        if state and state["origin"] == origin and msg.get("tool_calls"):
            # Older persisted continuations store a single binding on the record itself.
            bindings = state.get("calls", [state])
            restored = []
            for index, call in enumerate(msg["tool_calls"]):
                item = dict(call)
                binding = bindings[index] if index < len(bindings) else {}
                if binding.get("id"):
                    ids[call["id"]] = item["id"] = binding["id"]
                if "extra_content" in binding:
                    item["extra_content"] = binding["extra_content"]
                restored.append(item)
            msg["tool_calls"] = restored
            msg.update(state["fields"])
        if msg.get("role") == "tool" and msg.get("tool_call_id") in ids:
            msg["tool_call_id"] = ids[msg["tool_call_id"]]
        outgoing.append(msg)
    return outgoing


def append_reasoning_details(accumulated, chunks):
    """Reassemble OpenRouter's indexed reasoning blocks from SSE deltas."""
    for position, chunk in enumerate(chunks):
        index = chunk.get("index", position)
        if not isinstance(index, int) or not 0 <= index < 256:
            raise ValueError("Invalid model continuation index.")
        block = accumulated.setdefault(index, {})
        for key, value in chunk.items():
            if key in {"data", "text", "summary"} and isinstance(value, str):
                block[key] = block.get(key, "") + value
            else:
                block[key] = value
