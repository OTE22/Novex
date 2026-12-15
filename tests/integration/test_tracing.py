"""OpenTelemetry spans follow the GenAI conventions and carry no prompts, arguments or results."""
import json
from uuid import uuid4

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from voice_agent.infrastructure.observability.otel import OtelTracer
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

EDIT = ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "secret new text"})


def test_a_step_has_agent_chat_and_tool_spans_with_counts_but_no_content(tmp_path):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    h, sid, _ = editing_harness(tmp_path, Scripted(EDIT))
    h.tracer = OtelTracer(provider)
    set_mode(h, sid, "accept-edits")
    h.turn("local", sid, "rename the value", h.get("local", sid)["revision"], uuid4().hex)
    while h.dispatch_one():
        pass
    spans = exporter.get_finished_spans()
    names = [s.name for s in spans]
    assert names.count("invoke_agent Novex") == 3
    assert "execute_tool repo__edit" in names and sum(n.startswith("chat") for n in names) == 2
    tool = next(s for s in spans if s.name == "execute_tool repo__edit")
    agent = next(s for s in spans if s.name == "invoke_agent Novex" and s.context.span_id == tool.parent.span_id)
    assert tool.attributes["gen_ai.tool.name"] == "repo__edit"
    assert tool.attributes["gen_ai.conversation.id"] == sid == agent.attributes["gen_ai.conversation.id"]
    assert tool.attributes["novex.tool.approval"] == "accept-edits"
    assert tool.end_time >= tool.start_time
    everything = json.dumps([dict(s.attributes) for s in spans])
    assert "secret new text" not in everything and "rename the value" not in everything


def test_a_failed_model_call_marks_its_span_as_an_error(tmp_path):
    class Broken:
        def respond(self, messages, tools, on_text=None):
            raise ConnectionError("down")

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    h, sid, _ = editing_harness(tmp_path, Broken())
    h.tracer = OtelTracer(provider)
    h.turn("local", sid, "hello", h.get("local", sid)["revision"], uuid4().hex)
    h.dispatch_one()
    chat = next(s for s in exporter.get_finished_spans() if s.name.startswith("chat"))
    assert chat.attributes["error.type"] == "ConnectionError" and not chat.status.is_ok
