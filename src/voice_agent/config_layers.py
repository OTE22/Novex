"""Layered settings: user-wide, then the profile, then managed settings an administrator enforces.

    1. defaults                AgentConfig's own defaults
    2. user                    NOVEX_USER_SETTINGS, else NOVEX_HOME/settings.json, shared by every profile
    3. profile                 the profile file (NOVEX_HOME/config.json or --config)
    4. managed                 NOVEX_MANAGED_SETTINGS, else C:/ProgramData/Novex/managed-settings.json on
                               Windows or /etc/novex/managed-settings.json elsewhere; wins over everything

Each layer is a partial AgentConfig object. A later layer replaces a key, except that ``permissions`` rules and
``hooks`` from every layer are kept (a lower layer cannot remove a managed deny rule or hook) and ``servers`` and
``providers`` are merged by name. ``explain`` reports which layer set each key.

Projects add a fifth, per-session layer: a shared folder's ``.novex/settings.json`` may contain only
``permissions``. Its deny and ask rules always apply, because they can only make Novex more careful; its allow
rules apply only after the operator trusts the folder (``novex trust``), as Codex loads project config only
for trusted projects."""
import json
import os
from pathlib import Path

from voice_agent.home import novex_home

LIST_KEYS = {"hooks"}
NAMED_KEYS = {"servers", "providers", "delegation_roles"}
RULE_KINDS = ("deny", "ask", "allow")


def user_path():
    if value := os.environ.get("NOVEX_USER_SETTINGS"):
        return Path(value)
    return novex_home() / "settings.json"


def managed_path():
    if value := os.environ.get("NOVEX_MANAGED_SETTINGS"):
        return Path(value)
    if os.name == "nt":
        return Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Novex" / "managed-settings.json"
    return Path("/etc/novex/managed-settings.json")


def read_layer(path):
    """The JSON object in path, {} when the file is absent; ValueError naming the file otherwise."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"Cannot read settings file {path} ({type(exc).__name__}).") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"Settings file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Settings file {path} must contain a JSON object.")
    return data


def merge(layers):
    """Merge [(name, dict), ...] in order; returns (merged dict, {key: layer that set it})."""
    merged, origin = {}, {}
    for name, data in layers:
        for key, value in data.items():
            if key == "permissions" and isinstance(value, dict):
                current = merged.setdefault("permissions", {})
                for kind in RULE_KINDS:
                    for rule in value.get(kind) or []:
                        bucket = current.setdefault(kind, [])
                        if rule not in bucket:
                            bucket.append(rule)
                            origin[f"permissions.{kind}:{rule}"] = name
                unknown = set(value) - set(RULE_KINDS)
                if unknown:
                    current.update({k: value[k] for k in unknown})  # validation reports them
            elif key in LIST_KEYS and isinstance(value, list):
                merged.setdefault(key, [])
                for item in value:
                    if item not in merged[key]:
                        merged[key].append(item)
                        origin[f"{key}[{len(merged[key]) - 1}]"] = name
            elif key in NAMED_KEYS and isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
                origin.update({f"{key}.{entry}": name for entry in value})
            else:
                merged[key] = value
            origin.setdefault(key, name)
            if key not in ("permissions", *LIST_KEYS):
                origin[key] = name
    return merged, origin


def load(profile_path=None):
    """(AgentConfig, origin map, [(layer, path)]) for this computer's layers around a profile file."""
    from voice_agent.config import AgentConfig
    files = [("user", user_path())]
    if profile_path:
        files.append(("profile", Path(profile_path)))
    files.append(("managed", managed_path()))
    layers = [(name, read_layer(path)) for name, path in files]
    merged, origin = merge(layers)
    try:
        config = AgentConfig.model_validate(merged)
    except ValueError as exc:
        raise ValueError(f"The combined settings are invalid ({', '.join(str(p) for _, p in files)}): {exc}") from exc
    return config, origin, [(name, path) for name, path in files if path.exists()]


def explain(config, origin, files):
    """Lines saying where each configured setting came from, for `novex config explain`."""
    lines = ["Settings files, lowest priority first:"]
    lines += [f"  {name:8} {path}" for name, path in files] or ["  (none; defaults only)"]
    lines.append("Settings and where they come from:")
    for key in sorted(k for k in origin if "." not in k and "[" not in k and ":" not in k):
        value = getattr(config, key, None)
        shown = json.dumps(value.model_dump() if hasattr(value, "model_dump") else value, default=str)
        if len(shown) > 70:
            shown = shown[:67] + "..."
        lines.append(f"  {key:24} {origin[key]:8} {shown}")
    for kind in RULE_KINDS:
        for rule in getattr(config.permissions, kind):
            lines.append(f"  permission {kind:5} {origin.get(f'permissions.{kind}:{rule}', 'profile'):8} {rule}")
    for index, hook in enumerate(config.hooks):
        lines.append(f"  hook {hook.event:18} {origin.get(f'hooks[{index}]', 'profile'):8} "
                     f"{hook.matcher} -> {' '.join(hook.command)[:60]}")
    return lines


def permission_layers(config, origin):
    """[(layer, rules)] for PermissionRules.from_layers, keeping each rule's source layer."""
    by_layer = {}
    for kind in RULE_KINDS:
        for rule in getattr(config.permissions, kind):
            layer = origin.get(f"permissions.{kind}:{rule}", "profile")
            by_layer.setdefault(layer, {k: [] for k in RULE_KINDS})[kind].append(rule)
    return list(by_layer.items())


class ProjectTrust:
    """The folders whose own allow rules the operator accepted, kept in NOVEX_HOME/trusted-projects.json."""

    def __init__(self, path=None):
        self.path = Path(path) if path else novex_home() / "trusted-projects.json"

    @staticmethod
    def key(folder):
        return os.path.normcase(str(Path(folder).resolve()))

    def folders(self):
        data = read_layer(self.path) if self.path.exists() else {}
        return [f for f in data.get("trusted", []) if isinstance(f, str)]

    def trusted(self, folder):
        return self.key(folder) in self.folders()

    def set(self, folder, trusted=True):
        folders = [f for f in self.folders() if f != self.key(folder)]
        if trusted:
            folders.append(self.key(folder))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"trusted": sorted(folders)}, indent=2), encoding="utf-8")
        temporary.replace(self.path)
        return folders


class ProjectSettings:
    """Reads a shared folder's .novex/settings.json for the harness (rules only), honoring project trust."""

    def __init__(self, trust=None):
        self.trust = trust or ProjectTrust()
        self._cache = {}

    def __call__(self, folder):
        path = Path(folder) / ".novex" / "settings.json"
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        trusted = self.trust.trusted(folder)
        cached = self._cache.get(str(path))
        if cached and cached[0] == (stamp, trusted):
            return cached[1]
        try:
            data = read_layer(path)
            from voice_agent.config import PermissionConfig
            rules = PermissionConfig.model_validate(data.get("permissions") or {}).model_dump()
        except ValueError:
            # A broken project file must not loosen anything; it is ignored and the service rules apply.
            return None
        if not trusted:
            rules["allow"] = []
        value = {"permissions": rules, "trusted": trusted}
        self._cache[str(path)] = ((stamp, trusted), value)
        return value
