"""Exercise native speech handoff without an external voice account."""
import asyncio
from contextlib import asynccontextmanager
import json

from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.realtime import native as realtime


def test_native_voice_handoff_uses_harness(tmp_path, monkeypatch):
    harness = build_harness(tmp_path)
    sid = harness.start("user","UTC","start")["id"]
    sent = []
    browser_events = []
    done = asyncio.Event()

    class Browser:
        """Holds the capture stream open and records control messages."""
        async def receive_bytes(self):
            await asyncio.Event().wait()
        async def send_json(self, event):
            browser_events.append(event)

    class Upstream:
        """Completes one native function call and waits for the harness result."""
        async def send(self, message):
            event = json.loads(message)
            sent.append(event)
            if event["type"] == "response.create":
                done.set()
        async def __aiter__(self):
            yield json.dumps({"type":"session.updated"})
            yield json.dumps({"type":"response.done","response":{"id":"r","status":"completed","output":[{
                "type":"function_call","name":"ask_harness","call_id":"c","arguments":json.dumps({"message":"hello"})}]}})
            await asyncio.wait_for(done.wait(),5)
            metadata = sent[-1]["response"]["metadata"]
            yield json.dumps({"type":"response.created","response":{"id":"speech","metadata":metadata}})
            yield json.dumps({"type":"response.output_audio.delta","response_id":"speech","delta":"AAA="})
            yield json.dumps({"type":"input_audio_buffer.speech_started"})
            yield json.dumps({"type":"response.output_audio.delta","response_id":"speech","delta":"stale"})

    @asynccontextmanager
    async def fake_connect(*args,**kwargs):
        yield Upstream()

    async def exercise():
        async def work():
            while not done.is_set():
                await asyncio.to_thread(harness.dispatch_one)
                await asyncio.sleep(0.02)
        worker = asyncio.create_task(work())
        try:
            await realtime.RealtimeVoiceProvider("fixture","fixture").converse(Browser(),harness,"user",sid)
        finally:
            worker.cancel()
            await asyncio.gather(worker,return_exceptions=True)

    monkeypatch.setattr(realtime,"connect",fake_connect)
    asyncio.run(exercise())
    assert browser_events == [{"kind":"ready"}, {"kind":"audio","revision":1,"data":"AAA="}, {"kind":"onset"}]
    assert sent[0]["session"]["tools"][0]["name"] == "ask_harness"
    assert "Your name is Novex." in sent[0]["session"]["instructions"]
    assert "Configure a language model" in sent[-2]["item"]["output"]
    assert harness.get("user",sid)["history"][0]["content"] == "hello"
