"""Exercise real SCTP/DTLS negotiation and bidirectional PCM protocol traffic on loopback."""
import asyncio
import json
import pytest

from voice_agent.infrastructure.webrtc.peer import PeerService


def test_peer_pcm_round_trip():
    rtc = pytest.importorskip("aiortc")
    async def exercise():
        service = PeerService()
        browser = rtc.RTCPeerConnection(rtc.RTCConfiguration(iceServers=[]))
        channel = browser.createDataChannel("voice")
        answer = asyncio.get_running_loop().create_future()
        @channel.on("message")
        def receive(message):
            if not answer.done():
                answer.set_result(json.loads(message))
        @channel.on("open")
        def send():
            channel.send(bytes(320))
        async def consume(audio):
            data = await audio.receive_bytes()
            await audio.send_json({"samples": len(data)//2})
            await asyncio.Event().wait()
        try:
            async with asyncio.timeout(15):
                await browser.setLocalDescription(await browser.createOffer())
                reply = await service.answer(browser.localDescription.sdp, consume)
                await browser.setRemoteDescription(rtc.RTCSessionDescription(**reply))
                assert await answer == {"samples":160}
        finally:
            await service.close()
            await browser.close()
        assert not service.peers
    asyncio.run(exercise())
