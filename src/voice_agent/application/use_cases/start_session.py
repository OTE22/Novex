from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.domain.entities.voice_session import VoiceSession


def start_session(store: MessageBus, owner, timezone_name, key, shared_path=None):
    """Create a session once per command key, optionally starting with an operator's default shared folder."""
    def create(previous):
        snapshot = VoiceSession(timezone_name).snapshot()
        if shared_path:
            snapshot["shared_path"] = shared_path
        return snapshot, "started"
    return store.command(owner, None, key, ["start", timezone_name], create)
