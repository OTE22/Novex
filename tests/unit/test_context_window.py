"""Long tool turns keep their newest observations whole and earlier answers in summary."""
import json

from voice_agent.application.harness.compaction import context_messages


def reading_turn(request, reads, answer=None):
    history = [{"role": "user", "content": request}]
    for index in range(reads):
        call = {"id": f"{request}-{index}", "type": "function",
                "function": {"name": "repo__read", "arguments": json.dumps({"path": f"f{index}.py"})}}
        history.append({"role": "assistant", "tool_calls": [call]})
        history.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps({"text": f"{index}:" + "x" * 6000})})
    if answer:
        history.append({"role": "assistant", "content": answer})
    return history


def tool_contents(messages):
    return [m["content"] for m in messages if m["role"] == "tool"]


def test_small_budget_abridges_oldest_reads_and_keeps_the_newest_whole():
    state = {"timezone": "UTC", "history": reading_turn("read the code", 20)}
    contents = tool_contents(context_messages(state, 32000))
    assert len(contents) == 20
    assert contents[0].endswith("[abridged]") and not contents[-1].endswith("[abridged]")
    assert contents[-1] == state["history"][-1]["content"]
    whole = [c for c in contents if not c.endswith("[abridged]")]
    assert len(whole) >= 2 and len(json.dumps(context_messages(state, 32000))) < 32000


def test_large_budget_keeps_every_read_and_the_previous_turn():
    history = reading_turn("read the code", 20, "It is a voice agent harness.") + [{"role": "user", "content": "ok"}]
    state = {"timezone": "UTC", "history": history}
    messages = context_messages(state, 240000)
    assert not any(c.endswith("[abridged]") for c in tool_contents(messages))
    assert messages[-1]["content"] == "ok" and len(tool_contents(messages)) == 20


def test_dropped_exchange_keeps_its_answer_excerpt():
    history = reading_turn("read the code", 20, "It is a voice agent harness.")
    history += reading_turn("ok", 6)
    messages = context_messages({"timezone": "UTC", "history": history}, 32000)
    summary = next(m["content"] for m in messages if m["content"] and "abbreviated" in str(m["content"]))
    assert "It is a voice agent harness." in summary and "read the code" in summary
