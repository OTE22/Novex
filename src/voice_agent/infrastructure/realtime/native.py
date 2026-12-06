"""Optional native speech session with one server-controlled handoff to the headless agent."""
import asyncio
import base64
import hashlib
import json
from urllib.parse import urlencode

from websockets.asyncio.client import connect

from voice_agent.domain import Conflict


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
                        "instructions":"For each spoken turn, pass the user's instruction faithfully to ask_harness. Never invent an action or its result.",
                        "audio":{"input":{"format":fmt,"turn_detection":{"type":"server_vad","interrupt_response":True,
                                  "create_response":True}},"output":{"format":fmt}}}})

            async def upload():
                while True:
                    audio = await browser.receive_bytes()
                    if not audio or len(audio)>32000 or len(audio)%2:
                        raise ValueError("Invalid PCM frame.")
                    await send({"type":"input_audio_buffer.append","audio":base64.b64encode(audio).decode()})

            async def delegate(call):
                try:
                    text = json.loads(call["arguments"])["message"]
                    if not isinstance(text,str) or not 1 <= len(text) <= 2000:
                        raise ValueError("Invalid spoken instruction.")
                    observed = await asyncio.to_thread(harness.get,actor,sid)
                    key = "voice-" + hashlib.sha256(call["call_id"].encode()).hexdigest()
                    receipt = await asyncio.to_thread(harness.turn,actor,sid,text,observed["revision"],key)
                    turn = len([m for m in receipt["history"] if m["role"]=="user"])
                    async with asyncio.timeout(90):
                        while True:
                            current = await asyncio.to_thread(harness.get,actor,sid)
                            if sum(m["role"]=="user" for m in current["history"]) != turn:
                                return
                            if current["status"] in {"done","failed","cancelled","uncertain","awaiting_approval"}:
                                break
                            await asyncio.sleep(0.15)
                    answer = current["message"]
                    if current["status"]=="awaiting_approval":
                        answer="Review the proposed " + current["pending"]["tool"] + " action in your linked interface."
                except (Conflict, ValueError, KeyError, TimeoutError):
                    answer="The turn could not be completed. Check the linked session."
                await send({"type":"conversation.item.create","item":{"type":"function_call_output",
                            "call_id":call["call_id"],"output":json.dumps({"message":answer})}})
                await send({"type":"response.create","response":{"tool_choice":"none",
                            "instructions":"Speak the tool's message faithfully in the user's language."}})

            async def receive():
                pending = None
                active = None
                interrupted = set()
                try:
                    async for raw in upstream:
                        event=json.loads(raw)
                        kind=event.get("type")
                        if kind=="session.updated":
                            await browser.send_json({"kind":"ready"})
                        elif kind=="response.created":
                            active=event["response"]["id"]
                        elif kind=="input_audio_buffer.speech_started":
                            if active:
                                interrupted.add(active)
                            if pending:
                                pending.cancel()
                                await asyncio.gather(pending, return_exceptions=True)
                            await browser.send_json({"kind":"onset"})
                        elif kind=="response.output_audio.delta" and event["response_id"] not in interrupted:
                            await browser.send_json({"kind":"audio","data":event["delta"]})
                        elif kind=="response.done":
                            response=event["response"]
                            active=None
                            if response["id"] in interrupted or response["status"]!="completed":
                                interrupted.discard(response["id"])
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

            tasks=[asyncio.create_task(upload()),asyncio.create_task(receive())]
            try:
                done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
