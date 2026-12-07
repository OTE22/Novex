from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.domain.entities.voice_session import VoiceSession


def start_session(store: MessageBus, owner, timezone_name, key):
    return store.command(owner, None, key, ["start", timezone_name],
                         lambda previous: (VoiceSession(timezone_name).snapshot(), "started"))
