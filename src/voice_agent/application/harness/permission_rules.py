"""Deny, ask and allow rules for tool calls, and the one fixed order in which every call is checked.

A rule is ``TOOL`` or ``TOOL(PATTERN)``. TOOL is a glob over tool names (``repo__shell``, ``browser__*``,
``*__delete_*``). PATTERN is a glob over the call's subject: the ``command`` of a shell call, the ``path`` of a
file call, the ``url`` of a navigation, otherwise the arguments as sorted JSON. ``*`` also matches ``/``.
Examples: ``repo__shell(git push*)``, ``repo__edit(src/*)``, ``repo__read(*.env)``.

Order of checks for every proposed call (``review``), as in the Claude Agent SDK:

    1. tool.before hooks          deny stops here; ask or allow is remembered
    2. deny rules                  the call is refused and the model is told why
    3. ask rules (or a hook ask)   a person must decide, whatever the mode
    4. permission mode             manual / accept-edits / auto / plan (standing_approval)
    5. allow rules (or hook allow) approve a confirm-policy call the mode did not
    6. otherwise                   a person decides

Allow rules and allowing hooks never act on remote turns, in plan mode or on read-only sessions, and never on
files under ``.novex``: they widen what runs without asking only where a standing mode could. A grant is
re-checked when the call is dispatched, so removing a rule (or a hook now denying) stops an approved call
that has not started yet. Revision-bound approval is unchanged: a person's decision still names the revision."""
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
import re

from voice_agent.application.harness.hooks import Verdict
from voice_agent.application.harness.permission_modes import standing_approval

KINDS = ("deny", "ask", "allow")
RULE = re.compile(r"^(?P<tool>[A-Za-z0-9_.*?\[\]-]+)(?:\((?P<pattern>.*)\))?$", re.S)
SUBJECT_KEYS = ("command", "path", "url", "file_path", "query")


def parse_rule(text):
    """(tool glob, pattern glob or None); ValueError for anything else."""
    match = RULE.match(text.strip()) if isinstance(text, str) else None
    if not match or len(text) > 500:
        raise ValueError(f"Not a permission rule: {text!r}. Use TOOL or TOOL(PATTERN), e.g. repo__shell(git push*).")
    pattern = match["pattern"]
    return match["tool"], (pattern if pattern not in (None, "", "*") else None)


def subject(arguments):
    """What a rule's pattern is matched against for one call."""
    for key in SUBJECT_KEYS:
        if isinstance(arguments.get(key), str):
            return arguments[key].replace("\\", "/") if key in ("path", "file_path") else arguments[key]
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False)


def matches(rule, proposal):
    tool, pattern = parse_rule(rule)
    if not fnmatchcase(proposal["tool"], tool):
        return False
    return pattern is None or fnmatchcase(subject(proposal.get("arguments") or {}), pattern)


def widening_refused(state, proposal):
    """Why an allow rule or an allowing hook may not approve this call, or "" where it may: the places a
    standing mode could approve."""
    if state.get("remote_turn"):
        return "Allow rules do not apply to remote turns."
    if state.get("plan_mode"):
        return "Allow rules do not apply in plan mode."
    if state.get("read_only"):
        return "Allow rules do not apply to a read-only session."
    path = str((proposal.get("arguments") or {}).get("path", "")).replace("\\", "/").casefold()
    if any(part.rstrip(" .") == ".novex" for part in path.split("/")):
        return "Allow rules do not apply to files under .novex."
    return ""


def widening_allowed(state, proposal):
    return not widening_refused(state, proposal)


@dataclass
class PermissionRules:
    """The effective deny, ask and allow rules and the settings layer each came from."""

    deny: list = field(default_factory=list)
    ask: list = field(default_factory=list)
    allow: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)

    @classmethod
    def from_layers(cls, layers):
        """Merge [(layer name, {"deny": [...], "ask": [...], "allow": [...]}), ...]; every rule is kept once."""
        rules = cls()
        for name, values in layers:
            for kind in KINDS:
                for rule in (values or {}).get(kind) or []:
                    parse_rule(rule)
                    bucket = getattr(rules, kind)
                    if rule not in bucket:
                        bucket.append(rule)
                        rules.sources[(kind, rule)] = name
        return rules

    def with_project(self, values):
        """These rules plus a trusted project's own (.novex/settings.json); the project cannot remove any."""
        merged = PermissionRules.from_layers([("effective", {k: getattr(self, k) for k in KINDS}),
                                              ("project", values)])
        merged.sources = {**merged.sources, **self.sources}
        return merged

    def first(self, kind, proposal):
        return next((rule for rule in getattr(self, kind) if matches(rule, proposal)), None)

    def to_dict(self):
        return {kind: [{"rule": r, "source": self.sources.get((kind, r), "")} for r in getattr(self, kind)]
                for kind in KINDS}


@dataclass(frozen=True)
class Review:
    """The outcome of the ordered checks: deny, ask, or a grant naming what granted it."""

    decision: str  # "deny" | "ask" | "grant"
    grant: str | None = None  # "read", a mode name, "rule" or "hook" when decision == "grant"
    reason: str = ""
    source: str = ""


def review(state, proposal, rules, verdict=Verdict(), local_tools=frozenset()):
    """Apply hooks' verdict, deny rules, ask rules, the mode and allow rules in that order."""
    if verdict.decision == "deny":
        return Review("deny", reason=verdict.reason, source=f"hook {verdict.source}")
    if rule := rules.first("deny", proposal):
        return Review("deny", reason=f"Blocked by the permission rule deny {rule}.", source=rule)
    if verdict.decision == "ask":
        return Review("ask", reason=verdict.reason or "A hook asked for review.", source=f"hook {verdict.source}")
    if rule := rules.first("ask", proposal):
        return Review("ask", reason=f"The permission rule ask {rule} requires review.", source=rule)
    granted = standing_approval(state, proposal, local_tools)
    if granted:
        return Review("grant", granted, source="mode" if granted != "read" else "read")
    if widening_allowed(state, proposal):
        if rule := rules.first("allow", proposal):
            return Review("grant", "rule", reason=f"Allowed by the permission rule allow {rule}.", source=rule)
        if verdict.decision == "allow":
            return Review("grant", "hook", reason=verdict.reason or "Allowed by a hook.", source=verdict.source)
    return Review("ask")
