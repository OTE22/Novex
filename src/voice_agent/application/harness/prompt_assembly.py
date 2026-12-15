"""Assemble the messages for one model call: the context, the shared folder's rules and the tool guidance.

Split out of the agent loop so the loop only decides *what happens next*; this module decides *what the model
is told*. It is called once per model call and re-reads project instructions every time, so they survive
compaction and /reset."""
from voice_agent.application.harness import learning
from voice_agent.application.harness.context_manager import build_messages
from voice_agent.application.harness.retrieval import add_guidance, objective

TEST_CHANGES = (
    "\nTest what you change. After editing files, and before your final answer, check the change with "
    "repo__verify: first the tests closest to the change (pass a command that runs only the affected test file "
    "or test), then the full configured check. If no test covers the changed code and the project already has "
    "tests nearby, add one in the same style; do not add tests to a project that has none. If a check fails, "
    "fix the cause and check again. Report what passed, what failed and anything you could not check.")


def assemble(self, owner, state, tools, every, budget, schema_chars):
    """(messages, wiki) for the next model call of this session; ``self`` is the AgentHarness."""
    messages = build_messages(state, owner, self.store, self._skills_view(owner, state), self.name,
                              max(budget // 3, budget - schema_chars))
    wiki = None
    if self.chat_files and owner == "local":
        selection = state.get("shared_path")
        if selection and any(t.identity.startswith("wiki-v2:") for t in tools.values()):
            wiki = self.chat_files(None, selection).wiki
        if selection and getattr(self.chat_files, "editing", False):
            messages[0]["content"] += (f"\nThe user shared a {selection['kind']} on their computer. "
                "Use the repo tools with relative paths, starting at '.'. Read files before changing them. "
                "repo__write, repo__edit and repo__shell change the user's real files. Depending on the "
                f"permission mode ({state.get('approval_mode', 'manual')}) the user may review each one, "
                "so propose focused changes and verify them. Worker tools use a separate sandbox.")
            if self._tests_changes(every):
                messages[0]["content"] += TEST_CHANGES
        elif selection:
            messages[0]["content"] += (f"\nThe user shared a {selection['kind']} for reading. "
                "Use the available repo tools with relative paths, starting at '.'. Worker tools use a separate sandbox.")
        else:
            messages[0]["content"] += "\nFor code on the user's computer, ask them to type /repo followed by an absolute file or folder path."
        read = getattr(self.chat_files, "instructions", None)
        for name, text in (read(selection) if read and selection else []):
            # Re-read before every call, so project rules survive compaction.
            messages[0]["content"] += (f"\n\nProject instructions from {name} in the shared folder. Follow "
                f"them for work in this project unless the user says otherwise:\n{text}")
    add_guidance(state, messages, tools, wiki)
    messages[0]["content"] += learning.guidance(self.store, owner, state)
    if (self.knowledge and owner == "local" and not state.get("remote_turn")
            and (state.get("shared_path") or {}).get("kind") == "folder"):
        try:
            self.knowledge.guide(state, messages, objective(state), budget // 5)
        except (ValueError, OSError, KeyError, IndexError):
            state["retrieval"]["compiled_error"] = 1
    if "delegate_research" in tools and "repo__edit" in tools:
        messages[0]["content"] += (
            "\nFor delegated changes, use one delegate_research call with an object per helper. "
            "Give each helper its own paths array and explicitly ask it to call propose_edit or "
            "propose_create. Without paths a helper cannot submit a fix. For research, comparisons "
            "or explanations, omit paths entirely and keep the task read-only.")
    if "browser__browser_take_screenshot" in tools:
        messages[0]["content"] += (
            "\nWhen testing a web page end to end, take a screenshot of the resulting page as evidence "
            "before your verdict. Use browser__browser_take_screenshot without a filename to view it.")
    return messages, wiki
