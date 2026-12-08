"""Optional native speech session with one server-controlled handoff to the headless agent."""
import asyncio
import base64
import hashlib
import json
from urllib.parse import urlencode

from websockets.asyncio.client import connect

from voice_agent.domain import Conflict
from voice_agent.domain.value_objects.audio_frame import pcm_frame
from voice_agent.application.voice.audio_pipeline import stream_pair
from voice_agent.application.voice.interruption_manager import InterruptionManager
from voice_agent.infrastructure.audio.vad import speech_started


class RealtimeVoiceProvider:
    """Bridges native speech to durable harness turns and speaks their committed results."""

    def __init__(self, key, model):
        self.key = key
        self.model = model

    async def converse(self, browser, harness, actor, sid):
        endpoint = "wss://api.openai.com/v1/realtime?" + urlencode({"model":self.model})
        async with connect(endpoint, additional_headers={"Authorization":"Bearer " + self.key},
                           max_queue=8, open_timeout=10) as upstream:
            async def send(event):
                await upstream.send(json.dumps(event))

            fmt = {"type":"audio/pcm","rate":24000}
            function = {"type":"function","name":"ask_harness","description":"Submit the user's spoken instruction.",
                        "parameters":{"type":"object","properties":{"message":{"type":"string"}},
                                      "required":["message"],"additionalProperties":False}}
            await send({"type":"session.update","session":{"type":"realtime","tools":[function],"tool_choice":"required",
                        "instructions":f"Your name is {harness.name}. For each spoken turn, pass the user's instruction faithfully to ask_harness. Never invent an action or its result.",
                        "audio":{"input":{"format":fmt,"turn_detection":{"type":"server_vad","interrupt_response":True,
                                  "create_response":True}},"output":{"format":fmt}}}})

            async def upload():
                while True:
                    audio = pcm_frame(await browser.receive_bytes())
                    await send({"type":"input_audio_buffer.append","audio":base64.b64encode(audio).decode()})

            async def delegate(call):
                revision = 0
                try:
                    text = json.loads(call["arguments"])["message"]
                    if not isinstance(text,str) or not 1 <= len(text) <= 2000:
                        raise ValueError("Invalid spoken instruction.")
                    observed = await asyncio.to_thread(harness.get,actor,sid)
                    revision = observed["revision"]
                    key = "voice-" + hashlib.sha256(call["call_id"].encode()).hexdigest()
                    receipt = await asyncio.to_thread(harness.turn,actor,sid,text,observed["revision"],key)
                    revision = receipt["revision"]
                    turn = len([m for m in receipt["history"] if m["role"]=="user"])
                    async with asyncio.timeout(90):
                        while True:
                            current = await asyncio.to_thread(harness.get,actor,sid)
                            if sum(m["role"]=="user" for m in current["history"]) != turn:
                                return
                            if current["status"] in {"done","failed","cancelled","uncertain","ended","awaiting_approval"}:
                                break
                            await asyncio.sleep(0.15)
                    answer = current["message"]
                    if current["status"]=="awaiting_approval":
                        answer="Review the proposed " + current["pending"]["tool"] + " action in your linked interface."
                except (Conflict, ValueError, KeyError, TimeoutError):
                    answer="The turn could not be completed. Check the linked session."
                await send({"type":"conversation.item.create","item":{"type":"function_call_output",
                            "call_id":call["call_id"],"output":json.dumps({"message":answer})}})
                await send({"type":"response.create","response":{"tool_choice":"none", "metadata":{"revision":str(revision)},
                            "instructions":"Speak the tool's message faithfully in the user's language."}})

            async def receive():
                pending = None
                playback = InterruptionManager()
                revisions = {}
                try:
                    async for raw in upstream:
                        event=json.loads(raw)
                        kind=event.get("type")
                        if kind=="session.updated":
                            await browser.send_json({"kind":"ready"})
                        elif kind=="response.created":
                            response = event["response"]
                            playback.active = response["id"]
                            revision = (response.get("metadata") or {}).get("revision")
                            if isinstance(revision, str) and revision.isdecimal():
                                revisions[response["id"]] = int(revision)
                        elif speech_started(event):
                            playback.onset()
                            if pending:
                                pending.cancel()
                                await asyncio.gather(pending, return_exceptions=True)
                            await browser.send_json({"kind":"onset"})
                        elif kind == "response.output_audio.delta":
                            identifier = event["response_id"]
                            if identifier in revisions and identifier not in playback.interrupted:
                                await browser.send_json({"kind":"audio", "revision":revisions[identifier],
                                                         "data":event["delta"]})
                        elif kind=="response.done":
                            response=event["response"]
                            revisions.pop(response["id"], None)
                            if playback.finish(response["id"]) or response["status"]!="completed":
                                continue
                            calls=[i for i in response.get("output",[]) if i.get("type")=="function_call"]
                            if len(calls)==1 and calls[0]["name"]=="ask_harness":
                                if pending:
                                    await asyncio.gather(pending, return_exceptions=True)
                                pending=asyncio.create_task(delegate(calls[0]))
                        elif kind=="error":
                            raise RuntimeError("Realtime voice provider rejected the session.")
                finally:
                    if pending:
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)

            await stream_pair(upload, receive)
