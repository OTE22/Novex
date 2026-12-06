"""Signed TwiML speech callbacks for an explicitly linked call and session."""
import asyncio
import os
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import Response
from voice_agent.config import validate_endpoint


def install_telephony(app, harness):
    url = os.environ.get("VOICE_AGENT_TWILIO_URL")
    if not url:
        return
    from twilio.request_validator import RequestValidator
    from twilio.twiml.voice_response import VoiceResponse

    validate_endpoint(url)
    if not url.startswith("https://") or urlsplit(url).path != "/webhooks/twilio/voice":
        raise ValueError("Configure the exact public HTTPS Twilio voice callback URL.")
    validator = RequestValidator(os.environ["TWILIO_AUTH_TOKEN"])
    call = os.environ["VOICE_AGENT_TWILIO_CALL_SID"]
    sid = os.environ["VOICE_AGENT_TWILIO_SESSION"]
    harness.get("local", sid)

    @app.post("/webhooks/twilio/voice")
    async def handle(request: Request):
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Expected a form callback.")
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > 16384:
                raise HTTPException(413, "Callback too large.")
        from urllib.parse import parse_qsl
        from starlette.datastructures import FormData
        form = FormData(parse_qsl(chunks.decode(), keep_blank_values=True, max_num_fields=80))
        query = request.url.query
        signed_url = url + ("?" + query if query else "")
        signature = request.headers.get("x-twilio-signature", "")
        if not signature or not validator.validate(signed_url, form, signature) or form.get("CallSid") != call:
            raise HTTPException(403, "Unrecognized call.")
        state = await asyncio.to_thread(harness.get, "local", sid)
        response = VoiceResponse()
        if state["status"] == "ended":
            response.hangup()
        else:
            cmd = request.query_params.get("turn")
            if cmd and form.get("SpeechResult"):
                revision = int(request.query_params["revision"])
                await asyncio.to_thread(harness.turn, "local", sid, form["SpeechResult"], revision, "call-" + cmd)
                response.pause(length=1)
                response.redirect(url + "?poll=1")
            elif query == "poll=1" and state["status"] in {"queued", "approved", "executing"}:
                response.pause(length=2)
                response.redirect(url + "?poll=1")
            else:
                if query == "poll=1":
                    response.say(state["message"][:1800])
                action = url + "?" + urlencode({"turn": uuid4().hex, "revision": state["revision"]})
                response.gather(input="speech", action=action, speech_timeout="auto").say("What would you like to do?")
        return Response(str(response), media_type="application/xml")
