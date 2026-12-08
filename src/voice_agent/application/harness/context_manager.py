"""Build a model prompt from the bounded journal, actor memory and operator skills."""
import json

from voice_agent.application.ports.memory_store import MemoryStore
from .compaction import context_messages


def build_messages(state, owner, memory: MemoryStore, skills, agent_name):
    messages = context_messages(state)
    messages[0]["content"] = f"Your name is {agent_name}.\n" + messages[0]["content"]
    goal = state.get("goal")
    if goal and not goal["paused"]:
        messages.insert(1, {"role": "user", "content": "My ongoing goal: " + goal["text"]})
    if state.get("plan_mode"):
        messages[0]["content"] += "\nPlan the requested work. Describe the steps without executing them."
    notes = memory.notes(owner)
    if notes:
        messages.insert(1, {"role": "user", "content": "My saved preferences: " + json.dumps(notes)})
    if skills:
        messages[0]["content"] += skills.instructions()
    return messages
