"""Bind approved compilation to exactly one current provider and one private project."""
from voice_agent.application.knowledge.manager import KnowledgeManager
from voice_agent.domain.knowledge.models import Extraction, digest
from voice_agent.home import project_home
from voice_agent.infrastructure.llm.chat import ChatModel
from .adapters import ApprovedSources, protect
from .jobs import KnowledgeJobStore
from .repository import MarkdownKnowledgeRepository, atomic, exclusive, safe


def build_knowledge(harness, config, home):
    def storage(selection):
        if not selection or selection["kind"] != "folder":
            raise ValueError("Select a project folder with /repo first.")
        root = project_home(selection["path"], home)
        return root.name, MarkdownKnowledgeRepository(root / "knowledge")

    def provider():
        providers = getattr(harness.model, "providers", ())
        if not providers:
            raise ValueError("Select a model with /models before importing.")
        primary = providers[0]
        endpoint = primary.config.url
        options = {"temperature": 0, "max_tokens": 1536} if primary.selector.startswith("ollama/") else {}
        if primary.selector.split("/")[0] in {"openai", "ollama", "vllm", "sglang"}:
            options["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "knowledge", "schema": Extraction.model_json_schema(), "strict": True}}
        bound = primary.config.model_copy(update={"options": options, "timeout_seconds": config.timeout})
        return (dict(model=primary.selector, endpoint=endpoint, fingerprint=primary.origin),
                ChatModel(bound, primary.selector, primary.headers))

    def share(files, page):
        folder = safe(home, "wiki")
        name = "reviewed-" + digest(page.id + page.body)[:20] + ".md"
        with exclusive(folder):
            path = safe(folder, name)
            if path.exists():
                raise ValueError("Already shared.")
            atomic(path, protect("# " + page.title + "\n\n" + page.body))
        return dict(page="@global/" + name, saved=True)

    jobs = KnowledgeJobStore(harness.store, lambda: harness.exporter)
    return KnowledgeManager(config, jobs, storage, ApprovedSources, provider,
                            lambda selection: harness.chat_files(None, selection), protect, share)
