"""Notification channel for durable journal changes."""
from typing import Protocol


class EventBus(Protocol):
    """Wakes live consumers after a committed session update."""

    async def publish(self, channel: str, message: str): ...


def session_channel(sid):
    return "voice-agent:events:" + sid


async def notify(bus: EventBus, sid):
    await bus.publish(session_channel(sid), "updated")
