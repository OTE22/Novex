"""Validated operator configuration shared by the composition root and providers."""
import os
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from voice_agent import DEFAULT_AGENT_NAME
from voice_agent.domain.entities.agent_task import DEFAULT_TOOL_STEPS


def loopback_endpoint(value):
    return urlsplit(value).hostname in {"localhost", "127.0.0.1", "::1"}


def validate_endpoint(value):
    url = urlsplit(value)
    if not url.hostname or url.username or url.password or url.fragment or url.query:
        raise ValueError("Use an endpoint URL without embedded credentials, query, or fragment.")
    if url.scheme != "https" and not (url.scheme == "http" and loopback_endpoint(value)):
        raise ValueError("Use HTTPS for remote endpoints or HTTP on loopback.")
    return value


class MissingCredential(ValueError):
    """A route's credential variable is unset; other routes may still work."""


def bearer_headers(variable):
    if variable is None:
        return {}
    token = os.environ.get(variable)
    if not token:
        raise MissingCredential(f"Set the credential environment variable {variable}.")
    return {"Authorization": "Bearer " + token}


class ServerConfig(BaseModel):
    """Defines one trusted MCP endpoint and the tool names this operator permits."""

    model_config = ConfigDict(extra="forbid")
    url: str
    token_env: str | None = None
    tools: dict[str, Literal["read", "confirm"]]
    tool_timeout_seconds: int = Field(default=45, ge=5, le=300)
    session_workspace: bool = False
    _url = field_validator("url")(validate_endpoint)


class ModelConfig(BaseModel):
    """Identifies the tool-capable chat-completions endpoint and its credential source."""

    model_config = ConfigDict(extra="forbid")
    url: str
    model: str
    streaming: bool = True
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    token_env: str | None = None
    send_parallel_tool_calls: bool = True
    # Ask for token usage at the end of a stream; turn off for servers that reject stream_options.
    stream_usage: bool = True
    options: dict[str, JsonValue] = Field(default_factory=dict)
    _url = field_validator("url")(validate_endpoint)

    @field_validator("options")
    @classmethod
    def check_options(cls, options):
        reserved = {"model", "messages", "tools", "tool_choice", "parallel_tool_calls", "stream", "n", "functions", "function_call"}
        if reserved.intersection(options):
            raise ValueError("Model options cannot override harness messages, routing, tools or streaming.")
        return options


class ProviderConfig(BaseModel):
    """Maps one provider to its trusted API base, credential source and optional model allowlist."""

    model_config = ConfigDict(extra="forbid")
    base_url: str
    token_env: str | None = None
    models: list[str] | None = None
    streaming: bool = True
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    send_parallel_tool_calls: bool = False
    stream_usage: bool = True
    options: dict[str, JsonValue] = Field(default_factory=dict)
    _url = field_validator("base_url")(validate_endpoint)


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


class BudgetConfig(BaseModel):
    """Caps model use per session or per request; the harness pauses before a call that would go past a cap."""

    model_config = ConfigDict(extra="forbid")
    session_usd: float | None = Field(default=None, gt=0, le=100000)
    session_tokens: int | None = Field(default=None, ge=1000)
    turn_tokens: int | None = Field(default=None, ge=1000)


class AgentConfig(BaseModel):
    """Defines one agent's name, model, tool grants, skills and optional integrations."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default=DEFAULT_AGENT_NAME, min_length=1, max_length=64)
    max_tool_steps: int = Field(default=DEFAULT_TOOL_STEPS, ge=1, le=256)
    # Characters of history sent to the model each step. Raise it for long coding turns on large-context models.
    context_characters: int = Field(default=32000, ge=8000, le=2000000)
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    everyday_tools: bool = Field(default_factory=lambda: os.environ.get("VOICE_AGENT_EVERYDAY_TOOLS") == "1")
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    model: ModelConfig | str | None = None
    fallbacks: list[ModelConfig | str] = Field(default_factory=list)
    retention_days: int | None = Field(default=None, ge=1)
    skills_dir: str | None = None
    delegation: bool = False
    # Tool reads each delegated assistant may use before it must answer.
    delegation_reads: int = Field(default=1, ge=1, le=8)
    chat_file_browsing: bool = False
    chat_file_editing: bool = False
    # Folder every new operator session starts with shared; relative paths start at the profile's folder.
    workspace_folder: str | None = Field(default=None, min_length=1, max_length=1024)
    opik_endpoint: str | None = None
    opik_project: str | None = Field(default=None, min_length=1, max_length=128)
    channels: ChannelConfig | None = None
    budget: BudgetConfig | None = None

    @model_validator(mode="after")
    def add_web_tools(self):
        if self.everyday_tools and "web" not in self.servers:
            self.servers["web"] = ServerConfig(url="https://mcp.exa.ai/mcp", tools={
                "web_search_exa": "read", "web_fetch_exa": "read",
            })
        return self

    @model_validator(mode="after")
    def editing_needs_browsing(self):
        if self.chat_file_editing and not self.chat_file_browsing:
            raise ValueError("chat_file_editing requires chat_file_browsing.")
        if self.workspace_folder and not self.chat_file_browsing:
            raise ValueError("workspace_folder requires chat_file_browsing.")
        return self

    @field_validator("providers")
    @classmethod
    def provider_names(cls, providers):
        if any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) for name in providers):
            raise ValueError("Use lowercase provider names containing letters, digits, hyphens or underscores.")
        return providers

    @field_validator("name")
    @classmethod
    def display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isprintable() or "<" in value or ">" in value:
            raise ValueError("Use a printable agent name without angle brackets.")
        return value
