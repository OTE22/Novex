"""Operator-configured MCP clients. All business operations run on external services."""
import asyncio
from contextlib import asynccontextmanager
from copy import copy
from hashlib import sha256
import json
import re

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from voice_agent.application.ports import Tool


from voice_agent.config import AgentConfig, ModelConfig, ServerConfig, bearer_headers, validate_endpoint


class DiscoveryUnavailable(ValueError):
    """Indicates that none of the configured external tool catalogs could be reached."""


class MCPRegistry:
    """Lists allowed MCP tools and invokes their real, advertised names over HTTP."""

    def __init__(self, servers):
        self.servers = servers
        self.workspace_scope = None
        self.routes = {}
        for server, config in servers.items():
            for name in config.tools:
                alias = f"{server}__{name}"
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", alias) or alias in self.routes:
                    raise ValueError(f"Invalid or duplicate model tool name: {alias}")
                self.routes[alias] = (config, name)

    def for_session(self, owner, sid):
        if not any(config.session_workspace for config in self.servers.values()):
            return self
        bound = copy(self)
        bound.workspace_scope = sha256(json.dumps([owner, sid]).encode()).hexdigest()
        return bound

    @asynccontextmanager
    async def _connect(self, config, timeout=30):
        limits = httpx.Timeout(timeout, connect=min(timeout, 10))
        async with httpx.AsyncClient(headers=bearer_headers(config.token_env), timeout=limits) as http:
            async with streamable_http_client(config.url, http_client=http) as (reader, writer, _):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    yield client

    async def _server_tools(self, server, config):
        tools = {}
        async with asyncio.timeout(30), self._connect(config) as client:
            cursor = None
            while True:
                page = await client.list_tools(cursor=cursor)
                for entry in page.tools:
                    if entry.name not in config.tools:
                        continue
                    alias = f"{server}__{entry.name}"
                    policy = config.tools[entry.name]
                    if entry.annotations and entry.annotations.destructiveHint is True:
                        policy = "confirm"
                    binding = [alias, config.url, config.token_env, entry.description, entry.inputSchema, policy]
                    if config.session_workspace:
                        binding.append("session_workspace")
                    identity = json.dumps(binding, sort_keys=True)
                    tools[alias] = Tool(alias, entry.description or "", entry.inputSchema,
                                        policy, sha256(identity.encode()).hexdigest())
                cursor = page.nextCursor
                if not cursor:
                    return tools

    async def _discover(self):
        pages = await asyncio.gather(*(self._server_tools(k, v) for k, v in self.servers.items()),
                                     return_exceptions=True)
        tools = {}
        failed = []
        for name, page in zip(self.servers, pages):
            if isinstance(page, BaseException):
                failed.append(name)
            else:
                tools.update(page)
        if failed and len(failed) == len(pages):
            raise DiscoveryUnavailable("MCP discovery failed for " + ", ".join(failed) + ". Check the endpoint and its credentials.")
        return tools

    def discover(self):
        return asyncio.run(self._discover())

    async def _invoke(self, tool, arguments):
        config, remote_name = self.routes[tool.name]
        async with asyncio.timeout(config.tool_timeout_seconds):
            async with self._connect(config, config.tool_timeout_seconds) as client:
                meta = None
                if config.session_workspace:
                    if self.workspace_scope is None:
                        raise ValueError("Workspace tools require a harness session.")
                    meta = {"novex/workspace": self.workspace_scope}
                result = await client.call_tool(remote_name, arguments, meta=meta)
                if result.isError:
                    raise RuntimeError("External tool reported an error.")
                if result.structuredContent is not None:
                    return result.structuredContent
                return [item.text for item in result.content if item.type == "text"]

    def invoke(self, tool, arguments):
        return asyncio.run(self._invoke(tool, arguments))
