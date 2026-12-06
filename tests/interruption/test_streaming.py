import json
from threading import Event, Thread

from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.llm.chat import ChatModel


def test_streams_text_before_answer_and_drops_superseded_generation(tmp_path):
    harness = build_harness(tmp_path)
    started, resume = Event(), Event()

    class PausingModel:
        """Pauses after its first sentence to allow a concurrent steering command."""
        def respond(self, messages, tools, on_text=None):
            on_text("First sentence.")
            started.set()
            assert resume.wait(5)
            on_text("Stale continuation.")
            return {"content":"Old answer"}

    harness.model = PausingModel()
    sid = harness.start("u","UTC","s")["id"]
    harness.turn("u",sid,"initial",0,"a")
    worker = Thread(target=harness.dispatch_one)
    worker.start()
    try:
        assert started.wait(5)
        row = harness.events("u",sid,2)[0]
        assert row["kind"] == "speech_segment"
        assert row["state"]["fragment"] == "First sentence."
        harness.turn("u",sid,"correction",1,"b")
    finally:
        resume.set()
        worker.join(5)
    state = harness.get("u",sid)
    assert state["history"][-1]["content"] == "correction"
    assert "Stale continuation." not in json.dumps(harness.events("u",sid,2))


def test_model_assembles_streamed_tool_arguments():
    lines = []
    for piece in [{"index":0,"id":"call","function":{"name":"work__read","arguments":"{"}},
                  {"index":0,"function":{"arguments":"}"}}]:
        lines.append("data: " + json.dumps({"choices":[{"delta":{"tool_calls":[piece]}}]}))
    result = ChatModel._stream([*lines,"data: [DONE]"], lambda text: None)
    assert result["tool_calls"][0]["function"] == {"name":"work__read","arguments":"{}"}
