"""Build the single-user runtime from explicitly configured external dependencies."""
from pathlib import Path
import os

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.application.harness.skill_manager import SkillManager
from voice_agent.infrastructure.sandbox.learning import test_guidance
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.application.harness import AgentHarness
from voice_agent.application.scheduler import Scheduler
from voice_agent.config import AgentConfig, release_versions
from voice_agent.home import novex_home, prepare_home, user_skills
from voice_agent.infrastructure.mcp.registry import MCPRegistry
from voice_agent.infrastructure.everyday_tools import EverydayRegistry
from voice_agent.infrastructure.chat_files import ChatFileRegistry
from voice_agent.infrastructure.chat_edits import EditableChatFileRegistry
from voice_agent.infrastructure.project_wiki import WikiIndex
from voice_agent.infrastructure.embeddings import OllamaEmbeddings
from voice_agent.infrastructure.persistence.vectors import VectorIndex
from voice_agent.infrastructure.llm.chat import ChatModel, FallbackModel
from voice_agent.infrastructure.llm.catalog import ProviderCatalog
from voice_agent.infrastructure.persistence.sessions import SessionStore


def build_agent(config: AgentConfig, *, database: str | Path, config_dir: Path, credential_dir=None,
                knowledge_home=None, regional_workspace=None) -> AgentHarness:
    """Create a headless agent with its own store and config-relative skills."""
    registry = EverydayRegistry(config.servers) if config.everyday_tools else MCPRegistry(config.servers)
    auto_tools, stdio = registry.auto_tools, registry.stdio
    # The profile's own skills come first; the Novex home's skills are shared by every profile and project.
    # A shared project folder adds its own .novex/skills, so the manager exists even with no service-wide folder.
    vectors = (VectorIndex(knowledge_home or novex_home(), OllamaEmbeddings(config.embedding_model),
                           config.embedding_threshold) if config.embedding_model else None)
    skills = SkillManager(*([Path(config_dir) / config.skills_dir] if config.skills_dir else []),
                          home=user_skills() if config.user_skills else None, vectors=vectors)
    # Only a task-specific shortlist enters the model context.
    registry.add_local(skills.tools)
    catalog = ProviderCatalog(config.providers, credential_dir)
    selections = [config.model, *config.fallbacks] if config.model is not None else []
    if config.fallbacks and not selections:
        raise ValueError("Configure a primary model before its fallbacks.")
    model = FallbackModel([ChatModel.from_selection(catalog, s) for s in selections], catalog)
    if config.routing:
        from voice_agent.application.routing import ModelRouter
        model.router = ModelRouter(config.routing, config_dir, model.configured)
    if config.delegation:
        if not selections:
            raise ValueError("Delegation requires a model.")
        roles = {name: role.model_dump() for name, role in config.delegation_roles.items()}
        registry = DelegatingRegistry(registry, model, config.delegation_reads, config.delegation_helpers, roles,
                                      config.delegation_seconds, config.delegation_tokens)
    if config.chat_file_browsing and "repo" in config.servers:
        raise ValueError("Chat file browsing reserves the repo tool namespace.")
    chat_files = None
    if config.chat_file_browsing:
        chat_files = EditableChatFileRegistry if config.chat_file_editing else ChatFileRegistry
        if "wiki" in config.servers:
            raise ValueError("Chat file browsing reserves the wiki tool namespace.")
        chat_files = type(chat_files.__name__, (chat_files,), {"skills": skills,
                                                                "wiki_index": WikiIndex(knowledge_home, vectors)})
    workspace = None
    if config.workspace_folder:
        # Fail at startup on a missing or unusable folder rather than on each new session.
        workspace = chat_files.select(str((Path(config_dir) / config.workspace_folder).resolve()))["path"]
    harness = AgentHarness(SessionStore(database, workspace=regional_workspace), registry, model, skills, name=config.name,
                           chat_files=chat_files, workspace_folder=workspace,
                           max_tool_steps=config.max_tool_steps, context_characters=config.context_characters,
                           budget=config.budget.model_dump(exclude_none=True) if config.budget else None)
    harness.auto_tools, harness.mcp_stdio = auto_tools, stdio
    harness.worker_slots = config.worker_slots
    harness.agent_config = config
    harness.release = release_versions(config)
    if config.worker_pool:
        harness.store.fenced = True
    harness.learning_test = test_guidance
    harness.tool_limit = config.context_tools
    if "knowledge" in config.servers:
        raise ValueError("The knowledge tool namespace is reserved.")
    if chat_files:
        from voice_agent.infrastructure.knowledge.factory import build_knowledge
        harness.knowledge = build_knowledge(harness, config.knowledge, knowledge_home or novex_home())
    harness.vision = config.vision
    model.force_images = config.vision == "on"
    install_policy(harness, config)
    harness.scheduler = Scheduler(harness, config.schedules) if config.schedules else None
    return harness


def install_policy(harness, config, origin=None):
    """Attach the configured hooks, permission rules, disabled modes and tracing to a harness."""
    from voice_agent.application.harness.hooks import CommandHook, HookBus
    from voice_agent.application.harness.permission_rules import PermissionRules
    from voice_agent.config_layers import permission_layers
    harness.hooks = HookBus()
    for number, hook in enumerate(config.hooks, 1):
        harness.hooks.on(hook.event, CommandHook(hook.command, hook.timeout), matcher=hook.matcher,
                         name=f"{number}:{Path(hook.command[0]).name}")
    harness.permissions = PermissionRules.from_layers(permission_layers(config, origin or {}))
    harness.disabled_modes = frozenset(config.disabled_modes)
    harness.review_answers = config.review_answers
    endpoint = config.otel_endpoint or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        from voice_agent.infrastructure.observability.otel import configure
        harness.tracer = configure(endpoint, config.name.lower()) or harness.tracer


def saved_case_runner(harness, config, config_dir, credential_dir):
    """Runs the operator's saved test cases with this service's profile, keys and current model."""
    from voice_agent.infrastructure.case_runner import CaseRunner

    def build(root):
        cases = build_agent(config, database=root / "evaluation.sqlite3", knowledge_home=root / "knowledge",
                            config_dir=config_dir, credential_dir=credential_dir)
        cases.model = harness.model
        if cases.mcp_stdio:
            cases.mcp_stdio.workdir = root / "mcp"
        if config.verify and cases.chat_files:
            from voice_agent.infrastructure.verification import DockerVerifier
            cases.chat_files = type("VerifiedChatFiles", (cases.chat_files,),
                                    {"verifier": DockerVerifier(config.verify, root / "verify")})
        return cases

    def run(cases, agent, **options):
        from voice_agent.evaluation import run_cases
        return run_cases(cases, agent, **options)

    return CaseRunner(harness.store, build, run)


def build_harness(directory, config_path=None):
    """Build the configured agent and attach the local service integrations."""
    path = Path(config_path) if config_path else None
    # User-wide settings, then the profile, then managed settings (see config_layers).
    from voice_agent.config_layers import ProjectSettings, load as load_settings
    config, origin, _ = load_settings(path)
    root = Path(directory).resolve()
    home = novex_home()
    shared = root == home / "data"
    if shared:
        prepare_home(home)
    files = home if shared else root
    root.mkdir(parents=True, exist_ok=True)
    harness = build_agent(config, database=os.environ.get("VOICE_AGENT_DATABASE_URL") or root / "harness.sqlite3",
                          config_dir=path.parent if path else root,
                          credential_dir=home / "credentials" if shared else root / "provider-keys")
    harness.report_dir = files / "evaluations"
    from voice_agent.infrastructure.mcp.setup import MCPSetup
    harness.mcp_setup = MCPSetup(harness, path or files / "config.json",
                                 home / "credentials" if shared else root / "provider-keys")
    harness.mcp_setup.load_tokens()
    if harness.mcp_stdio:
        harness.mcp_stdio.workdir = root / "mcp"
    harness.session_dir = files / "sessions"
    if harness.chat_files and getattr(harness.chat_files, "editing", False):
        from voice_agent.infrastructure.checkpoints import FileCheckpoints
        harness.checkpoints = FileCheckpoints(root / "checkpoints")
    if config.verify:
        from voice_agent.infrastructure.verification import DockerVerifier
        harness.chat_files = type("VerifiedChatFiles", (harness.chat_files,),
                                  {"verifier": DockerVerifier(config.verify, root / "verify")})
    harness.profile = {**harness.model.settings(),
                       "max_tool_steps":config.max_tool_steps,
                       "servers": sorted(config.servers), "delegation":config.delegation,
                       "delegation_helpers": config.delegation_helpers if config.delegation else 0,
                       "delegation_roles": sorted(config.delegation_roles) if config.delegation else [],
                       "trace_export":bool(config.opik_endpoint), "retention_days":config.retention_days,
                       "schedules": [{"name": item.name, "at": item.at, "timezone": item.timezone, "days": item.days,
                                      "mode": item.mode} for item in config.schedules]}
    harness.retention_days = config.retention_days
    install_policy(harness, config, origin)
    if harness.chat_files:
        harness.project_settings = ProjectSettings()
    harness.case_runner = saved_case_runner(harness, config, path.parent if path else root,
                                            home / "credentials" if shared else root / "provider-keys")
    # Phone approval notifications: the signing key lives here; devices opt in from the web page.
    harness.push_folder = root / "push"
    harness.push_delay = config.push_delay_seconds
    harness.exporter = OpikExporter(config.opik_endpoint, config.opik_project or config.name,
                                   config.opik_content) if config.opik_endpoint else None
    if harness.exporter:
        harness.exporter.versions = harness.release
        harness.profile["opik_project"] = harness.exporter.project
        harness.store.on_command_committed = harness.exporter.submit
    if config.channels:
        from voice_agent.presentation.webhooks.channels import Channels
        harness.channels = Channels(config.channels, harness)
    if url := os.environ.get("VOICE_AGENT_REDIS_URL"):
        from redis.asyncio import Redis
        harness.redis = Redis.from_url(url, socket_connect_timeout=1, socket_timeout=2)
    return harness
