"""Operator-configured MCP clients. All business operations run on external services."""
import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import json
import os
import re
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Literal

from voice_agent.application.ports import Tool
from voice_agent.presentation.channels import ChannelConfig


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
    _url = field_validator("url")(validate_endpoint)


class ModelConfig(BaseModel):
    """Identifies the tool-capable chat-completions endpoint and its credential source."""

    model_config = ConfigDict(extra="forbid")
    url: str
    model: str
    streaming: bool = True
    token_env: str | None = None
    _url = field_validator("url")(validate_endpoint)


class AgentConfig(BaseModel):
    """Collects the allowed external connections for the single-owner local service."""

    model_config = ConfigDict(extra="forbid")
    servers: dict[str, ServerConfig] = Field(default_factory=dict)
    model: ModelConfig | None = None
    fallbacks: list[ModelConfig] = Field(default_factory=list)
    retention_days: int | None = Field(default=None, ge=1)
    skills_dir: str | None = None
    delegation: bool = False
    opik_endpoint: str | None = None
    channels: ChannelConfig | None = None


class MCPRegistry:
    """Lists allowed MCP tools and invokes their real, advertised names over HTTP."""

    def __init__(self, servers):
        self.servers = servers
        self.routes = {}
        for server, config in servers.items():
            for name in config.tools:
                alias = f"{server}__{name}"
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", alias) or alias in self.routes:
                    raise ValueError(f"Invalid or duplicate model tool name: {alias}")
                self.routes[alias] = (config, name)

    @asynccontextmanager
    async def _connect(self, config):
        async with httpx.AsyncClient(headers=bearer_headers(config.token_env), timeout=20) as http:
            async with streamable_http_client(config.url, http_client=http) as (reader, writer, _):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    yield client

    async def _discover(self):
        tools = {}
        async with asyncio.timeout(45):
            for server, config in self.servers.items():
                async with self._connect(config) as client:
                    cursor = None
                    while True:
                        page = await client.list_tools(cursor=cursor)
                        for entry in page.tools:
                            if entry.name in config.tools:
                                alias = f"{server}__{entry.name}"
                                policy = config.tools[entry.name]
                                if entry.annotations and entry.annotations.destructiveHint is True:
                                    policy = "confirm"
                                identity = json.dumps([alias, config.url, config.token_env, entry.description,
                                                       entry.inputSchema, policy], sort_keys=True)
                                tools[alias] = Tool(alias, entry.description or "", entry.inputSchema,
                                                    policy, sha256(identity.encode()).hexdigest())
                        cursor = page.nextCursor
                        if not cursor:
                            break
        return tools

    def discover(self):
        return asyncio.run(self._discover())

    async def _invoke(self, tool, arguments):
        config, remote_name = self.routes[tool.name]
        async with asyncio.timeout(45):
            async with self._connect(config) as client:
                result = await client.call_tool(remote_name, arguments)
                if result.isError:
                    raise RuntimeError("External tool reported an error.")
                if result.structuredContent is not None:
                    return result.structuredContent
                return [item.text for item in result.content if item.type == "text"]

    def invoke(self, tool, arguments):
        return asyncio.run(self._invoke(tool, arguments))
