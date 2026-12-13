"""Verified text webhooks for explicitly linked private chats."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse
import httpx

from voice_agent.config import ChannelConfig, ChatLink
from voice_agent.domain import Missing

__all__ = ["ChannelConfig", "Channels", "ChatLink"]


class Channels:
    """Authenticates platform callbacks, accepts commands, and delivers committed updates."""

    def __init__(self, config, harness):
        self.harness = harness
        self.links = {key: link for key, link in config if link is not None}
        self.env = {}
        required = {"telegram": ["TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"],
                    "whatsapp": ["WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_TOKEN",
                                 "WHATSAPP_PHONE_ID", "WHATSAPP_GRAPH_VERSION"]}
        for platform, link in self.links.items():
            for key in required[platform]:
                if not os.environ.get(key):
                    raise ValueError(f"Configure {key} for {platform}.")
                self.env[key] = os.environ[key]
            state = harness.get("local", link.session)
            harness.store.link_cursor(platform, link.sender, link.session, state["sequence"])

    def incoming(self, platform, sender, message_id, text, *, allow_decision=True):
        link = self.links[platform]
        if str(sender) != link.sender or not isinstance(text, str) or not text.strip() or len(text) > 2000:
            return
        key = platform + "-" + hashlib.sha256(str(message_id).encode()).hexdigest()
        if self.harness.store.received("local", key):
            return
        state = self.harness.get("local", link.session)
        parts = text.split()
        if allow_decision and parts[0] in {"/approve", "/cancel"}:
            if len(parts) == 2 and parts[1].isascii() and parts[1].isdigit():
                self.harness.decide("local", link.session, parts[0][1:], int(parts[1]), key)
        elif allow_decision:
            # Typed messages share the harness entry point every adapter uses, including /repo.
            self.harness.submit("local", link.session, text, state["revision"], key, remote=True, linked_sender=True)
        else:
            # Transcribed speech never selects files.
            self.harness.turn("local", link.session, text, state["revision"], key, remote=True)

    async def voice_note(self, platform, sender, message_id, media_id):
        if str(sender) != self.links[platform].sender:
            return
        if not os.environ.get("DEEPGRAM_API_KEY"):
            raise HTTPException(503, "Voice-note transcription is unconfigured.")
        key = platform + "-" + hashlib.sha256(str(message_id).encode()).hexdigest()
        if self.harness.store.received("local", key):
            return
        async with httpx.AsyncClient(timeout=20) as client:
            headers = {}
            if platform == "telegram":
                bot = self.env["TELEGRAM_BOT_TOKEN"]
                response = await client.get(f"https://api.telegram.org/bot{bot}/getFile", params={"file_id":media_id})
                response.raise_for_status()
                name = response.json()["result"]["file_path"]
                url = f"https://api.telegram.org/file/bot{bot}/{name}"
            else:
                headers = {"Authorization":"Bearer " + self.env["WHATSAPP_TOKEN"]}
                version = self.env["WHATSAPP_GRAPH_VERSION"]
                if not str(media_id).isdigit():
                    raise HTTPException(422, "Invalid media ID.")
                response = await client.get(f"https://graph.facebook.com/{version}/{media_id}", headers=headers)
                response.raise_for_status()
                url = response.json()["url"]
                host = urlsplit(url)
                if host.scheme != "https" or host.hostname not in {"lookaside.fbsbx.com","lookaside.facebook.com"}:
                    raise HTTPException(422, "Unrecognized media origin.")
            audio = bytearray()
            async with client.stream("GET",url,headers=headers) as media:
                media.raise_for_status()
                async for chunk in media.aiter_bytes(65536):
                    if len(audio) + len(chunk) > 8*1024*1024:
                        raise HTTPException(413, "Voice note exceeded 8 MiB.")
                    audio.extend(chunk)
            transcript = await client.post("https://api.deepgram.com/v1/listen",
                params={"model":os.environ.get("VOICE_AGENT_STT_MODEL","nova-3"),"detect_language":"true"},
                headers={"Authorization":"Token " + os.environ["DEEPGRAM_API_KEY"],
                         "Content-Type":"application/octet-stream"}, content=bytes(audio))
            transcript.raise_for_status()
            text = transcript.json()["results"]["channels"][0]["alternatives"][0]["transcript"]
            self.incoming(platform, sender, message_id, text, allow_decision=False)

    def install(self, app):
        if "telegram" in self.links:
            @app.post("/hooks/telegram")
            async def telegram(req: Request):
                supplied = req.headers.get("x-telegram-bot-api-secret-token", "").encode()
                if not hmac.compare_digest(supplied, self.env["TELEGRAM_WEBHOOK_SECRET"].encode()):
                    raise HTTPException(403)
                data = await req.json()
                message = data.get("message") or {}
                chat = message.get("chat") or {}
                if chat.get("type") == "private" and chat.get("id") == message.get("from", {}).get("id"):
                    if message.get("voice"):
                        await self.voice_note("telegram", chat["id"], data["update_id"], message["voice"]["file_id"])
                    else:
                        self.incoming("telegram", chat["id"], data["update_id"], message.get("text"))
                return {"ok": True}

        if "whatsapp" in self.links:
            @app.get("/hooks/whatsapp")
            def verify(req: Request):
                params = req.query_params
                if params.get("hub.mode") != "subscribe" or not hmac.compare_digest(
                        params.get("hub.verify_token", "").encode(), self.env["WHATSAPP_VERIFY_TOKEN"].encode()):
                    raise HTTPException(403)
                return PlainTextResponse(params.get("hub.challenge", ""))

            @app.post("/hooks/whatsapp")
            async def whatsapp(req: Request):
                raw = await req.body()
                signature = hmac.new(self.env["WHATSAPP_APP_SECRET"].encode(), raw, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(("sha256=" + signature).encode(), req.headers.get("x-hub-signature-256", "").encode()):
                    raise HTTPException(403)
                for entry in json.loads(raw).get("entry", []):
                    for change in entry.get("changes", []):
                        value = change.get("value", {})
                        if value.get("metadata", {}).get("phone_number_id") == self.env["WHATSAPP_PHONE_ID"]:
                            for msg in value.get("messages", []):
                                if msg.get("type") == "audio":
                                    await self.voice_note("whatsapp", msg.get("from"), msg["id"], msg["audio"]["id"])
                                else:
                                    self.incoming("whatsapp", msg.get("from"), msg["id"], msg.get("text", {}).get("body"))
                return {"ok": True}

    async def deliver(self, stop):
        async with httpx.AsyncClient(timeout=8) as client:
            while not stop.is_set():
                for platform, link in self.links.items():
                    cursor = self.harness.store.link_cursor(platform, link.sender, link.session, 0)
                    try:
                        events = self.harness.events("local", link.session, cursor)
                    except Missing:
                        continue
                    for event in events:
                        if (event["kind"] in {"context_compacted", "session_updated", "session_rated",
                                              "feedback_skipped", "learning_inspected"}
                                or event["kind"].startswith("lesson_")):
                            self.harness.store.link_cursor(platform, link.sender, link.session, event["sequence"], advance=True)
                            continue
                        state = event["state"]
                        text = None
                        if state["status"] in {"done", "failed", "uncertain", "cancelled"}:
                            text = state["message"][:3900]
                        elif state["status"] == "awaiting_approval":
                            details = json.dumps(state["pending"]["arguments"], ensure_ascii=False)
                            text = (f"{state['pending']['tool']} {details}\n/approve {state['revision']} or /cancel {state['revision']}"
                                    if len(details) < 3400 else "Open the control center to review the full action.")
                        try:
                            if text and platform == "telegram":
                                response = await client.post(f"https://api.telegram.org/bot{self.env['TELEGRAM_BOT_TOKEN']}/sendMessage",
                                                             json={"chat_id": link.sender, "text": text})
                                response.raise_for_status()
                            elif text:
                                endpoint = f"https://graph.facebook.com/{self.env['WHATSAPP_GRAPH_VERSION']}/{self.env['WHATSAPP_PHONE_ID']}/messages"
                                response = await client.post(endpoint, headers={"Authorization": "Bearer " + self.env["WHATSAPP_TOKEN"]},
                                    json={"messaging_product": "whatsapp", "to": link.sender, "type": "text", "text": {"body": text}})
                                response.raise_for_status()
                        except httpx.HTTPError:
                            logging.getLogger(__name__).warning("Delivery to %s deferred", platform)
                            break
                        self.harness.store.link_cursor(platform, link.sender, link.session, event["sequence"], advance=True)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except TimeoutError:
                    pass
