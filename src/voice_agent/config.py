"""Validated operator configuration shared by the composition root and providers."""
import os
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from voice_agent import DEFAULT_AGENT_NAME
from voice_agent.application.routing import RoutingPolicy
from voice_agent.domain.entities.agent_task import DEFAULT_TOOL_STEPS
from voice_agent.domain.knowledge.models import KnowledgeConfig


def loopback_endpoint(value):
    return urlsplit(value).hostname in {"localhost", "127.0.0.1", "::1"}


def validate_endpoint(value):
    url = urlsplit(value)
    if not url.hostname or url.username or url.password or url.fragment or url.query:
        raise ValueError("Use an endpoint URL without embedded credentials, query, or fragment.")
    if url.scheme != "https" and not (url.scheme == "http" and loopback_endpoint(value)):
        raise ValueError("Use HTTPS for remote endpoints or HTTP on loopback.")
    return value


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def public_origin(value):
    """Normalize VOICE_AGENT_PUBLIC_URL to an HTTPS origin such as https://novex.example.com, or return None."""
    if not value or not value.strip():
        return None
    url = urlsplit(value.strip())
    if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
            or url.path not in {"", "/"} or url.hostname in LOOPBACK_HOSTS):
        raise ValueError("Set VOICE_AGENT_PUBLIC_URL to an HTTPS origin such as https://novex.example.com, "
                         "with no path, query or credentials.")
    return f"https://{url.hostname}" + (f":{url.port}" if url.port and url.port != 443 else "")


class MissingCredential(ValueError):
    """A route's credential variable is unset; other routes may still work."""


def bearer_headers(variable):
    if variable is None:
        return {}
    token = os.environ.get(variable)
    if not token:
        raise MissingCredential(f"Set the credential environment variable {variable}.")
    return {"Authorization": "Bearer " + token}


class VerifyConfig(BaseModel):
    """How repo__verify checks a shared folder inside a disposable Docker container.

    The image is built once per base image, setup commands and dependency manifests, with network access.
    Checks then run on a copy of the folder with the network off, no credentials and bounded resources.
    With ``after_edits`` (the default) the agent tests the files it changed before it answers.
    """

    model_config = ConfigDict(extra="forbid")
    image: str = Field(min_length=1, max_length=200, pattern=r"^[a-z0-9][a-z0-9._/:@-]*$")
    setup: list[str] = Field(default_factory=list, max_length=12)
    setup_files: list[str] = Field(default_factory=list, max_length=24)
    commands: dict[str, str] = Field(min_length=1, max_length=12)
    exclude: list[str] = Field(default_factory=list, max_length=32)
    timeout_seconds: int = Field(default=600, ge=10, le=3600)
    memory_mb: int = Field(default=2048, ge=256, le=32768)
    cpus: float = Field(default=2, ge=0.25, le=32)
    network: bool = False
    # Test what changed: after the agent edits files in a turn, it is told to test them and one final check runs
    # before its answer, subject to the permission mode. False leaves testing to the user (/verify).
    after_edits: bool = True

    @field_validator("setup")
    @classmethod
    def setup_commands(cls, value):
        if any(not command.strip() or len(command) > 2000 or "\n" in command for command in value):
            raise ValueError("Each setup command must be one line of at most 2000 characters.")
        return value

    @field_validator("setup_files")
    @classmethod
    def manifests(cls, value):
        for name in value:
            parts = name.replace("\\", "/").split("/")
            if not name or name.startswith(("/", "\\")) or ":" in name or any(p in {"", ".", ".."} for p in parts):
                raise ValueError("setup_files must be relative paths inside the shared folder.")
        return value

    @field_validator("commands")
    @classmethod
    def checks(cls, value):
        for name, command in value.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name) or not command.strip() or len(command) > 2000:
                raise ValueError("Name each check in lowercase letters, digits, - or _, with a command of at most 2000 characters.")
        return value


class ServerConfig(BaseModel):
    """Defines one trusted MCP server, reached by HTTP url or started locally by command, and the tools this operator permits.

    A command server (stdio) runs as a long-lived child process with a minimal environment plus ``env``, so a
    browser keeps its pages between calls. ``auto_mode`` names confirm tools that the auto permission mode
    may run without asking; every other confirm tool, and every remote turn, still asks.
    """

    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    command: list[str] | None = Field(default=None, min_length=1, max_length=64)
    env: dict[str, str] = Field(default_factory=dict, max_length=32)
    token_env: str | None = None
    tools: dict[str, Literal["read", "confirm"]]
    auto_mode: list[str] = Field(default_factory=list, max_length=64)
    tool_timeout_seconds: int = Field(default=45, ge=5, le=300)
    session_workspace: bool = False

    @field_validator("url")
    @classmethod
    def endpoint(cls, value):
        return value if value is None else validate_endpoint(value)

    @model_validator(mode="after")
    def transport(self):
        if (self.url is None) == (self.command is None):
            raise ValueError("Configure a server with either url or command.")
        if self.command and (any(not part or len(part) > 1024 or "\0" in part for part in self.command)):
            raise ValueError("Each command part must be 1 to 1024 characters.")
        if self.command and self.token_env:
            raise ValueError("token_env applies to url servers; pass a command server's settings in env.")
        if any(not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", name) or len(value) > 4096 for name, value in self.env.items()):
            raise ValueError("Name env variables in upper case; values must be at most 4096 characters.")
        if any(re.search(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH", name) for name in self.env):
            raise ValueError("Do not put credentials in env; command servers receive no secrets.")
        if any(self.tools.get(name) != "confirm" for name in self.auto_mode):
            raise ValueError("auto_mode may only list this server's confirm tools.")
        return self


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


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ScheduleConfig(BaseModel):
    """One unattended task: at a local time on chosen weekdays, the service starts a new operator session and
    sends ``prompt`` as if the operator had typed it. ``mode`` is that session's standing approval mode; any
    action it does not grant waits for the operator's approval in the session."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    prompt: str = Field(min_length=1, max_length=8000)
    at: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    timezone: str = "UTC"
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = Field(default_factory=lambda: list(DAYS),
                                                                               min_length=1, max_length=7)
    mode: Literal["manual", "accept-edits", "plan", "auto"] = "manual"

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Use an IANA time zone such as Europe/London or UTC.") from None
        return value


class HelperRole(BaseModel):
    """A named role for delegated assistants: extra instructions, installed skills loaded whole into the assistant's
    prompt, and optionally its own read limit. The model picks a role per objective; roles never grant tools."""

    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(default="", max_length=4000)
    skills: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]] = Field(
        default_factory=list, max_length=4)
    reads: int | None = Field(default=None, ge=1, le=20)


class BudgetConfig(BaseModel):
    """Caps model use per session or per request; the harness pauses before a call that would go past a cap."""

    model_config = ConfigDict(extra="forbid")
    session_usd: float | None = Field(default=None, gt=0, le=100000)
    session_tokens: int | None = Field(default=None, ge=1000)
    turn_tokens: int | None = Field(default=None, ge=1000)


class HookConfig(BaseModel):
    """One operator hook: a program run at a lifecycle event (see application.harness.hooks).

    The program receives the event as JSON on stdin. For tool.before it may print {"decision": "deny" | "ask" |
    "allow", "reason": "..."} or exit with code 2 to deny; a failure or timeout denies the call."""

    model_config = ConfigDict(extra="forbid")
    event: Literal["session.start", "session.end", "turn.start", "turn.end", "tool.before", "tool.after",
                   "approval.requested", "compaction.before", "subagent.start", "subagent.stop"]
    command: list[Annotated[str, Field(min_length=1, max_length=4096)]] = Field(min_length=1, max_length=32)
    # Tool-name glob for tool events, e.g. "repo__shell" or "browser__*".
    matcher: str = Field(default="*", min_length=1, max_length=200)
    timeout: float = Field(default=10, gt=0, le=600, allow_inf_nan=False)


class PermissionConfig(BaseModel):
    """Deny, ask and allow rules such as "repo__shell(git push*)"; see application.harness.permission_rules."""

    model_config = ConfigDict(extra="forbid")
    deny: list[str] = Field(default_factory=list, max_length=200)
    ask: list[str] = Field(default_factory=list, max_length=200)
    allow: list[str] = Field(default_factory=list, max_length=200)

    @field_validator("deny", "ask", "allow")
    @classmethod
    def rules(cls, values):
        from voice_agent.application.harness.permission_rules import parse_rule
        for value in values:
            parse_rule(value)
        return values


class AgentConfig(BaseModel):
    """Defines one agent's name, model, tool grants, skills and optional integrations."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(default=DEFAULT_AGENT_NAME, min_length=1, max_length=64)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    max_tool_steps: int = Field(default=DEFAULT_TOOL_STEPS, ge=1, le=256)
    # Characters of history sent to the model each step. Raise it for long coding turns on large-context models.
    context_characters: int = Field(default=32000, ge=8000, le=2000000)
    context_tools: int = Field(default=24, ge=16, le=512)
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    everyday_tools: bool = Field(default_factory=lambda: os.environ.get("VOICE_AGENT_EVERYDAY_TOOLS") == "1")
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    model: ModelConfig | str | None = None
    fallbacks: list[ModelConfig | str] = Field(default_factory=list)
    routing: RoutingPolicy | None = None
    retention_days: int | None = Field(default=None, ge=1)
    # Concurrent agent jobs per local dispatcher. Model providers bound the useful value.
    worker_slots: int = Field(default=4, ge=1, le=64)
    # Several dispatcher processes share one journal. Each step runs under an expiring, fenced claim.
    worker_pool: bool = False
    skills_dir: str | None = None
    # Also load the skills in the Novex home (NOVEX_HOME or ~/.novex/skills), shared by every project.
    user_skills: bool = True
    # Opt in at the operator profile, never through project settings.
    embedding_model: Literal["nomic-embed-text", "embeddinggemma"] | None = None
    embedding_threshold: float = Field(default=0.60, ge=0, le=1, allow_inf_nan=False)
    delegation: bool = False
    # Tool reads each delegated assistant may use before it must answer.
    delegation_reads: int = Field(default=1, ge=1, le=20)
    # Assistants one delegation may run at once, and each one's time and token limits (checked between steps).
    delegation_helpers: int = Field(default=3, ge=1, le=6)
    delegation_seconds: int = Field(default=300, ge=10, le=3600)
    delegation_tokens: int | None = Field(default=None, ge=1000, le=2000000)
    delegation_roles: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")], HelperRole] = Field(
        default_factory=dict, max_length=16)
    chat_file_browsing: bool = False
    chat_file_editing: bool = False
    # Folder every new operator session starts with shared; relative paths start at the profile's folder.
    workspace_folder: str | None = Field(default=None, min_length=1, max_length=1024)
    verify: "VerifyConfig | None" = None
    opik_endpoint: str | None = None
    opik_project: str | None = Field(default=None, min_length=1, max_length=128)
    # Include prompts, answers, tool arguments and results in Opik spans; only for a trusted, e.g. self-hosted, Opik.
    opik_content: bool = False
    # Show the model screenshots its tools return: "auto" when the model catalog lists image input,
    # "on" always (for example a local vision model), "off" never.
    vision: Literal["auto", "on", "off"] = "auto"
    channels: ChannelConfig | None = None
    # Seconds an approval waits before devices that turned on notifications are told about it; 0 tells at once.
    push_delay_seconds: int = Field(default=20, ge=0, le=3600)
    budget: BudgetConfig | None = None
    schedules: list[ScheduleConfig] = Field(default_factory=list, max_length=32)
    # Programs run at lifecycle events, in this order; tool.before hooks may deny, ask or allow a call.
    hooks: list[HookConfig] = Field(default_factory=list, max_length=64)
    # Rules checked around the permission mode: deny always wins, ask always asks, allow skips the question.
    permissions: PermissionConfig = Field(default_factory=PermissionConfig)
    # Permission modes nobody may switch a session to (typically set in managed settings).
    disabled_modes: list[Literal["accept-edits", "auto"]] = Field(default_factory=list)
    # OTLP/HTTP collector for OpenTelemetry traces (else OTEL_EXPORTER_OTLP_ENDPOINT); needs the otel extra.
    otel_endpoint: str | None = Field(default=None, min_length=1, max_length=1024)
    # Seconds the service waits at shutdown for running steps to finish before stopping.
    shutdown_grace_seconds: int = Field(default=20, ge=0, le=600)
    # Ask a separate reviewer call whether the final answer really did what was asked (see answer_review).
    review_answers: bool = False

    @model_validator(mode="after")
    def add_web_tools(self):
        if self.everyday_tools and "web" not in self.servers:
            self.servers["web"] = ServerConfig(url="https://mcp.exa.ai/mcp", tools={
                "web_search_exa": "read", "web_fetch_exa": "read",
            })
        return self

    @model_validator(mode="after")
    def unique_schedules(self):
        names = [schedule.name for schedule in self.schedules]
        if len(set(names)) != len(names):
            raise ValueError("Give each schedule a unique name.")
        return self

    @model_validator(mode="after")
    def editing_needs_browsing(self):
        if self.chat_file_editing and not self.chat_file_browsing:
            raise ValueError("chat_file_editing requires chat_file_browsing.")
        if self.workspace_folder and not self.chat_file_browsing:
            raise ValueError("workspace_folder requires chat_file_browsing.")
        if self.verify and not self.chat_file_browsing:
            raise ValueError("verify requires chat_file_browsing.")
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


def release_versions(config):
    """Short digests that tie a trace to the harness release, tool permissions and routing policy.

    Only names, URLs and permission levels enter the digests. Environment values, token variables and
    keys never do."""
    from hashlib import sha256
    from importlib.metadata import PackageNotFoundError, version
    import json
    try:
        harness = version("voice-agent-harness")
    except PackageNotFoundError:
        harness = "source"
    tools = {name: {"url": server.url, "command": server.command[:1] if server.command else None,
                    "tools": server.tools, "auto_mode": sorted(server.auto_mode),
                    "session_workspace": server.session_workspace}
             for name, server in sorted(config.servers.items())}
    digest = sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest()[:12]
    return {"harness_version": harness, "tool_policy": digest,
            "routing_policy": config.routing.sha256[:12] if config.routing else None}
