"""Operator setup of remote MCP servers: check a server, save it to the profile and apply it without a restart."""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Lock

from voice_agent.config import AgentConfig, ServerConfig, release_versions
from voice_agent.infrastructure.llm.provider_keys import read_key, write_key
from voice_agent.infrastructure.mcp.registry import MCPRegistry, _list_tools

# Tool namespaces that Novex itself provides.
RESERVED = {"repo", "wiki", "knowledge", "utility", "skill", "worker", "delegate_research"}
NAME = re.compile(r"[a-z][a-z0-9-]{0,29}")


def token_variable(name):
    return "NOVEX_MCP_" + name.upper().replace("-", "_") + "_TOKEN"


def valid_token(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 8192 or not all("!" <= c <= "~" for c in value):
        raise ValueError("Enter the token without spaces or control characters.")
    return value


def base_registry(registry):
    """The MCP registry inside delegation or other wrappers."""
    while not isinstance(registry, MCPRegistry) and getattr(registry, "registry", None) is not None:
        registry = registry.registry
    return registry if isinstance(registry, MCPRegistry) else None


class MCPSetup:
    """Adds, checks, changes and removes remote MCP servers for the service operator.

    A change is validated against the whole profile, written atomically to the profile file (keeping a backup)
    and applied to the running registry, so it takes effect without a restart. Tokens are stored like provider
    keys, bound to the server's name, URL and credential variable, and never returned. Local command servers
    stay file-managed."""

    def __init__(self, harness, path, credential_dir):
        self.harness = harness
        self.path = Path(path)
        self.credential_dir = Path(credential_dir) if credential_dir else None
        self.lock = Lock()

    # Tokens ---------------------------------------------------------------------------------------------------

    def key_file(self, name, config):
        route = json.dumps(["mcp", name, config.url, config.token_env]).encode()
        return self.credential_dir / ("mcp-" + sha256(route).hexdigest() + ".key")

    def load_tokens(self):
        registry = base_registry(self.harness.registry)
        if registry is None or self.credential_dir is None:
            return
        for name, config in registry.servers.items():
            if config.url and config.token_env:
                try:
                    token = read_key(self.key_file(name, config))
                except (OSError, ValueError):
                    token = None
                if token:
                    registry.secrets[config.token_env] = token

    # Reading --------------------------------------------------------------------------------------------------

    def registry(self):
        registry = base_registry(self.harness.registry)
        if registry is None:
            raise ValueError("This agent has no MCP registry.")
        return registry

    def servers(self):
        registry = self.registry()
        rows = []
        for name, config in sorted(registry.servers.items()):
            token = None
            if config.token_env:
                token = ("saved" if registry.secrets.get(config.token_env) else
                         "environment" if os.environ.get(config.token_env) else "missing")
            rows.append({"name": name, "url": config.url, "local": bool(config.command), "token_env": config.token_env,
                         "token": token, "tools": dict(config.tools), "auto_mode": list(config.auto_mode)})
        return rows

    def probe(self, url=None, token=None, token_env=None, name=None):
        """Connect and list every tool a server offers, with a suggested policy. Nothing is saved."""
        registry = self.registry()
        if name is not None and url is None:
            if name not in registry.servers or not registry.servers[name].url:
                raise ValueError("Choose a remote server from novex mcp list.")
            config = registry.servers[name]
            secrets = dict(registry.secrets)
        else:
            config = ServerConfig(url=url, token_env=(token_env or (token_variable(name or "probe") if token else None)),
                                  tools={})
            secrets = {config.token_env: valid_token(token)} if token else {}
        probe = MCPRegistry({})
        probe.secrets = secrets

        async def listing():
            async with asyncio.timeout(30), probe._connect(config) as client:
                return await _list_tools(client)
        try:
            entries = asyncio.run(listing())
        except ValueError:
            raise
        except Exception:
            # A server's error text can carry account details, so it is not shown.
            raise ValueError("Could not list the server's tools. Check the URL and token.") from None
        rows = []
        for entry in entries:
            hints = entry.annotations
            read = bool(hints and hints.readOnlyHint is True and hints.destructiveHint is not True)
            rows.append({"name": entry.name, "description": (entry.description or "").strip()[:200],
                         "suggested": "read" if read else "confirm"})
        return rows

    # Changing -------------------------------------------------------------------------------------------------

    def save(self, name, url, tools, token=None, token_env=None, auto_mode=()):
        """Add or replace a remote server. A token is optional; without one an existing saved token is kept."""
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in RESERVED:
            raise ValueError("Name the server with 1 to 30 lowercase letters, digits or hyphens, starting with a "
                             "letter. Reserved: " + ", ".join(sorted(RESERVED)) + ".")
        if token is not None:
            valid_token(token)
        with self.lock:
            registry = self.registry()
            current = registry.servers.get(name)
            if current is not None and current.command:
                raise ValueError("That name belongs to a local command server. Edit it in the profile file.")
            token_env = token_env or (current.token_env if current else None) or (token_variable(name) if token else None)
            entry = {"url": url, "tools": dict(tools)}
            if token_env:
                entry["token_env"] = token_env
            if auto_mode:
                entry["auto_mode"] = list(auto_mode)
            config = ServerConfig.model_validate(entry)
            if not config.tools:
                raise ValueError("Allow at least one tool.")
            if token is not None:
                if self.credential_dir is None:
                    raise ValueError("This service has no credential store. Set the token in the environment.")
                write_key(self.key_file(name, config), token)
            servers = {**registry.servers, name: config}
            self._apply(servers, lambda raw: raw.setdefault("servers", {}).__setitem__(name, entry))
            if token is not None:
                registry.secrets[config.token_env] = token
            return next(row for row in self.servers() if row["name"] == name)

    def remove(self, name):
        with self.lock:
            registry = self.registry()
            config = registry.servers.get(name)
            if config is None:
                raise ValueError("No server by that name. See novex mcp list.")
            if config.command:
                raise ValueError("That is a local command server. Edit it in the profile file.")
            servers = {k: v for k, v in registry.servers.items() if k != name}
            self._apply(servers, lambda raw: raw.get("servers", {}).pop(name, None))
            if self.credential_dir is not None:
                self.key_file(name, config).unlink(missing_ok=True)
            if config.token_env and not any(c.token_env == config.token_env for c in servers.values()):
                registry.secrets.pop(config.token_env, None)

    def test(self, name):
        """Connect with the saved settings and report which allowed tools the server still offers."""
        registry = self.registry()
        if name not in registry.servers:
            raise ValueError("No server by that name. See novex mcp list.")
        config = registry.servers[name]
        if config.command:
            offered = set(registry.discover_call(f"{name}__{next(iter(config.tools))}"))
            found = {alias.split("__", 1)[1] for alias in offered}
        else:
            found = {row["name"] for row in self.probe(name=name)}
        allowed = sorted(config.tools)
        return {"name": name, "available": [t for t in allowed if t in found],
                "missing": [t for t in allowed if t not in found]}

    def _apply(self, servers, change):
        """Validate the whole profile with the change, write it, then switch the running registry."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig")) if self.path.exists() else {}
        except ValueError:
            raise ValueError("The profile file is not valid JSON. Fix it before adding servers.") from None
        if not isinstance(raw, dict):
            raise ValueError("The profile file must contain a JSON object.")
        change(raw)
        if not raw.get("servers"):
            raw.pop("servers", None)
        AgentConfig.model_validate(raw)
        registry = self.registry()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        previous = self.path.read_bytes() if self.path.exists() else None
        if previous is not None:
            self.path.with_name(self.path.name + ".bak").write_bytes(previous)
        self._write(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
        try:
            registry.configure(servers)
        except Exception:
            # Keep the file and the running service in agreement.
            if previous is None:
                self.path.unlink(missing_ok=True)
            else:
                self._write(previous.decode("utf-8-sig"))
            raise
        harness = self.harness
        harness.auto_tools = registry.auto_tools
        if isinstance(getattr(harness, "profile", None), dict):
            harness.profile["servers"] = sorted(servers)
        running = getattr(harness, "agent_config", None)
        if running is not None:
            harness.agent_config = running.model_copy(update={"servers": servers})
            harness.release = release_versions(harness.agent_config)
            if getattr(harness, "exporter", None):
                harness.exporter.versions = harness.release

    def _write(self, text):
        fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".config-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        finally:
            Path(temp).unlink(missing_ok=True)
