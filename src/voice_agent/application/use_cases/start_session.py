from voice_agent.domain.entities.voice_session import new_session


def start_session(store, owner, timezone_name, key):
    return store.command(owner, None, key, ["start", timezone_name],
                         lambda previous: (new_session(timezone_name), "started"))
