"""Build a model prompt from the bounded journal, actor memory and operator skills."""
import json

from voice_agent.application.ports.memory_store import MemoryStore
from .compaction import context_messages


def build_messages(state, owner, memory: MemoryStore, skills):
    messages = context_messages(state)
    notes = memory.notes(owner)
    if notes:
        messages.insert(1, {"role": "user", "content": "My saved preferences: " + json.dumps(notes)})
    if skills:
        messages[0]["content"] += skills.instructions()
    return messages
