"""Decide whether a session's standing approval mode grants a proposed confirm-policy call."""
import re


MODES = ("manual", "accept-edits", "plan", "auto")
EDIT_TOOLS = ("__write", "__edit")
# Workspace tools act on the shared folder or the isolated sandbox. Other connectors can reach people and accounts.
WORKSPACE_PREFIXES = ("repo__", "worker__")
LOCAL_COMMAND_TOOLS = {"repo__shell"}
RISKY_COMMAND = re.compile("|".join([
    r"\brm\s+-[a-z]*[rf]", r"\brmdir\b", r"\brd\s+/s", r"\bdel\s+/[sq]", r"\bremove-item\b", r"\bri\s+-r",
    r"\bformat(-volume)?\b", r"\bmkfs", r"\bdd\s+if=", r"\bdiskpart\b", r"\bcipher\s+/w",
    r"\bshutdown\b", r"\brestart-computer\b", r"\bstop-computer\b", r"\breg(\.exe)?\s+(delete|add)\b",
    r"\bset-executionpolicy\b", r"\btakeown\b", r"\bicacls\b", r"\bnet\s+(user|localgroup)\b",
    r"\bsudo\b", r"\brunas\b", r"\bchmod\s+-r", r"\bchown\s+-r",
    r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f|checkout\s+--|rebase|filter-branch|branch\s+-d)",
    r"\b(npm|pnpm|yarn)\s+publish\b", r"\btwine\s+upload\b", r"\buv\s+publish\b",
    r"\b(curl|wget|scp|sftp|ssh|ftp|nc|ncat|telnet)\b", r"\binvoke-(webrequest|restmethod|expression)\b",
    r"\b(iwr|irm|iex)\b", r"\bstart-bitstransfer\b",
    r"\bstop-process\b", r"\btaskkill\b", r"\bkill\s+-9", r"\bpkill\b",
    r":\(\)\s*\{", r">\s*/dev/sd", r"\bsetx\b", r"\$env:path\s*=",
    # Inline code and nested shells hide what they do from this check, so they always ask.
    r"\b(python[0-9.]*|py|node|deno|bun|ruby|perl|php)(\.exe)?\s+(-[a-z]*[ce]\b|-(?=\s|$))", r"-enc(odedcommand)?\b",
    # Installers fetch and run third-party code.
    r"\b(npm|pnpm|yarn|bun)\s+(install|i|add|ci)\b", r"\bpip[0-9.]*(\.exe)?\s+install\b",
    r"\buv\s+(add|sync|pip\s+install|tool\s+install)\b", r"\b(cargo|go|gem)\s+install\b", r"\b(npx|uvx|pipx)\b",
    r"\b(powershell|pwsh|cmd|bash|sh|zsh|wsl)(\.exe)?\s+(-|/c\b)", r"\bstart-process\b", r"\binvoke-command\b",
    r"\bset-content\b.*\$profile", r"\bschtasks\b", r"\bcrontab\b",
]), re.IGNORECASE)
NEXT_MODE = dict(zip(MODES, MODES[1:] + MODES[:1]))


def is_edit(name):
    return name.startswith(WORKSPACE_PREFIXES) and name.endswith(EDIT_TOOLS)


def risky_command(command):
    """Flag destructive, privileged, publishing or network commands that auto mode still asks about."""
    return not isinstance(command, str) or bool(RISKY_COMMAND.search(command))


def standing_approval(state, proposal, local_tools=frozenset()):
    """Return the mode that approves this proposal, or None when the operator must decide.

    local_tools are confirm tools of operator-configured local servers (a test browser, for example)
    that auto mode may run like workspace tools."""
    if proposal["policy"] == "read":
        return "read"
    if state.get("remote_turn"):
        # A request that arrived over the internet never runs an action unattended, whatever the mode.
        return None
    mode = state.get("approval_mode", "manual")
    name = proposal["tool"]
    if mode == "accept-edits" and is_edit(name):
        return mode
    if mode == "auto" and (name.startswith(WORKSPACE_PREFIXES) or name in local_tools):
        if name in LOCAL_COMMAND_TOOLS and risky_command(proposal["arguments"].get("command")):
            return None
        return mode
    return None


def upgrade_mode(state, proposal, local_tools=frozenset()):
    """The weakest stronger mode that would approve this kind of proposal from now on, or None if only a person can."""
    current = "plan" if state.get("plan_mode") else state.get("approval_mode", "manual")
    if current in {"plan", "auto"} or proposal.get("policy") == "read" or state.get("remote_turn"):
        return None
    stronger = ("accept-edits", "auto") if current == "manual" else ("auto",)
    return next((mode for mode in stronger if standing_approval({"approval_mode": mode}, proposal, local_tools)), None)
