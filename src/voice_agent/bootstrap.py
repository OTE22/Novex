"""Build the single-user runtime from explicitly configured external dependencies."""
from pathlib import Path
import os

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.application.harness.skill_manager import SkillManager
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.presentation.webhooks.channels import Channels
from voice_agent.application.harness import AgentHarness
from voice_agent.config import AgentConfig
from voice_agent.infrastructure.mcp.registry import MCPRegistry
from voice_agent.infrastructure.llm.chat import ChatModel, FallbackModel
from voice_agent.infrastructure.persistence.sessions import SessionStore


def build_harness(directory, config_path=None):
    config = AgentConfig.model_validate_json(Path(config_path).read_text(encoding="utf-8-sig")) if config_path else AgentConfig()
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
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
        skills = SkillManager(Path(config_path).parent / config.skills_dir)
    harness = AgentHarness(SessionStore(os.environ.get("VOICE_AGENT_DATABASE_URL") or root / "harness.sqlite3"), registry, model, skills)
    harness.report_dir = root / "evaluations"
    harness.profile = {"model":config.model.model if config.model else None,
                       "fallbacks":[model.model for model in config.fallbacks],
                       "servers": sorted(config.servers), "delegation":config.delegation,
                       "trace_export":bool(config.opik_endpoint), "retention_days":config.retention_days}
    harness.retention_days = config.retention_days
    harness.exporter = OpikExporter(config.opik_endpoint) if config.opik_endpoint else None
    harness.channels = Channels(config.channels, harness) if config.channels else None
    if url := os.environ.get("VOICE_AGENT_REDIS_URL"):
        from redis.asyncio import Redis
        harness.redis = Redis.from_url(url, socket_connect_timeout=1, socket_timeout=2)
    return harness
