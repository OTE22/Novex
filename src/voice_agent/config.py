"""Validated operator configuration shared by the composition root and providers."""
import os
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from voice_agent import DEFAULT_AGENT_NAME


def validate_endpoint(value):
    url = urlsplit(value)
    loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if not url.hostname or url.username or url.password or url.fragment or url.query:
        raise ValueError("Use an endpoint URL without embedded credentials, query, or fragment.")
    if url.scheme != "https" and not (loopback and url.scheme == "http"):
        raise ValueError("Use HTTPS for remote endpoints or HTTP on loopback.")
    return value


def bearer_headers(variable):
    if variable is None:
        return {}
    token = os.environ.get(variable)
    if not token:
        raise ValueError(f"Set the credential environment variable {variable}.")
    return {"Authorization": "Bearer " + token}


class ServerConfig(BaseModel):
    """Defines one trusted MCP endpoint and the tool names this operator permits."""

    model_config = ConfigDict(extra="forbid")
    url: str
    token_env: str | None = None
    tools: dict[str, Literal["read", "confirm"]]
    tool_timeout_seconds: int = Field(default=45, ge=5, le=300)
    _url = field_validator("url")(validate_endpoint)


class ModelConfig(BaseModel):
    """Identifies the tool-capable chat-completions endpoint and its credential source."""

    model_config = ConfigDict(extra="forbid")
    url: str
    model: str
    streaming: bool = True
    token_env: str | None = None
    _url = field_validator("url")(validate_endpoint)


class ChatLink(BaseModel):
    """Links an operator-authorized private sender to one existing local session."""

    model_config = ConfigDict(extra="forbid")
    sender: str
    session: str


class ChannelConfig(BaseModel):
    """Selects explicit private chats to receive session answers and approval requests."""

    model_config = ConfigDict(extra="forbid")
    telegram: ChatLink | None = None
    whatsapp: ChatLink | None = None


class AgentConfig(BaseModel):
    """Defines one agent's name, model, tool grants, skills and optional integrations."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default=DEFAULT_AGENT_NAME, min_length=1, max_length=64)
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    model: ModelConfig | None = None
    fallbacks: list[ModelConfig] = Field(default_factory=list)
    retention_days: int | None = Field(default=None, ge=1)
    skills_dir: str | None = None
    delegation: bool = False
    opik_endpoint: str | None = None
    channels: ChannelConfig | None = None

    @field_validator("name")
    @classmethod
    def display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable() or "<" in value or ">" in value:
            raise ValueError("Use a printable agent name without angle brackets.")
        return value
