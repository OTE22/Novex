"""Build the single-user runtime from explicitly configured external dependencies."""
from pathlib import Path
import os

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.application.harness.skill_manager import SkillManager
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.application.harness import AgentHarness
from voice_agent.config import AgentConfig
from voice_agent.infrastructure.mcp.registry import MCPRegistry
from voice_agent.infrastructure.llm.chat import ChatModel, FallbackModel
from voice_agent.infrastructure.persistence.sessions import SessionStore


def build_agent(config: AgentConfig, *, database: str | Path, config_dir: Path) -> AgentHarness:
    """Create a headless agent with its own store and config-relative skills."""
    registry = MCPRegistry(config.servers)
    model = ChatModel(config.model) if config.model else None
    if config.fallbacks:
        if model is None:
            raise ValueError("Configure a primary model before its fallbacks.")
        model = FallbackModel([model, *(ChatModel(c) for c in config.fallbacks)])
    if config.delegation:
        if model is None:
            raise ValueError("Delegation requires a model.")
        registry = DelegatingRegistry(registry, model)
    skills = None
    if config.skills_dir:
        skills = SkillManager(config_dir / config.skills_dir)
    return AgentHarness(SessionStore(database), registry, model, skills, name=config.name)


def build_harness(directory, config_path=None):
    """Build the configured agent and attach the local service integrations."""
    path = Path(config_path) if config_path else None
    config = AgentConfig.model_validate_json(path.read_text(encoding="utf-8-sig")) if path else AgentConfig()
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    harness = build_agent(config, database=os.environ.get("VOICE_AGENT_DATABASE_URL") or root / "harness.sqlite3",
                          config_dir=path.parent if path else root)
    harness.report_dir = root / "evaluations"
    harness.profile = {"model":config.model.model if config.model else None,
                       "fallbacks":[model.model for model in config.fallbacks],
                       "servers": sorted(config.servers), "delegation":config.delegation,
                       "trace_export":bool(config.opik_endpoint), "retention_days":config.retention_days}
    harness.retention_days = config.retention_days
    harness.exporter = OpikExporter(config.opik_endpoint) if config.opik_endpoint else None
    if config.channels:
        from voice_agent.presentation.webhooks.channels import Channels
        harness.channels = Channels(config.channels, harness)
    if url := os.environ.get("VOICE_AGENT_REDIS_URL"):
        from redis.asyncio import Redis
        harness.redis = Redis.from_url(url, socket_connect_timeout=1, socket_timeout=2)
    return harness
