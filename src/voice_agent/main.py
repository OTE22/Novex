"""ASGI factory for a configured API and dispatch worker."""
import os

from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def create_service(data=None, config=None):
    token = os.environ.get("VOICE_AGENT_TOKEN", "")
    harness = build_harness(data or os.environ.get("VOICE_AGENT_DATA", ".voice-agent"), config or os.environ.get("VOICE_AGENT_CONFIG"))
    return create_app(harness, {"local": token}, worker=os.environ.get("VOICE_AGENT_API_ONLY") != "1",
                      public_url=os.environ.get("VOICE_AGENT_PUBLIC_URL"), restrict_hosts=True)
