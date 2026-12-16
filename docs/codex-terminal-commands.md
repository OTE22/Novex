# Codex terminal command comparison

Baseline on December 8, 2026. The local binary identifies itself as `codex-cli 0.171.0`. The first table inventories the public interactive CLI commands in OpenAI's CLI reference. Feature availability varies by build, account and operating system. The second inventory comes from the installed binary's `--help`. Flags, hidden developer commands, plugin-defined commands and desktop-only slash commands are outside these inventories. [OpenAI CLI slash commands](https://developers.openai.com/codex/cli/slash-commands/) · [OpenAI CLI reference](https://developers.openai.com/codex/cli/reference/)

## One name per action (14 December 2026)

The comparison below records how Novex first matched Codex, including its aliases. Since 14 December 2026 every Novex action has exactly one name. A former second name prints the name to use and does nothing else.

| Former name | Use instead |
|---|---|
| `/clear` | `/new` |
| `/agents`, `/resume` without an ID | `/sessions` to list, `/resume ID` to switch |
| `/btw` | `/side` |
| `/quit` | `/exit` |
| `/usage`, `/stats` | `/cost`, and `/context` for context size |
| `/config` siblings `/debug-config`, `/experimental` | `/config` |
| `/daemon` | `/doctor` (same as `novex doctor`) |
| `/apps`, `/mcp verbose` | `/mcp` for servers, `/tools verbose` for schemas |
| `/memories` | `/memory`, `/memory set LABEL TEXT`, `/memory forget LABEL` |
| `/feedback` | `/rate`, and `/diagnostics FILE` for the diagnostics file |
| `/cwd` | `/pwd` |
| `/pets`, `/clean` | `/pet`, `/stop` |
| `novex agents`, `novex a`, `novex e`, `novex queue`, `novex features`, `novex tui --session ID` | `novex list`, `novex apply`, `novex exec`, `novex turn`, `novex debug`, `novex resume ID` |

`/diff` still shows Git changes. The session's own edits are `/edits`. A [unit test](../tests/unit/test_command_names.py) fails if two names lead to the same command again.

## Added after the comparison

| Command | What it does |
|---|---|
| `novex help`, `novex help COMMAND` | `novex --help` groups every shell command by task. `novex help COMMAND` explains one command, each argument and flag, and gives examples to copy. |
| `novex mcp add NAME URL`, `tools`, `allow`, `test`, `remove` | Connect a remote MCP server from the shell: Novex asks for the token, lists the tools and asks which to allow. No restart is needed. This replaces editing the service JSON for remote servers. |
| `novex acp` | Run Novex as an agent inside an editor that speaks the Agent Client Protocol (Zed, JetBrains, Neovim plugins). See the [reference](reference.md#use-novex-in-your-editor-zed-jetbrains-neovim). |
| `/case save`, `/case`, `/case remove ID` | Save the latest request as a test case (`/case save --uses TOOL --contains TEXT`), list cases or remove one; `novex cases run` replays them against the current model. |
| `/attach FILE`, `/attach clear` | Attach up to four images (PNG, JPEG or WebP, 2 MiB each) to the next message. In the web chat, paste, drop or use the image button. |
| `/edits`, `/theme`, `novex tui --demo` | Show this session's edits as diffs, switch the dark or light palette, or preview the terminal without a service. |

A typed message may be up to 32,000 characters, from any client. Spoken turns keep a 2,000-character limit.

## Interactive commands before this change

| Harness status | Commands and scope |
|---|---|
| Available | `/new`, `/resume`, `/compact`, `/exit`, `/quit` |
| Related implementation | `/clear` starts a fresh conversation. `/approve` authorizes the displayed harness proposal. `/skills` lists operator-loaded skills. `/model` inspects configuration. `/status` shows the session state. `/usage` reports session-level provider usage. |
| Missing session commands | `/agents`, `/subagents`, `/rename`, `/archive`, `/delete`, `/fork`, `/side`, `/btw`, `/recap`, `/export`, `/plan`, `/goal` |
| Missing workspace and output commands | `/cd`, `/pwd`, `/cwd`, `/worktree`, `/diff`, `/review`, `/mention`, `/init`, `/copy`, `/raw` |
| Missing configuration and integration commands | `/config`, `/debug-config`, `/permissions`, `/mcp`, `/apps`, `/memories`, `/warnings`, `/daemon`, `/ps`, `/stop`, `/clean` (alias), `/feedback`, `/presets` |
| Missing editor, terminal and platform commands | `/ide`, `/keymap`, `/vim`, `/setup-default-sandbox`, `/plugins`, `/hooks`, `/experimental`, `/import`, `/logout`, `/fast`, `/daybreak`, `/voice`, `/app`, `/statusline`, `/title`, `/theme`, `/pets`, `/pet`, `/tui` |

## Shell commands before this change

| Harness status | Installed `codex` top-level commands |
|---|---|
| Available with the same spelling | `resume` (explicit harness session ID) |
| Related existing entry point | `agents` → `voice-agent list`, `queue` → `voice-agent turn`, `mcp` → `voice-agent tools`, `help` → `voice-agent --help` |
| No same-name command | `exec` (`e`), `review`, `login`, `logout`, `plugin`, `app-server`, `remote-control`, `app`, `completion`, `update`, `doctor`, `sandbox`, `debug`, `apply` (`a`), `archive`, `delete`, `migrate-rollouts`, `migrate-nfs-db`, `unarchive`, `fork`, `cloud`, `exec-server`, `features` |

## Interactive commands after implementation

Of the 64 names in the public CLI table plus the documented `/clean` alias, **56 have a working harness command and nine are deferred**. Some share a name but have a narrower contract, as detailed below. Type `/help codex` for the list inside the terminal.

| Commands | Harness behavior |
|---|---|
| `/new`, `/clear`, `/resume`, `/agents`, `/quit`, `/exit` | Create, switch or leave sessions in the current service. Clear also clears the screen in an interactive terminal. An agent profile lives in a separate service. |
| `/rename NAME`, `/archive`, `/unarchive`, `/delete` | Name or hide an idle session. Find archived sessions with `/sessions archived`, then resume by ID to restore. Deletion requires typing the exact ID. Delete descendants individually first. Linked sessions and unresolved work are protected. Erasure covers this database's transcript, events and artifacts. Content-free receipts reserve old command IDs. Other systems, backups and exported files have independent retention. |
| `/fork`, `/side [QUESTION]`, `/btw [QUESTION]` | Create an independent transcript branch and switch to it. It inherits history, compaction, goal and session restrictions. Usage, attachments, artifact downloads, pending approvals and running work stay with the original. Use `/resume ID` to return. Side questions create ordinary durable sessions. |
| `/plan [PROMPT\|on\|off]`, `/goal [TEXT\|pause\|resume\|clear]`, `/permissions [read-only\|configured]`, `/approve` | Plan mode removes all tools from the harness planning and execution path. A goal supplies a persistent objective on subsequent turns. Pausing a goal suspends its prompt injection. It does not schedule autonomous turns. Permissions can restrict the operator's grants to reads. Approval authorizes the displayed operation and revision. |
| `/status`, `/usage`, `/compact`, `/recap`, `/warnings` | Inspect the session, main-agent usage, recent messages, pending work and recorded failures. Recap shows the latest four user/assistant messages. Compaction checkpoints completed exchanges. Account-level limits and child usage require additional provider accounting. |
| `/model [NAME]`, `/mcp [verbose]`, `/apps`, `/config`, `/debug-config`, `/experimental`, `/daemon` | Inspect configured models, tool schemas, MCP connector names, enabled features and service health. Use `/models` to browse providers. Selecting a model changes the **service-wide** primary. Experimental features are reported from service configuration. Daemon reports liveness and readiness. |
| `/memories`, `/skills`, `/subagents` | Inspect or edit owner-scoped preferences with `/memories set LABEL TEXT` and `/memories forget LABEL`. List active operator skills and child research phases. Child workers publish results to their parent session and have no separate interactive chat. |
| `/knowledge`, `/knowledge status`, `/knowledge search WORDS`, `/knowledge explain`, `/knowledge rebuild` | Inspect local cache coverage, search skills and project knowledge, explain the last model selection or refresh visible vectors. Available to the local operator. |
| `/cd DIR`, `/pwd`, `/cwd`, `/worktree NEW_DIR`, `/init` | Select a workspace on the **terminal client's machine**. Worktree creates a detached checkout of HEAD. Init creates a new AGENTS.md scaffold. Use a mention to supply that file to this harness. The service and sandbox keep their own working directories. |
| `/diff [PATH]`, `/review [PATH]`, `/mention FILE` | Inspect staged and unstaged changes and untracked filenames. Review sends the selected diff through the normal turn API. Mention attaches one UTF-8 file from the selected workspace to the next ordinary turn, and `/mention --clear` detaches it. An oversized prompt is rejected before submission. |
| `/export FILE`, `/copy`, `/feedback FILE`, `/presets` | Export a Markdown transcript to a new file, copy the latest completed assistant reply using the OS clipboard, or save a local diagnostic report. Diagnostic files stay on the client. Prompt presets support save, run and remove. |
| `/rate`, `/feedback`, `/reflect`, `/learning` | Rate the latest session outcome, inspect observed evidence and see recent scoped ratings. An optional explanation is discarded after classification. |
| `/learn`, `/improvements`, `/regressions`, `/rollback ID` | [Review a lesson](learning.md), run its isolated Docker checks, approve or reject a version, inspect recurring issues and retire active guidance. |
| `/ps [ID]`, `/stop ID`, `/clean ID` | List background MCP sandbox handles recorded in this session, query one through its job-status tool, or propose cancellation through its confirmation-gated cancel tool. When several jobs exist, choose the target explicitly. OS terminal processes are outside this registry. |
| `/voice` | Print a link to the current session's authenticated browser voice controls. The user activates the microphone in the browser. Credentials stay out of the URL. |
| `/raw`, `/theme`, `/title TEXT`, `/statusline`, `/tui`, `/vim`, `/keymap`, `/pets`, `/pet` | Control terminal output, status colors/fields, title, alternate-screen mode, Vim editing, read-only inspection shortcuts and text companions. Examples include `/theme dark`, `/statusline session revision`, `/tui fullscreen`, `/vim on`, `/keymap bind c-g /cost` and `/pet cat`. Display settings, shortcuts and presets live in the client's SQLite preferences under `VOICE_AGENT_CLIENT_DATA` or `~/.novex/memory`. |
| **Deferred** · `/ide`, `/setup-default-sandbox`, `/plugins`, `/hooks`, `/import`, `/logout`, `/fast`, `/daybreak`, `/app` | These need an editor bridge, Codex platform component, trusted extension runtime, external data importer or account/provider integration. Entering any of them explains its dependency. |

## Shell commands after implementation

**17 of 28 top-level names** have harness equivalents. Use `novex help COMMAND` for exact arguments.

| Commands | Harness behavior |
|---|---|
| `exec` (`e`), `review` | Submit a prompt or local diff and wait for the durable outcome. Exit codes are 0 for completion, 2 for a pending approval and 1 for failure. The JSON receipt identifies the session. Supply `--command-id KEY` to recover the same run. `exec resume ID PROMPT --revision N`, `exec fork ID PROMPT --revision N` and `exec review [PATH]` are supported. |
| `agents`, `resume`, `queue`, `fork`, `archive`, `unarchive`, `delete` | List sessions, reopen one, steer it, branch it or manage its lifecycle. Mutating commands require the observed revision. Delete also requires `--confirm-id ID`. |
| `mcp`, `features`, `debug`, `doctor` | Inspect discovered tools, list configured connectors, filter by server, view model and service configuration, or check service liveness and readiness. |
| `apply` (`a`), `sandbox` | Apply a unified Git patch from a session's latest assistant response to the terminal checkout. Use `--check` first for a dry run. `sandbox SERVER FILE` submits Python through the configured MCP worker for approval and uses the harness turn-size limit. |
| `completion`, `help` | Generate top-level completion for Bash, Zsh, Fish or PowerShell. Display general or per-command help without credentials. |
| **Deferred** · `login`, `logout`, `plugin`, `app-server`, `remote-control`, `app`, `update`, `migrate-rollouts`, `migrate-nfs-db`, `cloud`, `exec-server` | These depend on Codex identity, installation/update channels, native service protocols, cloud infrastructure or Codex-specific storage. Normal harness interactions continue through the shared service. |

### Nested commands reported by the installed Windows CLI

| Parent | Subcommands | Native harness coverage |
|---|---|---|
| `exec` | `resume`, `fork`, `review` | All three have harness equivalents. |
| `mcp` | `list`, `get`, `add`, `remove`, `login`, `logout` | `novex mcp list`, `tools`, `add`, `allow`, `test` and `remove` are available. Login and logout belong to the external provider. |
| `debug` | `models`, `app-server`, `prompt-input` | Models is available. Codex wire-level diagnostics are deferred. |
| `features` | `list`, `enable`, `disable` | List is available. Provider and service feature settings come from deployment configuration. |
| `login`, `sandbox`, `debug app-server`, `exec-server` | Respectively `status`, `uninstall`, `send-message-v2`, `forward` | Native Codex management operations are deferred. |
| `plugin`, `plugin marketplace` | `add`, `list`, `marketplace`, `remove` · marketplace `add`, `list`, `upgrade`, `remove` | Deferred. |
| `app-server`, `app-server daemon` | `daemon`, `proxy`, `generate-ts`, `generate-json-schema` · daemon `bootstrap`, `start`, `restart`, `update`, `enable-remote-control`, `disable-remote-control`, `stop`, `version` | Deferred. |
| `remote-control`, `cloud` | Remote control `start`, `stop`, `pair` · cloud `exec`, `status`, `list`, `apply`, `diff` | Deferred. |
