"""Local commands for settings and policy: explain layered settings, trust projects, check permission rules
and write the protocol schema. They read this computer's files and never contact the service."""
import json
from pathlib import Path

from voice_agent.home import novex_home


def profile_path(value=None):
    if value:
        return Path(value)
    default = novex_home() / "config.json"
    return default if default.exists() else None


def config_explain(profile=None):
    from voice_agent.config_layers import explain, load
    config, origin, files = load(profile_path(profile))
    return "\n".join(explain(config, origin, files))


def trust(folder, remove=False):
    from voice_agent.config_layers import ProjectTrust
    trusted = ProjectTrust()
    path = Path(folder).resolve()
    if not path.is_dir():
        raise ValueError(f"Not a folder: {path}")
    trusted.set(path, not remove)
    if remove:
        return f"No longer trusted: {path}. Its .novex/settings.json allow rules are ignored; deny and ask rules still apply."
    return (f"Trusted: {path}. Its .novex/settings.json allow rules now apply to sessions sharing it, "
            "after the service rules and modes. Undo with: novex trust --remove " + str(path))


def rules_check(tool, arguments="{}", folder=None, mode="manual", profile=None, run_hooks=False):
    """Explain how a call would be decided, check by check, without running it."""
    from voice_agent.application.harness.hooks import CommandHook, HookBus, Verdict
    from voice_agent.application.harness.permission_rules import KINDS, PermissionRules, review, widening_refused
    from voice_agent.config_layers import ProjectSettings, load, permission_layers
    config, origin, _ = load(profile_path(profile))
    try:
        values = json.loads(arguments)
    except ValueError as exc:
        raise ValueError(f"Arguments must be a JSON object: {exc}") from None
    if not isinstance(values, dict):
        raise ValueError("Arguments must be a JSON object.")
    rules = PermissionRules.from_layers(permission_layers(config, origin))
    folder = Path(folder or Path.cwd()).resolve()
    project = ProjectSettings()(folder)
    if project:
        rules = rules.with_project(project["permissions"])
    boundary = "checkout" if tool.startswith("repo__") else None
    policy = "read" if tool in {"repo__read", "repo__list", "repo__search", "repo__ls"} else "confirm"
    proposal = {"tool": tool, "arguments": values, "policy": policy, "boundary": boundary, "id": "check"}
    state = {"id": "check", "approval_mode": mode if mode != "plan" else "manual", "plan_mode": mode == "plan",
             "shared_path": {"kind": "folder", "path": str(folder)}}
    verdict = Verdict()
    lines = [f"Call: {tool} {json.dumps(values)}  (mode {mode}, folder {folder})"]
    if run_hooks:
        bus = HookBus()
        for number, hook in enumerate(config.hooks, 1):
            bus.on(hook.event, CommandHook(hook.command, hook.timeout), matcher=hook.matcher, name=str(number))
        verdict = bus.decide({"event": "tool.before", **{"session": "check", "tool": tool, "arguments": values,
                                                        "mode": mode, "folder": str(folder)}})
        lines.append(f"1. hooks:        {verdict.decision or 'no opinion'} {verdict.reason}".rstrip())
    else:
        count = sum(1 for h in config.hooks if h.event == "tool.before")
        lines.append(f"1. hooks:        {count} tool.before hook(s) not run (add --hooks to run them)")
    for kind in KINDS:
        hit = rules.first(kind, proposal)
        lines.append(f"   {kind} rule:  {hit + '  (' + rules.sources.get((kind, hit), 'project') + ')' if hit else 'none'}")
    if project:
        lines.append(f"   project settings: {'trusted' if project['trusted'] else 'not trusted (allow rules ignored)'}")
    outcome = review(state, proposal, rules, verdict, frozenset())
    decision = {"deny": "DENIED", "ask": "ASKS a person",
                "grant": f"RUNS without asking (granted by {outcome.grant})"}[outcome.decision]
    reason = outcome.reason
    if outcome.decision == "ask" and not reason and (rules.first("allow", proposal) or verdict.decision == "allow"):
        reason = widening_refused(state, proposal)
    lines.append(f"Result: {decision}. {reason}".rstrip())
    lines.append("Note: the tool's own policy and boundary come from its server; this check assumes "
                 f"policy={policy}, boundary={boundary}.")
    return "\n".join(lines)


def protocol_schema(out):
    from voice_agent.presentation.protocol.models import schema
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    document = schema()
    (folder / "novex-protocol.schema.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
    return f"Wrote the Novex protocol {document['protocolVersion']} schema to {folder / 'novex-protocol.schema.json'}"


def app_server(request):
    """Serve the protocol on stdin/stdout through the service's HTTP API until stdin closes."""
    import asyncio
    import sys
    from voice_agent.presentation.protocol.handler import HttpBackend, ProtocolConnection, serve_stdio

    async def main():
        loop = asyncio.get_running_loop()

        async def reader():
            return await loop.run_in_executor(None, sys.stdin.readline)

        async def writer(text):
            sys.stdout.write(text)
            sys.stdout.flush()

        await serve_stdio(ProtocolConnection(HttpBackend(request), "local"), reader, writer)

    asyncio.run(main())
