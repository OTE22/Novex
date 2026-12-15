"""Operator-configured MCP clients. All business operations run on external services."""
import asyncio
import logging
from contextlib import asynccontextmanager
from copy import copy
from hashlib import sha256
import json
import re
from threading import Lock
from time import monotonic

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from voice_agent.application.ports import Tool


from voice_agent.config import AgentConfig, ModelConfig, ServerConfig, bearer_headers, loopback_endpoint, validate_endpoint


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


# How long the tool list offered to the model is reused before every server is asked again.
CATALOG_SECONDS = 30


class MCPRegistry:
    """Lists allowed MCP tools and invokes their real, advertised names over HTTP or a local process."""

    def __init__(self, servers):
        self.workspace_scope = None
        self.stdio = None
        # Tokens saved through ``novex mcp add``, by credential variable name. They take precedence over the
        # environment, like saved provider keys.
        self.secrets = {}
        # The planning catalog is reused briefly; session copies share it. Dispatch never relies on it.
        self.catalog_seconds = CATALOG_SECONDS
        self._catalog = {"at": None, "tools": None, "lock": Lock()}
        # In-process read tools (installed skills): a function returning name -> (Tool, handler). No server needed.
        self.local = dict
        self.configure(servers)

    def configure(self, servers):
        """Use a new set of servers. Validated in full before anything changes; the cached catalog is dropped."""
        routes, route_server = {}, {}
        for server, config in servers.items():
            for name in config.tools:
                alias = f"{server}__{name}"
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", alias) or alias in routes:
                    raise ValueError(f"Invalid or duplicate model tool name: {alias}")
                routes[alias] = (config, name)
                route_server[alias] = server
        if any(config.command for config in servers.values()) and self.stdio is None:
            from voice_agent.infrastructure.mcp.stdio import StdioSessions
            self.stdio = StdioSessions()
        self.servers, self.routes, self.route_server = servers, routes, route_server
        # Confirm tools of local servers that the auto permission mode may run without asking.
        self.auto_tools = frozenset(f"{server}__{name}" for server, config in servers.items()
                                    if config.command for name in config.auto_mode)
        with self._catalog["lock"]:
            self._catalog.update(at=None, tools=None)

    def headers(self, config):
        if config.token_env and self.secrets.get(config.token_env):
            return {"Authorization": "Bearer " + self.secrets[config.token_env]}
        return bearer_headers(config.token_env)

    def for_session(self, owner, sid):
        if not any(config.session_workspace for config in self.servers.values()):
            return self
        bound = copy(self)
        bound.workspace_scope = sha256(json.dumps([owner, sid]).encode()).hexdigest()
        return bound

    @asynccontextmanager
    async def _connect(self, config, timeout=30):
        limits = httpx.Timeout(timeout, connect=min(timeout, 10))
        async with httpx.AsyncClient(headers=self.headers(config), timeout=limits) as http:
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
            # Never derive a standing grant from a server name alone. The transport, workspace
            # binding and worker backend are part of the identity reviewed by the operator.
            boundary = "local process" if config.command else "network"
            backend = (getattr(entry, "meta", None) or {}).get("novex/backend")
            if config.url and loopback_endpoint(config.url):
                boundary = "sandbox" if config.session_workspace else "local MCP"
                if backend in ("docker", "podman", "modal"):
                    boundary = backend
            if server == "worker" and entry.name in {"run_python", "start_python", "bash", "cancel_job"}:
                policy = "confirm"
            description, schema = entry.description or "", entry.inputSchema
            if config.command and entry.name == "browser_take_screenshot" and "filename" in schema.get("properties", {}):
                # Playwright returns only a filesystem link when filename is supplied. Keep screenshots
                # in the authenticated artifact store and do not grant a read tool a model-chosen path.
                properties = {k: v for k, v in schema["properties"].items() if k != "filename"}
                schema = {**schema, "properties": properties, "additionalProperties": False}
                description = ("Capture an inline screenshot for visual inspection and the session's artifacts. "
                               "Omit filename. For browser tests, capture the final page before reporting. " + description)
            binding = [alias, config.url or config.command, config.token_env, description, schema, policy,
                       boundary, config.env, entry.name in config.auto_mode]
            if config.session_workspace:
                binding.append("session_workspace")
            identity = json.dumps(binding, sort_keys=True)
            tools[alias] = Tool(alias, description, schema, policy, sha256(identity.encode()).hexdigest(), boundary)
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
        """The tools offered to the model, from a catalog refreshed at most every CATALOG_SECONDS.

        Asking every server takes seconds, and the catalog is read for each model call and the tools panel.
        A call is still checked against a fresh listing from its own server before it runs (discover_call).
        """
        local = {name: tool for name, (tool, _) in self.local().items()}
        try:
            external = self._external()
        except DiscoveryUnavailable as exc:
            if not local:
                raise
            logging.getLogger(__name__).warning("%s", exc)
            external = {}
        return {**external, **local}

    def _external(self):
        catalog = self._catalog
        with catalog["lock"]:
            if catalog["tools"] is not None and monotonic() - catalog["at"] < self.catalog_seconds:
                return dict(catalog["tools"])
            tools = asyncio.run(self._discover())
            catalog.update(at=monotonic(), tools=tools)
            return dict(tools)

    def add_local(self, provider):
        """Offer in-process read tools beside the servers' tools. ``provider()`` returns name -> (Tool, handler)
        and is asked each time, so tools can appear once there is something to serve."""
        if any(name.startswith("skill__") for name in self.routes):
            raise ValueError("The skill__ tool prefix is reserved for installed skills.")
        self.local = provider

    def discover_call(self, name):
        """A fresh listing from the one server that owns ``name``, so an approved call is checked against the
        tool as the server describes it now, never against the cached catalog."""
        local = self.local()
        if name in local:
            return {name: local[name][0]}
        server = self.route_server.get(name)
        if server is None:
            return self.discover()
        return asyncio.run(self._server_tools(server, self.servers[server]))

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
        local = self.local()
        if tool.name in local:
            try:
                return local[tool.name][1](**arguments)
            except ValueError as exc:
                # Local tools are reads; an unknown skill or file is reported to the model, not a failed turn.
                return {"error": str(exc)[:500]}
        return asyncio.run(self._invoke(tool, arguments))
