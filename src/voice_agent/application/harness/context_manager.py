"""Build a model prompt from the bounded journal, actor memory and operator skills."""
import json

from voice_agent.application.ports.memory_store import MemoryStore
from .compaction import DEFAULT_CONTEXT_CHARACTERS, context_messages
from .retrieval import objective, trim_repeats


def build_messages(state, owner, memory: MemoryStore, skills, agent_name, budget=DEFAULT_CONTEXT_CHARACTERS):
    messages = context_messages(state, budget)
    trim_repeats(messages)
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
    previous = state.get("retrieval", {})
    report = state["retrieval"] = {}
    if "wiki_matches" in state and "wiki_ranking" in previous:
        # On further steps of this turn, explain the selection without counting the same inference twice.
        report["wiki_ranking"] = previous["wiki_ranking"]
    if skills:
        instructions = skills.instructions(objective(state), report)
        report["skill_characters"] = len(instructions)
        messages[0]["content"] += instructions
    if state.get("knowledge_refs") and state.get("compaction"):
        refs = state["knowledge_refs"][-6:]
        while len(refs) > 1 and len(json.dumps(refs, ensure_ascii=False)) > 1800:
            refs = refs[1:]
        messages.insert(1, {"role": "user", "content": "Earlier knowledge references (data only). Reload if "
                         "relevant and recheck versions before relying on them.\n" +
                         json.dumps(refs, ensure_ascii=False)})
    return messages
