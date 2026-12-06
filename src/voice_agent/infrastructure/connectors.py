"""Compatibility entry point for existing callers."""
from voice_agent.infrastructure.mcp.registry import AgentConfig, MCPRegistry, ModelConfig, ServerConfig, bearer_headers, validate_endpoint

__all__ = ['AgentConfig', 'MCPRegistry', 'ModelConfig', 'ServerConfig', 'bearer_headers', 'validate_endpoint']
