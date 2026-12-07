"""Authenticated WebRTC data-channel transport for the browser PCM protocol."""
import asyncio
import json
import logging

from fastapi import HTTPException

from voice_agent.infrastructure.audio.audio_buffer import AudioBuffer


class PeerAudio(AudioBuffer):
    """Receives bounded PCM messages and sends transcript or playback events over SCTP."""

    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    async def send_json(self, message):
        if self.channel.bufferedAmount > 65536:
            raise ValueError("Voice playback fell behind.")
        self.channel.send(json.dumps(message))


class PeerService:
    """Owns authenticated peer connections, negotiation deadlines and provider task cleanup."""

    def __init__(self):
        self.peers = {}

    async def close(self):
        for peer in list(self.peers):
            await self.release(peer)

    async def release(self, peer):
        if peer not in self.peers:
            return
        task = self.peers.pop(peer)
        if task and task != asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await peer.close()

    async def answer(self, offer, converse):
        from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

        media = [line for line in offer.splitlines() if line.startswith("m=")]
        if len(media) != 1 or not media[0].startswith("m=application "):
            raise ValueError("Offer must contain a single data connection.")
        if len(self.peers) >= 32:
            raise HTTPException(503, "Voice peer capacity reached.")
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.peers[peer] = None
        opened = asyncio.Event()
        try:
            @peer.on("datachannel")
            def on_channel(channel):
                if channel.label != "voice" or opened.is_set():
                    channel.close()
                    return
                opened.set()
                transport = PeerAudio(channel)

                @channel.on("message")
                def on_message(data):
                    try:
                        transport.push(data)
                    except (ValueError, asyncio.QueueFull):
                        channel.close()

                @channel.on("close")
                def on_close():
                    asyncio.create_task(self.release(peer))

                async def run():
                    try:
                        async with asyncio.timeout(1800):
                            await converse(transport)
                    except Exception as exc:
                        logging.getLogger(__name__).warning("Voice peer stopped (%s)", type(exc).__name__)
                    finally:
                        await self.release(peer)

                self.peers[peer] = asyncio.create_task(run())

            @peer.on("connectionstatechange")
            async def on_state():
                if peer.connectionState in {"failed", "closed"}:
                    await self.release(peer)

            async with asyncio.timeout(12):
                await peer.setRemoteDescription(RTCSessionDescription(sdp=offer, type="offer"))
                await peer.setLocalDescription(await peer.createAnswer())
            # An abandoned offer must expire even if no client completes DTLS.
            loop = asyncio.get_running_loop()
            def expire():
                if not opened.is_set() and peer in self.peers:
                    asyncio.create_task(self.release(peer))
            loop.call_later(20, expire)
            return {"sdp": peer.localDescription.sdp, "type": "answer"}
        except BaseException:
            await self.release(peer)
            raise
