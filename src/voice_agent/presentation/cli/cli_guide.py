"""Plain-language help for every shell command, written for people who never read the source."""
import argparse

INTRO = """\
Novex is a coding and research agent. It runs as a small service on your
computer (started for you when needed) and you talk to it from this terminal,
from the web workspace, or from scripts.

Run `{prog}` with no command to open the interactive terminal. Inside it,
type / to see the in-chat commands (/help lists them with examples)."""

GROUPS = (
    ("Start and chat", ("tui", "resume", "web", "exec", "review", "acp")),
    ("Sessions", ("list", "show", "start", "turn", "approve", "skip", "cancel", "reconcile",
                  "end", "compact", "events", "fork", "archive", "unarchive", "delete", "apply")),
    ("Models and tools", ("models", "model", "tools", "sandbox", "cases")),
    ("MCP servers (remote tools)", ("mcp",)),
    ("Knowledge and skills", ("knowledge", "skills")),
    ("Setup and service", ("init", "home", "doctor", "debug", "serve", "migrate-home")),
    ("Settings and policy", ("config", "trust", "rules")),
    ("Integrations", ("app-server", "protocol")),
    ("Shell", ("help", "completion")),
)

FIRST_STEPS = """\
First steps:
  {prog} init                      create ~/.novex (token, profile, data folder)
  {prog} models                    see which model providers you can use
  {prog}                           open the terminal and start chatting
  {prog} help mcp                  full help, arguments and examples for one command

Words in CAPITALS are values you fill in. SESSION is a session ID: run
`{prog} list` to see yours. Most commands print JSON so scripts can read them."""

# name: (one-line summary, longer explanation, examples)
GUIDE = {
    "tui": ("open the interactive terminal (the default)",
            "Opens the chat terminal in a new session. The folder you run it from is shared\n"
            "read-only with the agent, so it can read your project; edits always ask first.\n"
            "Running `{prog}` with no command does the same thing.",
            ["{prog} tui", "{prog} tui --no-share", "{prog} tui --demo", "{prog} tui --demo --fast --theme light"]),
    "resume": ("reopen an earlier session in the terminal",
               "Continues a session where you left it, with its full history.",
               ["{prog} list", "{prog} resume 3e04068b45da"]),
    "web": ("open the web workspace, already signed in",
            "Opens the browser workspace with a single-use sign-in link that expires after\n"
            "five minutes. Use --qr to continue on a phone.",
            ["{prog} web", "{prog} web 3e04068b45da", "{prog} web --qr", "{prog} web --print"]),
    "exec": ("run one prompt without the terminal and print the result",
             "Starts a session, sends the prompt, waits for the answer and prints it. Useful\n"
             "in scripts. If the agent needs your approval it stops and tells you how to\n"
             "continue. Forms:\n"
             "  exec PROMPT                                new session\n"
             "  exec resume SESSION PROMPT --revision N    continue an existing session\n"
             "  exec fork SESSION PROMPT --revision N      copy a session, continue the copy\n"
             "  exec review [PATH]                         review your uncommitted Git changes",
             ['{prog} exec "summarize README.md"',
              '{prog} exec resume 3e04068b45da "now add tests" --revision 7',
              "{prog} exec review src/", '{prog} exec "list TODOs" --timeout 300']),
    "config": ("show the combined settings and which file each one came from",
               "Novex reads settings in layers, lowest priority first: user-wide settings\n"
               "(NOVEX_HOME/settings.json), the profile (NOVEX_HOME/config.json or --config), then managed\n"
               "settings an administrator enforces (NOVEX_MANAGED_SETTINGS, else\n"
               "C:/ProgramData/Novex/managed-settings.json or /etc/novex/managed-settings.json). Later layers\n"
               "win, except that permission rules and hooks from every layer all apply. Operations:\n"
               "  explain                 list each setting, its value and its layer (default)",
               ["{prog} config", "{prog} config explain --config work.json"]),
    "trust": ("let a project's own allow rules apply",
              "A shared folder may contain .novex/settings.json with permission rules. Its deny and ask\n"
              "rules always apply, because they only make Novex more careful. Its allow rules (which let\n"
              "calls run without asking) apply only after you trust the folder with this command.",
              ["{prog} trust", "{prog} trust C:/code/app", "{prog} trust --remove C:/code/app"]),
    "rules": ("check how a tool call would be decided by hooks, rules and the mode",
              "Rules look like repo__shell(git push*) or browser__*; the part in brackets is matched against\n"
              "the call's command, path or URL. Every call is checked in this order: tool.before hooks,\n"
              "deny rules, ask rules, the permission mode, allow rules, then a person. Operations:\n"
              "  check TOOL [JSON]       show each check and the result, without running anything",
              ["{prog} rules check repo__shell '{{\"command\": \"git push\"}}'",
               "{prog} rules check repo__edit '{{\"path\": \"src/app.py\"}}' --mode accept-edits"]),
    "app-server": ("serve the Novex protocol on standard input and output",
                   "For programs that embed Novex (editor extensions, scripts, other agents). Messages are\n"
                   "JSON-RPC 2.0, one per line: initialize, thread/start, thread/list, thread/read,\n"
                   "thread/subscribe, turn/start, turn/interrupt, approval/respond and mode/set, plus\n"
                   "notifications such as item/completed and approval/requested. It drives the running service,\n"
                   "so sessions also appear everywhere else. The same protocol is served on the\n"
                   "/protocol WebSocket of the service. `{prog} protocol schema` writes its JSON Schema.",
                   ["{prog} app-server"]),
    "protocol": ("write the JSON Schema of the Novex protocol",
                 "Writes novex-protocol.schema.json describing every method, item and notification of\n"
                 "the current protocol version, for generating typed clients.",
                 ["{prog} protocol schema --out schema"]),
    "acp": ("let an editor (Zed, JetBrains, Neovim...) run Novex in its agent panel",
            "Speaks the Agent Client Protocol on standard input and output. You do not run this yourself: add it\n"
            "to your editor's agent settings and the editor starts it. Sessions, approvals, modes and the Docker\n"
            "test check work as in the terminal, and the sessions also appear in `{prog} list` and the web\n"
            "workspace. Zed settings.json:\n"
            '  "agent_servers": {{ "Novex": {{ "command": "{prog}", "args": ["acp"] }} }}',
            ["{prog} acp", "{prog} acp --timezone Europe/Paris"]),
    "review": ("ask the agent to review your uncommitted Git changes",
               "Sends `git diff` of the current folder (or only PATH) to a fresh session and\n"
               "prints the review. Nothing is changed.",
               ["{prog} review", "{prog} review src/app.py"]),
    "list": ("list your sessions with their IDs",
             "Shows your sessions, newest first, as JSON. Copy an ID from here into the\n"
             "other session commands.",
             ["{prog} list", "{prog} list --archived"]),
    "show": ("show a session's full state, including its revision number",
             "Prints the session as JSON: messages, pending approval, status and\n"
             "\"revision\". Commands that change a session need that revision number.",
             ["{prog} show 3e04068b45da"]),
    "start": ("create a new empty session and print its ID",
              "Creates a session without sending anything. Use `turn` to send it a message.",
              ["{prog} start", "{prog} start --timezone Europe/Paris"]),
    "turn": ("send a message to a session",
             "Queues TEXT as your next message. The agent works in the background; follow it\n"
             "with `events` or `show`.",
             ['{prog} turn 3e04068b45da "explain src/main.py" --revision 4']),
    "approve": ("allow the action the agent is waiting on",
                "When the agent proposes an edit, command or external call, it pauses for\n"
                "approval. This allows exactly the proposal shown at that revision.",
                ["{prog} approve 3e04068b45da --revision 9"]),
    "skip": ("decline the waiting action but let the agent continue",
             "The agent is told the action was skipped and carries on without it.",
             ["{prog} skip 3e04068b45da --revision 9"]),
    "cancel": ("decline the waiting action and stop the current task",
               "Nothing pending is run and the task ends.",
               ["{prog} cancel 3e04068b45da --revision 9"]),
    "reconcile": ("acknowledge an action whose outcome is uncertain",
                  "After a restart interrupted an action, the session is marked \"uncertain\".\n"
                  "Check the real result yourself (the file, worker or provider), then run this.\n"
                  "It never repeats the action; send a new message for further work.",
                  ["{prog} reconcile 3e04068b45da --revision 12"]),
    "end": ("close a session",
            "Marks the session finished. Its history stays readable.",
            ["{prog} end 3e04068b45da --revision 15"]),
    "compact": ("shrink a long session's context by summarizing older turns",
                "Use when a session is close to the model's context limit.",
                ["{prog} compact 3e04068b45da --revision 15"]),
    "events": ("print a session's event journal",
               "Every step the agent took (tool calls, approvals, answers) as JSON. Use\n"
               "--after with the last number you saw to get only new events.",
               ["{prog} events 3e04068b45da", "{prog} events 3e04068b45da --after 40"]),
    "fork": ("copy an idle session into a new one",
             "Lets you try another direction without changing the original.",
             ["{prog} fork 3e04068b45da --revision 15"]),
    "archive": ("hide an idle session from the normal list",
                "Archived sessions appear with `list --archived` and can be restored.",
                ["{prog} archive 3e04068b45da --revision 15"]),
    "unarchive": ("restore an archived session",
                  "Moves the session back into the normal list.",
                  ["{prog} unarchive 3e04068b45da --revision 15"]),
    "delete": ("permanently erase an idle session",
               "Cannot be undone. Type the session ID twice to confirm.",
               ["{prog} delete 3e04068b45da --revision 15 --confirm-id 3e04068b45da"]),
    "apply": ("apply the patch from a session's latest answer to this folder",
              "If the agent's last answer contains a unified Git patch, applies it to the\n"
              "current checkout. Use --check first to test without changing files.",
              ["{prog} apply 3e04068b45da --check", "{prog} apply 3e04068b45da"]),
    "models": ("list model providers, or the models one provider offers",
               "Without PROVIDER, lists providers and whether a key is set. With PROVIDER,\n"
               "lists its models and published prices.",
               ["{prog} models", "{prog} models nvidia", "{prog} models openrouter --search kimi"]),
    "model": ("show or change the main model",
              "Without SELECTION, prints the current model and fallbacks. With SELECTION,\n"
              "switches the whole service to that model.",
              ["{prog} model", "{prog} model openrouter/moonshotai/kimi-k2.5"]),
    "tools": ("list the tools the agent may use",
              "Shows every tool with its policy: read (runs freely) or confirm (asks first).",
              ["{prog} tools"]),
    "sandbox": ("run a Python file on an approved sandbox server",
                "Sends FILE to SERVER's run_python tool through a normal approval, and prints\n"
                "the result. The server must be configured and its tool allowed.",
                ["{prog} sandbox worker script.py", "{prog} sandbox worker job.py --timeout 300"]),
    "cases": ("re-run the requests you saved as test cases",
              "After a request that went wrong, type /case save in the chat (with what a good\n"
              "answer does, e.g. --uses repo__verify or --contains TEXT). This command replays\n"
              "every saved case against your current model and settings, in a throwaway copy of\n"
              "the files each case saved, and says which pass, which broke and which were fixed\n"
              "since their last run. It uses real model calls. Operations:\n"
              "  list                    show saved cases and their last result (default)\n"
              "  run                     run them all and wait for the results\n"
              "  remove ID               delete one saved case",
              ["{prog} cases", "{prog} cases run", "{prog} cases remove case-1a2b3c4d5e6f"]),
    "mcp": ("connect remote MCP servers that give the agent new tools",
            "An MCP server is a web service that offers tools (search, tickets, databases...).\n"
            "Operations:\n"
            "  list                    show connected servers (default)\n"
            "  tools NAME              show the tools a server allows\n"
            "  add NAME URL            connect a server; you pick which tools to allow\n"
            "  allow NAME              change which of its tools are allowed\n"
            "  test NAME               check the server answers with your token\n"
            "  remove NAME             disconnect it and forget its token\n"
            "NAME is your short label (lowercase, e.g. github); its tools appear to the agent\n"
            "as NAME__tool. Tokens are stored encrypted, never in the profile file. Changes\n"
            "apply at once, without a restart.",
            ["{prog} mcp", "{prog} mcp add github https://api.example.com/mcp",
             "{prog} mcp add docs https://docs.example.com/mcp --no-token --allow all",
             "{prog} mcp add work https://work.example.com/mcp --read search,get --confirm create",
             "{prog} mcp tools github", "{prog} mcp allow github", "{prog} mcp test github",
             "{prog} mcp remove github"]),
    "knowledge": ("build and search a knowledge base from this project's files",
                  "Compiles documents into searchable notes the agent can cite. Common actions:\n"
                  "  status              what has been compiled (default)\n"
                  "  init                start a knowledge base for this folder\n"
                  "  ingest PATH         add files or a folder\n"
                  "  search QUERY        find notes\n"
                  "  read ID / related ID   open a note / notes linked to it\n"
                  "  jobs, cancel, retry   follow and manage ingestion jobs\n"
                  "  remember TEXT       save a fact you want kept\n"
                  "  gaps, explain, rebuild, rebuild-index, delete, share, convert, inspect, resolve",
                  ["{prog} knowledge init", "{prog} knowledge ingest docs/",
                   '{prog} knowledge search "refund policy"', "{prog} knowledge jobs"]),
    "skills": ("list, add or remove skills (packaged instructions for the agent)",
               "Without an action, lists loaded skills. `add` takes a folder or GitHub URL and\n"
               "scans it with SkillSpector before installing; risky skills are refused.",
               ["{prog} skills", "{prog} skills add https://github.com/owner/repo/tree/main/my-skill",
                "{prog} skills scan ./my-skill", "{prog} skills remove my-skill",
                "{prog} skills add ./team-skill --project"]),
    "init": ("create the Novex home folder (~/.novex) once",
             "Creates the access token, profile, data folder and bundled skills. Afterwards,\n"
             "put your model provider's API key in ~/.novex/.env.",
             ["{prog} init", "{prog} init --project"]),
    "home": ("show where Novex keeps its files",
             "Prints the shared home and the private storage folder for a project.",
             ["{prog} home", "{prog} home ../other-project"]),
    "doctor": ("check that the service is running and ready",
               "Reports liveness and readiness (and the public URL when one is set). Exits\n"
               "with an error code when a check fails.",
               ["{prog} doctor"]),
    "debug": ("print the service configuration",
              "Shows the active profile as JSON; `models` prints only the model chain.",
              ["{prog} debug", "{prog} debug models"]),
    "serve": ("run the service yourself (normally started automatically)",
              "Starts the API and agent worker in this window. Most people never need this:\n"
              "other commands start the service when it is not running.",
              ["{prog} serve", "{prog} serve --port 9000 --no-access-log"]),
    "migrate-home": ("move data from an old checkout into the Novex home",
                     "Previews what would be copied. Stop the service, then add --apply to copy.",
                     ["{prog} migrate-home ../old-checkout", "{prog} migrate-home ../old-checkout --apply"]),
    "help": ("show help for all commands or one command",
             "Without COMMAND, prints this overview. With COMMAND, prints what it does, every\n"
             "argument and examples.",
             ["{prog} help", "{prog} help mcp", "{prog} mcp --help"]),
    "completion": ("print a script that adds tab completion to your shell",
                   "Add the output to your shell profile to complete command names with Tab.",
                   ["{prog} completion powershell >> $PROFILE", "{prog} completion bash >> ~/.bashrc"]),
}

SESSION = "session ID, as shown by `{prog} list`"
REVISION = ("the session's current revision number, the \"revision\" field of `{prog} show SESSION`;\n"
            "the command is refused if the session changed since, so you never act on an old view")
COMMAND_ID = ("any unique label for this request; repeating the command with the same label after a\n"
              "network error never runs it twice (default: a new random label)")
TIMEZONE = "your time zone, e.g. Europe/Paris, so the agent sees correct local dates (default UTC)"
TIMEOUT = "seconds to wait for the answer before giving up (default 120)"


class Formatter(argparse.RawDescriptionHelpFormatter):
    """Keep the hand-wrapped descriptions and examples, and show defaults nowhere else."""


def overview(prog):
    """The root help text: what Novex is, commands grouped by task, and first steps."""
    width = max(len(name) for name in GUIDE) + 2
    lines = []
    for title, names in GROUPS:
        lines.append(title + ":")
        lines.extend(f"  {name:<{width}}{GUIDE[name][0]}" for name in names)
        lines.append("")
    lines.append(FIRST_STEPS.format(prog=prog))
    return "\n".join(lines)


def details(name, prog):
    """Keyword arguments for a subparser: summary, explanation and examples."""
    summary, text, examples = GUIDE[name]
    sample = "\n".join("  " + line.format(prog=prog) for line in examples)
    return {"description": f"{summary[0].upper()}{summary[1:]}.\n\n{text.format(prog=prog)}",
            "epilog": "Examples:\n" + sample, "formatter_class": Formatter}
