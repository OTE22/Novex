"""Build a model prompt from the bounded journal, actor memory and operator skills."""
import json

from voice_agent.application.ports.memory_store import MemoryStore
from .compaction import DEFAULT_CONTEXT_CHARACTERS, context_messages


def build_messages(state, owner, memory: MemoryStore, skills, agent_name, budget=DEFAULT_CONTEXT_CHARACTERS):
    messages = context_messages(state, budget)
    messages[0]["content"] = f"Your name is {agent_name}.\n" + messages[0]["content"]
    goal = state.get("goal")
    if goal and not goal["paused"]:
        messages.insert(1, {"role": "user", "content": "My ongoing goal: " + goal["text"]})
    if state.get("plan_mode"):
        messages[0]["content"] += ("\nPlan mode is on. You may use the read-only tools to inspect files and sources. "
                                   "Do not change anything. Finish with a concise, numbered implementation plan that "
                                   "names the files and commands involved, then ask the user to switch modes to run it.")
    notes = memory.notes(owner)
    if notes:
        messages.insert(1, {"role": "user", "content": "My saved preferences: " + json.dumps(notes)})
    if skills:
        messages[0]["content"] += skills.instructions()
    return messages
