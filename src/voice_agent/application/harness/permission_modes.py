"""Decide whether a session's standing approval mode grants a proposed confirm-policy call."""
from urllib.parse import urlsplit

MODES = ("manual", "accept-edits", "plan", "auto")
EDIT_TOOLS = {"repo__write", "repo__edit", "worker__write", "worker__edit"}
EXECUTION_TOOLS = {"worker__run_python", "worker__start_python", "worker__bash", "worker__cancel_job"}
NEXT_MODE = dict(zip(MODES, MODES[1:] + MODES[:1]))


def is_edit(name):
    return name in EDIT_TOOLS


def risky_command(command):
    """Only exact informational commands have standing approval. Scripts and compound commands ask."""
    return not isinstance(command, str) or command not in ("git --version", "pwd")


def standing_approval(state, proposal, local_tools=frozenset()):
    """Grant one known operation at its registered boundary, or require an individual decision."""
    if proposal["policy"] == "read":
        return "read"
    if state.get("remote_turn") or state.get("plan_mode") or state.get("read_only"):
        return None
    mode = state.get("approval_mode", "manual")
    if mode not in {"accept-edits", "auto"}:
        return None
    name = proposal["tool"]
    if name.startswith("knowledge__") or state.get("compiled_selection", {}).get("pages"):
        return None
    boundary = proposal.get("boundary")
    if name in EXECUTION_TOOLS or name in {"wiki__propose", "wiki__promote"} or boundary in {"network", "modal"}:
        return None
    if name == "repo__verify" and boundary == "docker":
        review = proposal.get("verification") or {}
        if (set(proposal["arguments"]) == {"check"} and review.get("network") is False
                and review.get("setup") is False):
            return mode
        return None
    if name.startswith("repo__"):
        if boundary != "checkout":
            return None
        path = proposal["arguments"].get("path", "").replace("\\", "/").casefold()
        if any(part.rstrip(" .") == ".novex" for part in path.split("/")):
            return None
        if is_edit(name) or (mode == "auto" and name == "repo__shell"
                             and not risky_command(proposal["arguments"].get("command"))):
            return mode
        return None
    if name.startswith("worker__"):
        if boundary == "sandbox" and (is_edit(name) or (name == "worker__cd" and mode == "auto")):
            return mode
        return None
    if name.endswith(("__browser_navigate", "__navigate_page")):
        try:
            url = urlsplit(proposal["arguments"].get("url", ""))
            if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                    or url.username is not None or url.password is not None):
                return None
        except (TypeError, ValueError):
            return None
    if mode == "auto" and name in local_tools and boundary in {"local process", "external", None}:
        return mode
    return None


def upgrade_mode(state, proposal, local_tools=frozenset()):
    """The weakest stronger mode that would approve this kind of proposal from now on, or None if only a person can."""
    current = "plan" if state.get("plan_mode") else state.get("approval_mode", "manual")
    if current in {"plan", "auto"} or proposal.get("policy") == "read" or state.get("remote_turn"):
        return None
    stronger = ("accept-edits", "auto") if current == "manual" else ("auto",)
    return next((mode for mode in stronger if standing_approval({"approval_mode": mode}, proposal, local_tools)), None)
