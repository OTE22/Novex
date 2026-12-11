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


IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


async def _list_tools(client):
    entries, cursor = [], None
    while True:
        page = await client.list_tools(cursor=cursor)
        entries.extend(page.tools)
        cursor = page.nextCursor
        if not cursor:
            return entries


def tool_output(result, remote_name, local=False):
    """Text, or structured content, of a tool result; images become artifacts the harness stores for the user.

    A remote connector's error text can carry credentials or personal data, so it is withheld. A local
    server's error (a test browser, for example) goes back to the model, so it can correct its next call."""
    if result.isError:
        if local:
            detail = " ".join(item.text for item in result.content if item.type == "text").strip()
            return {"error": (detail or "The local tool reported an error.")[:2000]}
        raise RuntimeError("External tool reported an error.")
    texts = [item.text for item in result.content if item.type == "text"]
    images = [item for item in result.content if item.type == "image" and item.mimeType in IMAGE_TYPES][:4]
    if not images:
        return result.structuredContent if result.structuredContent is not None else texts
    return {"content": texts, "artifacts": [
        {"name": f"{remote_name}-{index}.{IMAGE_TYPES[image.mimeType]}"[:80], "base64": image.data}
        for index, image in enumerate(images, 1)]}


class MCPRegistry:
    """Lists allowed MCP tools and invokes their real, advertised names over HTTP or a local process."""

    def __init__(self, servers):
        self.servers = servers
        self.workspace_scope = None
        self.routes = {}
        self.route_server = {}
        self.stdio = None
        if any(config.command for config in servers.values()):
            from voice_agent.infrastructure.mcp.stdio import StdioSessions
            self.stdio = StdioSessions()
        # Confirm tools of local servers that the auto permission mode may run without asking.
        self.auto_tools = frozenset(f"{server}__{name}" for server, config in servers.items() for name in config.auto_mode)
        for server, config in servers.items():
            for name in config.tools:
                alias = f"{server}__{name}"
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", alias) or alias in self.routes:
                    raise ValueError(f"Invalid or duplicate model tool name: {alias}")
                self.routes[alias] = (config, name)
                self.route_server[alias] = server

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
        if config.command:
            entries = await asyncio.to_thread(self.stdio.call, server, config, _list_tools, 60)
        else:
            async with asyncio.timeout(30), self._connect(config) as client:
                entries = await _list_tools(client)
        tools = {}
        for entry in entries:
            if entry.name not in config.tools:
                continue
            alias = f"{server}__{entry.name}"
            policy = config.tools[entry.name]
            if entry.annotations and entry.annotations.destructiveHint is True:
                policy = "confirm"
            binding = [alias, config.url or config.command, config.token_env, entry.description, entry.inputSchema, policy]
            if config.session_workspace:
                binding.append("session_workspace")
            identity = json.dumps(binding, sort_keys=True)
            tools[alias] = Tool(alias, entry.description or "", entry.inputSchema,
                                policy, sha256(identity.encode()).hexdigest())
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
        if config.command:
            async def call(client):
                return await client.call_tool(remote_name, arguments)
            result = await asyncio.to_thread(self.stdio.call, self.route_server[tool.name], config, call,
                                             config.tool_timeout_seconds)
            return tool_output(result, remote_name, local=True)
        async with asyncio.timeout(config.tool_timeout_seconds):
            async with self._connect(config, config.tool_timeout_seconds) as client:
                meta = None
                if config.session_workspace:
                    if self.workspace_scope is None:
                        raise ValueError("Workspace tools require a harness session.")
                    meta = {"novex/workspace": self.workspace_scope}
                result = await client.call_tool(remote_name, arguments, meta=meta)
                return tool_output(result, remote_name)

    def invoke(self, tool, arguments):
        return asyncio.run(self._invoke(tool, arguments))
