"""ASGI factory for a configured API and dispatch worker."""
import os

from voice_agent.bootstrap import build_harness
from voice_agent.home import novex_home, service_environment
from voice_agent.presentation.api import create_app


def create_service(data=None, config=None):
    env = service_environment(novex_home())
    for key, value in env.items():
        os.environ.setdefault(key, value)
    token = os.environ.get("VOICE_AGENT_TOKEN", "")
    harness = build_harness(data or env["VOICE_AGENT_DATA"], config or env.get("VOICE_AGENT_CONFIG"))
    if env.get("NOVEX_FEEDBACK_URL"):
        from voice_agent.infrastructure.feedback import FeedbackClient
        upload = env.get("NOVEX_FEEDBACK_TOKEN", "")
        if upload in {token, env.get("VOICE_AGENT_VIEWER_TOKEN")}:
            raise ValueError("Use a distinct, installation-specific feedback credential.")
        harness.store.feedback = FeedbackClient(harness.store, env["NOVEX_FEEDBACK_URL"], upload)
    return create_app(harness, {"local": token}, worker=os.environ.get("VOICE_AGENT_API_ONLY") != "1",
                      public_url=os.environ.get("VOICE_AGENT_PUBLIC_URL"), restrict_hosts=True)
