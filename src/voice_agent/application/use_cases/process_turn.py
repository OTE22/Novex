from hashlib import sha256

from voice_agent.application.artifacts import user_images
from voice_agent.application.ports.message_bus import MessageBus
from voice_agent.application.harness.permission_gate import check_revision
from voice_agent.application.harness.steering_queue import enqueue


IDLE = {"ready", "done", "failed", "cancelled"}


def process_turn(store: MessageBus, owner, sid, text, revision, key, adopt=None, remote=False, images=None):
    """Queue a request; an idle session with no grant first adopts the operator's default folder.

    adopt is (selection, note). A session whose grant was cleared with /repo --clear keeps none.
    remote marks a turn that arrived over the internet (public web origin, messaging, phone): no standing
    approval mode runs its actions without a person approving each one. images are attached pictures, stored
    with the turn and shown to the model for this request only."""
    records, attached = user_images(images, key)
    def apply(state):
        check_revision(state, revision)
        state["remote_turn"] = bool(remote)
        if adopt and state["status"] in IDLE and not state.get("shared_path") and not state.get("share_cleared"):
            state["shared_path"] = adopt[0]
            state["history"].append({"role": "assistant", "content": adopt[1]})
        state, kind = enqueue(state, text)
        if attached:
            state["turn_images"] = attached
            # History only grows, so the message index lets clients keep showing each picture under its message.
            message = len(state["history"]) - 1
            state["attached_images"] = [*state.get("attached_images", []), *({**image, "message": message}
                                                                              for image in attached)][-100:]
        return state, kind
    request = ["turn", sid, text, revision]
    if records:
        # A retry with the same command ID must carry the same pictures.
        request.append([sha256(encoded.encode()).hexdigest() for _, _, encoded in records])
    return store.command(owner, sid, key, request, apply, artifacts=records)
