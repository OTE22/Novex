"""Speech adapter wire tests with synthetic PCM and provider events."""
import asyncio
from contextlib import asynccontextmanager
import json

from voice_agent.infrastructure.stt import deepgram as speech


def test_stt_aggregates_final_segments_and_detects_barge_in(monkeypatch):
    events = [{"type":"SpeechStarted"},
              {"type":"Results","is_final":True,"speech_final":False,"channel":{"alternatives":[{"transcript":"check my"}]}},
              {"type":"Results","is_final":True,"speech_final":True,"channel":{"alternatives":[{"transcript":"calendar"}]}}]
    output = []

    class Capture:
        """Captures transcript and onset events addressed to the browser."""
        async def receive_bytes(self):
            await asyncio.Event().wait()
        async def send_json(self, item):
            output.append(item)

    class Upstream:
        """Supplies one synthetic provider utterance as streaming server messages."""
        async def __aiter__(self):
            for event in events:
                yield json.dumps(event)

    @asynccontextmanager
    async def connect(url, **kwargs):
        assert "vad_events=true" in url and "sample_rate=16000" in url
        yield Upstream()

    monkeypatch.setattr(speech, "connect", connect)
    asyncio.run(speech.DeepgramSTT({"Authorization":"Token test"},"fixture").transcribe(Capture(),"en",16000))
    assert output == [{"kind":"onset"},{"kind":"partial","text":"check my"},{"kind":"final","text":"check my calendar"}]
