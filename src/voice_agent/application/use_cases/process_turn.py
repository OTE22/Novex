from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.steering_queue import enqueue


def process_turn(store: MessageBus, owner, sid, text, revision, key):
    def apply(state):
        check_revision(state, revision)
        return enqueue(state, text)
    return store.command(owner, sid, key, ["turn", sid, text, revision], apply)
