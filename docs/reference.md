# Novex reference

Every command, setting and integration in detail. New to Novex? Start with the [guided README](../README.md), which builds the system up from first principles.

Novex is a tool-driven agent with CLI, interactive terminal, FastAPI, web and voice interfaces. Ask “What’s on my calendar tomorrow?” and the model selects a tool advertised by your external connector. That connector owns the calendar, account authorization and event semantics. Adding another business system uses the same registry.

See [Project knowledge](knowledge.md) for private, approval-gated imports, citations, reviewed findings,
and recovery. Run `novex knowledge status` in a project or type `/knowledge` in the terminal.

Use `/rate` or the web feedback card to rate a session. Review proposed lessons with `/improvements`.
See [Session feedback and reviewed learning](learning.md) for isolated tests, approval and rollback.

## Install

Install Novex once and use it from any folder, like Claude Code or Codex. The installer adds [uv](https://docs.astral.sh/uv/) if it is missing, installs Novex and [NVIDIA SkillSpector](https://github.com/NVIDIA/skillspector) as uv tools, and runs `novex init`:

```powershell
# Windows
irm https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.ps1 | iex
```

```sh
# macOS or Linux
curl -LsSf https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.sh | sh
```

Other ways to get the same command:

| Method | Command |
|---|---|
| uv | `uv tool install --python 3.12 git+https://github.com/OTE22/Novex.git`, then `novex init` |
| npx (Node.js 18 or newer, needs uv) | `npx github:OTE22/Novex init`, then `npx github:OTE22/Novex web` |
| pipx | `pipx install git+https://github.com/OTE22/Novex.git`, then `novex init` |

These install from GitHub, so they get what is pushed to the `main` branch. Update with `uv tool upgrade voice-agent-harness`. To try a fork or a local checkout, set `NOVEX_SOURCE`, for example `$env:NOVEX_SOURCE = "E:\DECODE-AGENT"`.

`novex init` creates the Novex home, `~/.novex` (set `NOVEX_HOME` to move it). By default, your projects share this folder under your user account.

| Path | Contents |
|---|---|
| `.env` | A new random `VOICE_AGENT_TOKEN` and your model API keys. Keep it private. |
| `config.json` | Your profile: model, tools, permissions. It starts with file browsing and editing on. |
| `data/` | Session database, checkpoints, sandbox journals and MCP workspaces |
| `credentials/` | Provider keys saved through the model picker |
| `memory/` | Terminal preferences and presets. Actor memory stays in the session database. |
| `sessions/`, `logs/`, `evaluations/` | Session summaries, runtime logs and evaluation reports |
| `wiki/` | Knowledge available across projects |
| `projects/<name>-<id>/wiki/` | Private project knowledge keyed to the canonical folder path |
| `skills/` | Skills used in every project, starting with the bundled ones |

Run `novex init` again at any time: it creates only what is missing and never overwrites your files.

Add your provider's API key to `~/.novex/.env` (open the file and paste it there), then run Novex in any project folder:

```powershell
cd C:\code\my-app
novex            # chat in the terminal
novex web        # open the web workspace, already signed in
novex web --qr   # show a QR code to open it on your phone
```

The service starts in the background the first time. One service serves every folder: each chat works on the folder it was started in, and the model reads and edits files there with your approval, depending on the permission mode.

Installed, editable and source launches use the same home. Run `novex home` to see the home and private project path. Set `NOVEX_HOME` before launching to choose a different home. A folder's `.env` is never discovered automatically.

### Migrating a legacy source checkout

Run the preview **before** running `novex init` in a new home. Use a trusted checkout containing the original `.env` and `.voice-agent/harness.sqlite3`. Existing home skills are preserved. Any conflicting destination files stop the migration.

```powershell
novex migrate-home E:\DECODE-AGENT
# Once the old service and sandbox worker are idle and stopped
novex migrate-home E:\DECODE-AGENT --apply
novex home
novex
```

The importer snapshots SQLite journals including committed WAL changes, verifies integrity and table counts, and copies provider keys, preferences, logs, session files, evaluations and the old project wiki. It preserves the original checkout. Verify the migrated installation before archiving private originals outside the repository. A remaining local wiki is a team override. See the [operations guide](runbooks/operations.md#home-migration).

### Global or per project

| | Global (recommended) | Per project |
|---|---|---|
| Install | Once, with any method above | Python project: `uv add --dev "git+https://github.com/OTE22/Novex.git@COMMIT"`. Node project: `npm install --save-dev github:OTE22/Novex` |
| Run | `novex` | `uv run novex` or `npx novex` |
| Use it when | You want one Novex for every folder, like Claude Code or Codex | A project must pin a Novex version, or teammates should get it with the project's other tools |

Both read your keys, profile and shared skills from `~/.novex`. The uv form pins the commit you name in `uv.lock`. The npm form only adds the `npx novex` command: it still runs the latest `main` from GitHub unless you set `NOVEX_SOURCE`, for example to `git+https://github.com/OTE22/Novex.git@COMMIT`.

### What is shared and what belongs to a project

| Where | What | Applies to |
|---|---|---|
| `~/.novex/.env`, `config.json`, `credentials/`, `data/` | Keys, service token, profile, session database and checkpoints | Every folder |
| `~/.novex/memory/`, `sessions/`, `evaluations/`, `logs/` | Terminal preferences, session summaries, evaluation files and service logs | Your account |
| `~/.novex/projects/<name>-<id>/wiki/` | Private project notes | One folder, identified by its canonical path |
| `~/.novex/wiki/` | Global knowledge, including pages you approve with `/wiki promote PAGE` | Every shared folder |
| `.novex/wiki/` in a project | Optional team notes | Chats in that folder |
| `~/.novex/skills/` | Skills you installed with `novex skills add` | Every folder |
| `AGENTS.md`, `NOVEX.md` or `CLAUDE.md` in the project | Project instructions, re-read before every model call. `/init` in a chat creates an `AGENTS.md`. | Chats in that folder |
| `.novex/skills/` in the project | Skills for this project only. A project skill wins over a shared one with the same name. | Chats in that folder |
| `.novex/settings.json` in the project | Which shared skills this project uses | Chats in that folder |

Create the project folder with `novex init --project` in the project. See [Project skills and settings](#project-skills-and-settings). Commit `.novex/` to share its skills with your team. Keys never go there.

## Start on Windows

For a fresh installation, install the locked dependencies and initialize the same home as the installed command. Existing checkout users should [migrate first](#migrating-a-legacy-source-checkout).

```powershell
uv sync --frozen
uv run --frozen novex init
$server = Start-Process -FilePath ".\.venv\Scripts\novex.exe" -ArgumentList "serve" -WindowStyle Hidden -PassThru
```

Run `uv run novex web` to open **http://127.0.0.1:8765/** already signed in, or enter the service token once in the browser. See [Web sign-in](#web-sign-in). For an interactive terminal, run `uv run novex tui --timezone Asia/Beirut`. CLI commands include `start`, `list`, `show`, `tools`, `turn`, `approve`, `cancel`, `end` and `events`. Reopen the same session with `novex resume ID`. Stop the example background process with `Stop-Process -Id $server.Id`. API documentation is at `/docs`.

**Restart after an update.** A running service keeps the code it started with. Close any Novex terminal (`/exit`), stop whatever listens on port 8765, then start Novex again. `novex` opens the terminal and `novex web` the web chat; either starts the service. In the browser, press **Ctrl+F5** once to load the new web files.

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
novex
```

In Command Prompt (cmd), stop it with `for /f "tokens=5" %p in ('netstat -ano ^| findstr :8765 ^| findstr LISTENING') do taskkill /PID %p /F`, then run `novex`. An editor running `novex acp` keeps working once the service is back; restart the editor's agent only if it shows errors.

The service reads `~/.novex/.env` and `~/.novex/config.json` by default. Run `uv run --frozen novex serve` for a foreground service. Explicit `--data` and `--config` options or environment variables override the defaults. See the [environment template](../.env.example).

### Web chat

### Web sign-in

You sign the browser in once, not on every visit:

- **From a terminal:** `novex web` opens the workspace signed in, `novex web --qr` shows the link as a QR code for your phone, and `novex web SESSION_ID` or `/web` inside the terminal opens a specific chat. The link is valid for five minutes, works once, and never contains the token. Opening it shows a **Sign in** button; the link is used up only when you press it, so a phone camera or chat app that loads the link to show a preview cannot spend it first. On a remote server, `novex web --print` prints the link so you can open it on another device.
- **In the browser:** choose **Connect to service** and paste the token. The service swaps it for a cookie, and the page does not keep the token.

The cookie lasts 30 days. JavaScript cannot read it (`HttpOnly`), other sites cannot send it (`SameSite=Strict`), and it is HTTPS-only when the service is reached over HTTPS. Any change sent with the cookie must come from the workspace's own origin. Opening the workspace renews the cookie. **Sign out** in the Workspace panel clears it. Changing `VOICE_AGENT_TOKEN` signs out every browser at once, because cookies are signed with a key derived from that token. A cookie from `VOICE_AGENT_VIEWER_TOKEN` stays read-only and cannot create sign-in links. Scripts and the terminal still send the bearer token in an `Authorization` header.

### Open Novex at your own domain

`novex web` opens `http://127.0.0.1:8765` until you tell Novex its public address. After you set up a tunnel (see [step 5 of Connect WhatsApp](#5-give-novex-a-public-https-address)), add this line to `.env` and restart the service:

```
VOICE_AGENT_PUBLIC_URL=https://novex.example.com
```

`novex web` and `/web` then open sign-in links on that address. To sign in on your phone, run `novex web --qr` (or `/web qr` in the terminal) and scan the code, then press **Sign in**; the link inside works once, for five minutes. The value must be an HTTPS origin with no path. Run `novex doctor` to check the address from outside. It reports whether the site is reachable, whether Cloudflare Access protects it, whether the API docs are hidden and the API requires sign-in, and whether `/hooks/*` bypasses Access so Meta and Telegram can still reach it.

With the address set, the service refuses to start unless `VOICE_AGENT_TOKEN` (and `VOICE_AGENT_VIEWER_TOKEN`, if used) is a random value of at least 32 characters, such as the output of `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

Requests that arrive through the public address are treated as remote:

| | From this PC (`127.0.0.1`) | Through the public address |
|---|---|---|
| Host names accepted | loopback names | only the `VOICE_AGENT_PUBLIC_URL` host; others get `421` |
| `/docs`, `/redoc`, `/openapi.json` | available | `404` |
| Auto mode and accept-edits | apply as configured | every action that is not a read waits for your approval |
| Security headers | CSP, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy` | the same, plus HSTS |
| Request bodies | validated by the API | also refused above 1 MiB (`413`); a signed-in chat message, which may carry images, up to 12 MiB |
| Wrong token, cookie or sign-in | after ten failures from one address, that address waits (`429`, one more try every six seconds) | the same, counted per visitor's IP, so a stranger guessing tokens can't lock you out |

WhatsApp, Telegram, phone calls and speech through the public address are also remote turns. The service still listens only on `127.0.0.1`; the tunnel is what carries public traffic to it.

### Use the workspace

Open **http://127.0.0.1:8765/** and sign in as above. On a phone, use the sidebar button in the upper left. Choose **New chat** or resume a conversation from the sidebar. **Enter** sends a message and **Shift+Enter** inserts a new line. **Ctrl+K** or **⌘K** searches your chats.

The model menu at the top opens **Runtime configuration**. Choose a provider, enter its API key if required, and select **Use model**. In the composer, the microphone starts voice input and the sliders open voice settings. **Activity** opens session events, replay, tools and evaluation reports. Tool approvals appear directly in the conversation.

### Approve from your phone

When Novex stops to ask before an action, a phone (or any browser you signed in) can tell you and let you answer:

1. Sign the phone in (`novex web --qr`), open the **Workspace connection** panel from the sidebar and switch on **Notify me on this device**. On iPhone, first add Novex to the Home Screen (Share, then **Add to Home Screen**) and open it from there; Apple delivers web notifications only to Home Screen apps.
2. When an approval has waited 20 seconds (`push_delay_seconds` in the profile, 0 to 3600), the phone shows **Novex needs approval** with the action and file name, for example `Update · server.py`. An approval you answer at the keyboard within that time is never sent. **Send a test notification** checks the setup.
3. Tapping the notification opens a full-screen approval with the exact change and its version number. **Yes**, **Skip this one** and **No, tell Novex what to do** work as in the chat.
4. Or tap **Answer by voice** and say *approve*, *skip* or *cancel*. Novex reads it back, for example "Approve Update to app.py, version 41? Say yes to confirm.", and sends it only if you say *yes* within ten seconds. Any other words, silence, or a change to the proposal sends nothing.

The answer goes through the same approval as the terminal and is tied to the version you saw: if the change moved on (for example you answered it in the terminal), the phone shows "The change was updated. Review it again." and an older answer is refused. The notification itself carries no content. It only wakes the page, which then asks your Novex service what is waiting, so file names and changes never pass through Google's, Mozilla's, Apple's or Microsoft's push services. Notifications need the HTTPS address (`VOICE_AGENT_PUBLIC_URL`) or `127.0.0.1`. Signing out turns them off on that device, and each owner can register up to ten devices.

To show Novex a picture, paste it into the message box, drop it on the composer, or use the image button: up to four PNG, JPEG or WebP images of 2 MiB each per message. Previews appear above the message, each with a remove button, and the pictures stay under your message after it is sent. In the terminal, type `/attach FILE` before your message (`/attach` lists what is waiting, `/attach clear` removes it). The model sees the pictures with that message only; a model that cannot see images says so. A message can be up to 32,000 characters.

The service and Python wheel ship the built React client. To edit the frontend, run `npm ci` at the repository root, edit the components in `frontend/dashboard/src`, then run `npm run build:web` and reload the page.

### Interactive terminal commands

Type **`novex`** from any directory to start a chat. To install the command on a new machine, run `uv tool install --editable .` from this checkout, then `uv tool update-shell` and open a new terminal. Every installation reads `~/.novex/.env`. A bare launch starts the configured local service on port 8765 if needed. Use `novex resume SESSION_ID` to reopen a conversation on the running service. Inside the repository, `uv run --frozen novex` also opens the TUI.

While Novex works, the status line shows the current tool and elapsed time. Type a new message to steer the turn or **/** to see commands with descriptions. Use **↑/↓** to highlight a command and **Enter** to run it. Type `/help codex` to include deferred integrations. [Terminal command inventory](codex-terminal-commands.md)

Enter **/models** to open the provider list. Highlight a provider and press **Enter**. For a hosted provider, paste the API key into the masked field or press **Enter** to reuse a configured key. A keyless local engine goes straight to its model list. Type to filter models, then use **↑/↓** and **Enter** to activate one across the running service. **Esc** goes back. Scripts can still use `novex models PROVIDER` and `novex model PROVIDER/MODEL-ID`.

The service stores keys entered here in `~/.novex/credentials/` by default, scoped to the provider ID, endpoint and configured credential variable. Windows uses the service account's DPAPI protection. On POSIX the directory and files are owner-only. These keys take precedence over the corresponding environment credentials. The selected primary model lasts for the running service. Set `model` in your agent JSON to select the startup default.

**Look and feel.** Output uses semantic colors: sky blue for the prompt and model, amber for tools and approvals, green and red for success, failures and diffs, and violet for thinking and helpers. Colors use 24-bit color where the terminal supports it, 256 or 16 colors otherwise, and none for `NO_COLOR`, pipes or `/theme plain`. `/theme` switches between the dark and light palettes. Each finished tool call prints one card with a ✓ or ✗ icon, a family badge (`[READ]`, `[SEARCH]`, `[EXEC]`, `[EDIT]`, `[MCP]` or `[AGENT]`), its duration and up to 15 output lines. Edits show a highlighted, line-numbered diff. Numbers come from the file itself when the shared folder is on this computer, otherwise they count from the change. `/edits` shows every edit in the session. The status bar shows the model, how many helpers are working while a delegation runs, folder and Git branch (`*` when files changed), the context gauge, and tokens and cost. On narrow terminals it drops tokens first, then routing, then the folder.

To preview all of this without a service, model or network, run `uv run --frozen novex tui --demo`. It plays a scripted coding task, with a live spinner, an approval you answer with `y`, `a`, `s` or `n`, a failed test run and its fix, and a highlighted answer. Add `--fast` to skip the delays and the prompt, and `--theme light` to preview the light palette.

Type `/help` at the `>` prompt to see the command list. From your shell, run `uv run novex list` to find a session ID and `uv run novex resume SESSION_ID` to open it. Existing scripts can continue using the `voice-agent` command.

For the shell commands, run `novex --help`. It groups every command by task, with first steps. `novex help COMMAND` explains one command: what it does, each argument and flag, and examples you can copy, for example `novex help mcp` or `novex help turn`.

| At the prompt | Behavior |
|---|---|
| `/new` | Start a new session in the current session's timezone. The previous history and pending work stay accessible by ID. Linked channels keep following the session to which they were linked. |
| `/sessions [archived]` | List the sessions accessible to your credential. |
| `/resume ID` | Switch this terminal to one of them. |
| `/history` | Print the active session's recorded messages, tool calls and results. |
| `/cost` | Show token counts, cost, the last model call, the context gauge and budgets. Delegated model usage is currently omitted. |
| `/context [explain]` | Show user turns, the last model context size and tool schema sizes, or explain what entered the context. |
| `/models [PROVIDER [SEARCH]]` | Open the interactive provider and model picker. Supply a provider to print its catalog, optionally filtered by search text. |
| `/model [PROVIDER/MODEL-ID]` | Show or select the service-wide primary model. Previously configured model names also work. |
| `/fork`, `/side QUESTION`, `/plan PROMPT`, `/goal TEXT` | Branch a transcript, ask a side question, research read-only and write a plan, or track a persistent objective. |
| `/mode [manual\|accept-edits\|plan\|auto]`, Shift+Tab | Show or set the permission mode. Shift+Tab cycles manual → accept edits → plan → auto. See [Permission modes](#permission-modes). |
| `y`, `a`, `s`, `n` | Answer an approval card: yes; yes and switch to the mode that allows this kind of action; skip only this action and continue with the rest of the request; or no, which stops the request. `/approve`, `/skip` and `/cancel` still work in scripts, and `novex skip SESSION --revision N` from another terminal. |
| `/rename NAME`, `/archive`, `/export FILE` | Name or archive an idle session, or export its transcript to a new Markdown file on this client. |
| `/exit` | Disconnect the terminal. Use `/end` to close the session itself. |

Every action has one name. A former second name, such as `/clear`, `/quit` or `/stats`, prints the name to use instead.

Use `/tool NAME [JSON]` for a direct tool call. For ordinary text beginning with a slash, enter two leading slashes, as in `//draft`, to send `/draft` to the agent.

At the interactive `>` prompt, type `/skills` to list the skill names loaded by the server. See [Skills](#skills).

Type `/compact` after a turn finishes to shorten future model prompts. The model writes a markdown summary of the earlier conversation (goal, key facts and decisions, files and changes, open tasks, preferences), which replaces those messages in future prompts. If that call fails, bounded excerpts of up to eight recent exchanges are kept instead. The full transcript stays in the journal for replay. Pending approvals retain their original arguments and revision. A short conversation can already be compact enough. The commands are also available as `novex skills` and `novex compact SESSION_ID --revision REVISION`.

### Use Novex in your editor (Zed, JetBrains, Neovim)

Editors that support the [Agent Client Protocol](https://agentclientprotocol.com) can run Novex in their agent panel. You chat beside your code, proposed edits open as diffs with the editor's own Allow and Reject buttons, and the mode switch and the service's `/` commands appear in the editor's menus. The editor starts `novex acp` itself; you only add it once to the editor's settings.

Zed, in `settings.json`:

```json
"agent_servers": {
  "Novex": { "command": "novex", "args": ["acp"] }
}
```

JetBrains IDEs and Neovim plugins (CodeCompanion, avante) take the same command and arguments in their ACP agent settings. If `novex` is not on the editor's `PATH`, give the full path, for example `C:\Users\you\.local\bin\novex.exe` (in JSON, double each backslash).

It is the same Novex: sessions started in the editor appear in `novex list`, the terminal and the web workspace, and approvals, permission modes, checkpoints and the Docker test check behave as in the terminal. The editor's open folder is shared with the session when the service runs on this computer. Each permission prompt offers **Allow**, **Skip this one**, **No, stop the task**, and **Allow and switch to accept-edits (or auto) mode** only where that mode would approve the call. Closing the prompt or an answer Novex does not recognize counts as no. If the session changed before you answered, Novex shows the current proposal instead of approving the old one. The editor agent talks to the service over the [Novex protocol](#runtime) on one WebSocket, opened when the editor starts its first session; if the service restarts, the next request reconnects.

You can paste images (up to four PNG, JPEG or WebP images of 2 MiB each) and add files or selections to a message; their text is sent with it. The model sees the images for that request only, and a model that cannot see images says so. A message, files included, can be up to 32,000 characters; refer to larger files with `@path`.

When you link a file with `@` and the editor offers file access (Zed does), Novex reads the file from the editor, so the model sees your unsaved changes. Only files inside the shared folder are read this way, at most five per message and 20,000 characters together; larger ones are left for the model to read from disk. While helpers work, the editor's plan panel lists each one with what it is doing (`Helper 1 · tests: … — Read tests/test_app.py`) and ticks it off when it finishes. Editors that show a context meter get the session's context use and cost, and the chat takes the session's name.

Not supported yet: MCP servers configured in the editor (connect them with `novex mcp add`; Novex runs only tools the operator approved), and writing files or running commands through the editor, so that checkpoints, `/rewind` and the sandbox check keep working. VS Code has no built-in ACP support; the community "ACP Client" extension can start `novex acp` the same way.

## Connect your model and external tools

### Web search and everyday tools

To add the everyday tools to your current agent, set `VOICE_AGENT_EVERYDAY_TOOLS=1` in `.env` and restart the service with the same profile. You can also set `"everyday_tools": true` in the agent JSON. An explicit profile setting takes precedence over the environment. The [minimal tools profile](../examples/everyday-tools.json) works with direct tool calls before you select a model.

| Tool shown in `/tools` | What it does |
|---|---|
| `web__web_search_exa` | Search the public web for a query and research objective. Results include source URLs. |
| `web__web_fetch_exa` | Read public pages by URL. Use `maxCharacters` and `offset` to page through a long source. |
| `utility__calculate` | Evaluate decimal arithmetic with parentheses and the operators `+`, `-`, `*`, `/` and `%`. |
| `utility__date_time` | Get the time in an IANA time zone or convert an ISO timestamp with a UTC offset. |
| `utility__json_lookup` | Read a value from JSON text by JSON Pointer, for example `/items/0/name`. |

Ask a tool-capable model **“Find the official Python tomllib documentation, read the page, and cite the URL.”** For a direct check in the terminal, enter:

```text
/tool web__web_search_exa {"query":"Python tomllib documentation","objective":"Find the official Python reference","numResults":1}
/tool web__web_fetch_exa {"urls":["https://docs.python.org/3/library/tomllib.html"],"maxCharacters":3000}
/tool utility__calculate {"expression":"(12.5 + 7.5) * 3"}
```

Web queries, objectives, and requested URLs go to Exa. Its public MCP endpoint offers rate-limited search and page reading without a key. These two grants are read-only. The utilities run locally and remain available if external discovery fails. An explicitly configured server named `web` keeps its own endpoint and grants. Use the same profile from the terminal, web UI or linked channels. [Exa MCP documentation](https://exa.ai/docs/get-started/exa-mcp)

### Choose a hosted model

Novex supports free and paid text models through OpenRouter and a direct NVIDIA NIM integration. Search by model family to find DeepSeek, Qwen, Kimi, GLM, MiniMax, Claude and others. The service also has direct provider presets. API keys belong to the Novex **server** process. Keep the existing `VOICE_AGENT_TOKEN` for authenticating the terminal and dashboard.

| Provider ID | Server environment variable |
|---|---|
| `openrouter`, `nvidia` | `OPENROUTER_API_KEY`, `NVIDIA_API_KEY` |
| `deepseek`, `qwen` (Alibaba international), `moonshot` (Kimi) | `DEEPSEEK_API_KEY`, `DASHSCOPE_API_KEY`, `MOONSHOT_API_KEY` |
| `zai` (GLM), `minimax` | `ZAI_API_KEY`, `MINIMAX_API_KEY` |
| `openai`, `gemini`, `mistral`, `xai` | `OPENAI_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `XAI_API_KEY` |
| `groq`, `together` | `GROQ_API_KEY`, `TOGETHER_API_KEY` |
| `ollama`, `vllm`, `sglang` | Local server, optional bearer token |

With the service running, browse models from a second terminal. Configure the credentials required by the provider you select.

```powershell
uv run novex models
uv run novex models openrouter --search kimi
uv run novex models nvidia
uv run novex model openrouter/moonshotai/kimi-k2.5
```

The interactive equivalents are `/models openrouter qwen` and `/model provider/model-id`. In the dashboard, open **Runtime configuration**, choose a provider, choose or type a full model ID, then press **Use model**. Preserve the provider prefix even when the upstream model already contains a slash. For example, NVIDIA IDs starting with `nvidia/` become `nvidia/nvidia/…` in Novex.

Hosted catalogs are fetched on demand and cached for five minutes. The three local providers refresh their catalogs each time you list models. OpenRouter exposes prompt and completion rates in USD per token. An absent price means the provider did not report it. Discovery and selection do not run inference. Sending a turn or running an evaluation with a paid model uses the selected provider account. Model availability, tool support and billing are provider-specific. Select a chat model with function calling to use Novex tools. [OpenRouter model catalog](https://openrouter.ai/docs/api/api-reference/models/get-models) · [NVIDIA NIM API](https://docs.nvidia.com/nim/large-language-models/latest/api-reference.html)

Set `"model"` in the agent JSON to keep a choice across service restarts. The [model-provider example](../examples/model-providers.json) shows a paid OpenRouter model and a custom local NIM endpoint. Start it with `uv run novex serve --config examples/model-providers.json`. To enable automatic fallback, explicitly add selections such as `"fallbacks": ["local-nim/YOUR_DEPLOYED_MODEL_ID"]`. Only configured routes participate in automatic fallback. Switching in the terminal or dashboard affects all clients of the running service.

For another OpenAI-compatible Chat Completions service, add an entry under `providers` with a `base_url` and optional `token_env`. For region-specific providers use the base URL from your own account. A provider can optionally specify `"models": ["exact-id"]` to supply an allowlist instead of remote discovery. Providers without a model-list endpoint also accept an exact `provider/model-id`. The harness handles one tool call per model step. Multiple steps can use multiple tools. A provider using another inference protocol needs a compatible gateway or adapter. [OpenCode provider conventions](https://opencode.ai/docs/providers/) · [Alibaba regional endpoints](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope)

### Run local models with Ollama, vLLM or SGLang

Start the model server on the same host as the Novex service. Novex discovers models served by that engine and preserves tags, aliases and model IDs containing slashes. The defaults use loopback HTTP and require no provider key.

| Engine | Default API base | Discover models in the Novex TUI |
|---|---|---|
| Ollama | `http://127.0.0.1:11434/v1` | `/models ollama` |
| vLLM | `http://127.0.0.1:8000/v1` | `/models vllm` |
| SGLang | `http://127.0.0.1:30000/v1` | `/models sglang` |

**Ollama.** Start the Ollama application or run `ollama serve`. For example, if you have `qwen2.5:1.5b` installed, select it with `/model ollama/qwen2.5:1.5b`. To download it first, use `ollama pull qwen2.5:1.5b`. [Ollama local API](https://docs.ollama.com/api/openai-compatibility)

**vLLM and SGLang.** Start your engine with a chat model and the tool parser for that model. For example, these commands serve a Qwen instruct model on a supported machine. Use the command for your engine.

```sh
vllm serve Qwen/Qwen2.5-7B-Instruct --host 127.0.0.1 --port 8000 --enable-auto-tool-choice --tool-call-parser hermes
python -m sglang.launch_server --model-path Qwen/Qwen2.5-7B-Instruct --host 127.0.0.1 --port 30000 --tool-call-parser qwen
```

In Novex, copy the full ID returned by `/models vllm` or `/models sglang` into `/model`, for example `/model vllm/Qwen/Qwen2.5-7B-Instruct`. The CLI and dashboard use the same provider list. [vLLM tool calling](https://docs.vllm.ai/en/latest/features/tool_calling/) · [SGLang tool parsers](https://docs.sglang.io/docs/advanced_features/tool_parser)

To keep your selection across restarts, set `"model": "ollama/qwen2.5:1.5b"` in your agent JSON. For a different port or an authenticated deployment, override the provider under `providers`. For example, `"providers": {"vllm": {"base_url": "http://127.0.0.1:9000/v1", "token_env": "LOCAL_MODEL_KEY", "timeout_seconds": 300}}`. Omit `token_env` for an open local server. Loopback inference allows 180 seconds of inactivity by default for model loading. Use HTTPS for a model server on another host. In a container, loopback refers to the Novex container. For exclusively local inference, keep the primary model and all configured fallbacks on local engines.

### Configure external tools

1. Copy [the example configuration](../examples/agent.json) to a local file. It uses Google's external Calendar MCP endpoint as a read-only example. Keep it for Google Calendar or substitute your own authorized Streamable HTTP MCP endpoint. Use its exact advertised tool names. Mark trusted lookups as `read` and operations requiring review as `confirm`. The connector must already have access to the desired account.
2. Set the referenced credential environment variables on the server. The model endpoint accepts tool-capable chat completions. Configure a local endpoint or an enabled hosted model and its identifier. Optional `fallbacks` use the same configuration shape.
3. Set `VOICE_AGENT_CONFIG` to the configuration path and start or restart `novex serve`. An empty configuration starts the UI with an empty tool catalog. Natural-language reasoning requires a model. Explicit tool invocation works with the connector alone.

```powershell
uv run novex tools
$s = uv run novex start --timezone Asia/Beirut | ConvertFrom-Json
uv run novex turn $s.id "Check my calendar for tomorrow" --revision 0
uv run novex show $s.id
uv run novex events $s.id --after 0
```

**Connect a remote MCP server with one command.** This works the same however Novex was installed; only the first word changes:

| Installed with | Command |
|---|---|
| The installer, `uv tool` or `pipx` | `novex mcp add work https://example.com/mcp` |
| npm or npx | `npx novex mcp add work https://example.com/mcp` |
| This source folder | `uv run novex mcp add work https://example.com/mcp` |

Novex starts the local service if needed and asks for the server's token without showing it. Press Enter if the server needs none. It then connects, lists every tool the server offers and asks which ones to allow. Tools the server marks read-only run without asking; every other tool asks for approval first. The server is saved to the profile and its tools are available at once, with no restart.

| Command | What it does |
|---|---|
| `novex mcp` | List servers, their token status and allowed tools. `/mcp` shows the same inside the terminal. |
| `novex mcp tools NAME` | List one server's allowed tools and their policies. |
| `novex mcp allow NAME` | Choose the allowed tools again, for example after the server adds new ones. |
| `novex mcp test NAME` | Connect with the saved settings and report which allowed tools are still offered. |
| `novex mcp remove NAME` | Remove the server and its saved token. |

For scripts, pass `--allow all` or `--allow list_events,create_event`, `--read TOOLS` or `--confirm TOOLS`, and `--token-stdin` to read the token from standard input. `--token-env VAR` uses a variable already set on the service instead of a saved token. Saved tokens are stored like provider keys: protected by Windows on Windows and owner-only elsewhere. They are bound to the server's name, URL and credential variable and are never shown again. The service operator alone can change servers. A service running as several replicas refuses changes; edit each replica's profile and restart it. Local command servers, such as the test browser, are still edited in the profile file.

You can also add an entry under `servers` by hand for each trusted MCP server and grant individual tools. The registry has no fixed tool count. Each model still has a context window and may cap the number of tool schemas accepted per request.

The tool name exposed to the model is `server__tool`. For a direct call, enter `/tool work__list_calendars {}` in the TUI, replacing the example arguments with the schema returned by your connector. Approval applies to the exact pending arguments and revision. A correction supersedes a pending proposal. If a confirmed write loses its response, the harness records an uncertain outcome for reconciliation at the provider.

The tool list is cached for 30 seconds, so a reply doesn't wait while every server is asked for its tools again. A server's newly added tools appear within that time. Before a tool actually runs, its own server is always asked again, so an approval still applies only to the tool exactly as you saw it.

## Connect WhatsApp

Novex can answer you on WhatsApp in the same session you use in the terminal and the web UI. Messages from all three land in one conversation, with one context %. All setup happens in `.env`, in your Novex profile and on Meta's developer website **on a computer**. The WhatsApp app on your phone has no settings for this. It only receives a verification code and sends messages.

```
WhatsApp ─▶ Meta ─▶ public HTTPS address ─▶ tunnel ─▶ Novex on your PC ─▶ model + tools + your files
   ▲                                                       │
   └─────────────────── reply via Meta ◀───────────────────┘
```

1. Meta sends your message to `https://YOUR-ADDRESS/hooks/whatsapp`.
2. Novex checks Meta's signature and that the message comes from **your** number. Other senders are ignored.
3. The agent runs in the linked session and sends its answer back through Meta's API.

### 1. Register as a Meta developer

The **Create App** button appears only after this one-time step.

1. On a computer, open [developers.facebook.com](https://developers.facebook.com) and log in with a Facebook account. Meta requires one for WhatsApp API access.
2. Click **Get Started** at the top right. Accept the terms, verify the account with the SMS or email code, choose **Developer** and click **Complete registration**.

### 2. Create the app and collect its values

1. Open [developers.facebook.com/apps](https://developers.facebook.com/apps) and click **Create App**.
2. Choose the **Connect with customers through WhatsApp** use case, or **Other** → **Business**. Create a business portfolio with any name if Meta asks for one.
3. Open **WhatsApp → API Setup** in the left sidebar. In newer layouts it's under **Use cases** → WhatsApp → **Customize**. Note these values:
   - the **temporary access token**, which expires after 24 hours;
   - the **Phone number ID**, which is not the phone number itself;
   - the **test number** Meta gives you.
4. Under **To**, add your own WhatsApp number and type in the code WhatsApp sends you. The test number can message only the numbers you add here.
5. Open **App settings → Basic** and copy the **App secret**.

| Symptom | Fix |
|---|---|
| Only documentation and **Get Started** appear | Finish step 1 |
| The page is on a phone browser | Use a computer or the browser's **Desktop site** mode |
| Meta says the account can't create apps | Add a phone number to the Facebook account, wait a day and retry |

### 3. Add the values to `.env`

Put them in the private `~/.novex/.env` file. Never paste them into a chat, a ticket or a commit.

```
WHATSAPP_TOKEN=<access token>
WHATSAPP_PHONE_ID=<phone number ID>
WHATSAPP_APP_SECRET=<app secret>
WHATSAPP_VERIFY_TOKEN=<a long random string you choose>
WHATSAPP_GRAPH_VERSION=v23.0
```

Use the Graph API version shown in the sample request on **API Setup**, including the `v`. If any of the five values is missing, the service refuses to start and its log names the missing one.

### 4. Link your number to a session

Find the session ID with `novex list`, or with `/status` in the terminal. Then add `channels` to your profile, for example `~/.novex/config.json`:

```json
"channels": {
  "whatsapp": {"sender": "9617XXXXXXX", "session": "SESSION_ID"}
}
```

`sender` is **your** WhatsApp number in international format, with no `+` and no spaces. Restart the service:

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
novex web
```

Check the verify route locally. It should print `12345`:

```powershell
$v = (Select-String -Path "$HOME/.novex/.env" -Pattern '^WHATSAPP_VERIFY_TOKEN=(.*)').Matches.Groups[1].Value
curl.exe "http://127.0.0.1:8765/hooks/whatsapp?hub.mode=subscribe&hub.verify_token=$v&hub.challenge=12345"
```

A 404 means the service didn't load `channels`, so restart it. A 403 means the verify token doesn't match `.env`.

### 5. Give Novex a public HTTPS address

Meta must reach the service over HTTPS. A Cloudflare tunnel connects outward from your PC, so your router needs no open ports.

**Quick test, no domain.** Run `winget install Cloudflare.cloudflared`, then `cloudflared tunnel --url http://127.0.0.1:8765`, and keep that window open. It prints a `https://….trycloudflare.com` address. The address changes every time cloudflared restarts, and you then have to save the new one at Meta.

**With your own domain (recommended).** You get a permanent address such as `https://novex.example.com`, the webhook survives reboots, and you can open the web UI from your phone.

1. Add the domain to Cloudflare's free plan and set the two Cloudflare nameservers at your registrar. Wait until the domain shows **Active**.
2. In Cloudflare **Zero Trust → Networks → Tunnels**, click **Create a tunnel** and choose **Cloudflared**. Run the `cloudflared.exe service install …` command it shows in an Administrator PowerShell, so the tunnel starts with Windows.
3. Add a **Public hostname**: subdomain `novex`, your domain, service **HTTP** `127.0.0.1:8765`.
4. Add `VOICE_AGENT_PUBLIC_URL=https://novex.example.com` to `.env` and restart the service, so `novex web` opens that address. See [Open Novex at your own domain](#open-novex-at-your-own-domain).
5. Open `https://novex.example.com`, sign in once and send a test message. If you see "Cross-origin request refused", the forwarded HTTPS headers aren't reaching Novex. See the [operations guide](runbooks/operations.md#service-deployment).

### 6. Register the webhook at Meta

In **WhatsApp → Configuration → Webhook**:

1. Set **Callback URL** to `https://YOUR-ADDRESS/hooks/whatsapp`.
2. Set **Verify token** to the same value as `WHATSAPP_VERIFY_TOKEN`.
3. Click **Verify and save**.
4. Under **Webhook fields**, **subscribe to `messages`**. Without it, nothing arrives.

### 7. Test it

1. Save the test number as a contact on your phone and send it **hi**. You must write first, because Meta lets a business reply only within 24 hours of your last message.
2. Novex replies on WhatsApp. `novex web SESSION_ID` opens the same conversation in the browser.
3. Try `read the README and summarize it`, which uses the shared workspace folder, and `/repo`, which shows the folder.
4. An action that needs approval arrives as the tool, its arguments and `/approve N or /cancel N`. Reply with one of them. Decisions are accepted only as typed text, never from voice notes.
5. With `DEEPGRAM_API_KEY` set, voice notes up to 8 MiB become typed turns.

| Symptom | Likely cause |
|---|---|
| Meta can't validate the callback URL | The tunnel is down, the URL doesn't end in `/hooks/whatsapp`, or the verify token is different |
| Nothing reaches Novex | `messages` isn't subscribed, or `sender` has a `+` or the wrong number |
| Novex receives the message but WhatsApp gets no reply | The 24-hour token expired or the Phone number ID is wrong; `~/.novex/logs/service.log` shows `Delivery to whatsapp deferred` |
| The service doesn't start | The log names the missing `WHATSAPP_*` value |

### Keep it safe and running

- A public address makes the whole service reachable from the internet. The API still needs your token, browsers sign in once, and webhooks must carry Meta's signature. Use a long random `VOICE_AGENT_TOKEN` (32 or more characters). Close a quick tunnel when you finish testing.
- With a domain, you can protect the hostname with Cloudflare **Zero Trust → Access**, for example with an email one-time code. Add a **Bypass** rule for `/hooks/whatsapp` and `/hooks/telegram`, or Meta and Telegram can't reach Novex. `novex doctor` checks both.
- For lasting use, replace the 24-hour token with a permanent **System User** token from Meta Business settings.
- If a device is lost, rotate `VOICE_AGENT_TOKEN` and restart to sign out every browser.
- Novex runs on your PC, so WhatsApp gets no answers while it's off or asleep. For 24/7 service, run Novex on a server and point the same domain at it.

Telegram works the same way with `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` and `https://YOUR-ADDRESS/hooks/telegram`. See the [operations guide](runbooks/operations.md#telegram-and-whatsapp).

## Test changes safely

Novex has three tools for checking its own work, like the checks Claude Code and Codex run. [`examples/browser-testing.json`](../examples/browser-testing.json) turns all three on for this repository. Copy the parts you need into your agent JSON.

### Run checks in a sandbox: `/verify`

Add a `verify` block to give Novex the `repo__verify` tool:

```json
"verify": {
  "image": "python:3.12-slim",
  "setup": ["pip install --no-cache-dir uv==0.11.19", "uv sync --frozen --no-install-project"],
  "setup_files": ["pyproject.toml", "uv.lock"],
  "commands": {"unit": "PYTHONPATH=src uv run --frozen --no-sync python -m pytest -q tests/unit"},
  "timeout_seconds": 900
}
```

Each check copies the shared folder into a fresh Docker container. Novex can also apply its proposed edits to that copy first, to test a change before writing it to your files. Your folder is never touched. The container:

- has no network (`--network none`), drops all Linux capabilities and runs with memory, CPU and process limits;
- never sees `.env`, keys and certificates, `.git`, `node_modules`, `.venv` or links;
- is removed when the check finishes or times out.

Checks run from `/work`, a copy of the folder. The example profile also installs git and the project itself, so tests that start the CLI work. `setup` runs once with the network on to build a cached image, `novex-verify:<hash>`. The hash covers the image, the setup commands and the `setup_files`, so the image is rebuilt only when the lock file changes. The first run downloads and installs everything; later runs start in seconds.

Type `/verify` to request each configured check. Novex uses a disposable Docker copy and refuses to fall back to your host shell if Docker is unavailable.

**Novex tests what it changes.** With a `verify` block, the agent is told to check its edits before it answers. It runs the tests closest to the change first, then the full check, and adds a test when the project already has tests near the changed code. If a turn edited files and nothing tested them, Novex queues one final check (`test` when configured) before the answer. That check is labelled "final check of this turn's changes". It follows your permission mode: in manual mode you approve or skip it, and in accept-edits or auto mode it runs on its own. A skipped or failed check is not proposed again for the same changes, and declined or failed edits trigger nothing. To leave testing to `/verify`, add `"after_edits": false` to the `verify` block.

| Request | When Novex asks |
| --- | --- |
| Custom command, candidate files or edits, enabled container networking, or a profile with image setup | Every time, including auto mode |
| Named check with the container network off and no setup | Manual mode asks. Local `accept-edits` and `auto` can run it without prompting. The image must already be present. |
| Remote request | Every verification needs approval. |
| Plan or read-only session, or a delegated helper | Verification is unavailable. Helpers can propose changes to the lead for review. |

The terminal and dashboard show the resolved command, Docker image, container networking and whether image setup may use the network. A change to the verification profile invalidates an earlier approval. `repo__shell` runs on your computer and can reach files outside the shared folder. Use `repo__verify` to test on a copy.

### Undo file edits: `/checkpoints` and `/rewind`

Before Novex writes or edits a file in the shared folder, it saves the file's previous contents under the data directory. `/checkpoints` lists the requests that changed files. `/rewind` restores every file changed since the latest request, and `/rewind N` goes back to how the files were before request N. A file Novex created is deleted again. The web UI shows the same list under **Activity → File checkpoints**, with a **Rewind** button for each request.

Rewind refuses, and changes nothing, if a file was changed outside Novex after its edit. It also waits while a turn is running. Commands run with `repo__shell` are not tracked; use git for those.

### Test web pages in a browser: `/verify URL`

Two local MCP servers give Novex a headless Chrome:

| Server | What Novex can do |
|---|---|
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) `@playwright/mcp@0.0.87` | open pages, click, type and fill forms using the accessibility tree; read console messages and network requests; take PNG screenshots |
| [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) `chrome-devtools-mcp@1.16.0` | everything above, plus performance traces and insights, Lighthouse audits, CSS inspection and device emulation |

A server with `command` instead of `url` runs on your PC over stdio. It starts on first use and stays running. Each one runs in its own folder under the data directory, so a screenshot or trace it saves can't land in your project. Screenshots appear as images in the conversation.

The bundled [`browser-testing` skill](../src/voice_agent/_skills/browser-testing/SKILL.md) tells the model how to run an end-to-end test: snapshot the page, fill and click using the snapshot's element references, check the result, read the console and network requests, finish with a screenshot and report PASS or FAIL per step. Load it with `"skills_dir": "../src/voice_agent/_skills"`, as the example profile does. In auto mode, a request such as *Test the sign-up flow at http://127.0.0.1:3000 end to end: sign up as Ada on the Pro plan and confirm the welcome message* runs from start to finish without approvals.

Type `/verify http://127.0.0.1:3000` to have Novex open the page, take a snapshot and a screenshot, read the console and network requests, and report what is broken.

Reads such as snapshots, screenshots and console messages always run. Actions such as navigating and clicking wait for approval, unless they are listed in the server's `auto_mode` and you are in auto mode. `browser_evaluate`, which runs JavaScript in the page, always asks. The DevTools server starts with `--no-javascript-evaluation` and `--no-file-navigations`, and both servers use a fresh profile each time (`--isolated`), so they never see your own logins. Through a public address, every action still asks.

Node.js 20 or newer and Chrome must be installed. Download the servers once before the first use, so the first call doesn't time out:

```powershell
npx -y @playwright/mcp@0.0.87 --version
npx -y chrome-devtools-mcp@1.16.0 --version
```

### The model sees the screenshots

Within a request, the model's next call gets the newest two screenshots its tools returned, as images. So it can catch what the text snapshot hides: overlapping or cut-off elements, wrong colours, unreadable contrast, a broken layout. The images go with that one call only. They are not added to the chat history and do not count toward the context bar.

The `vision` profile setting controls this:

| Value | Behaviour |
|---|---|
| `auto` (default) | Send images when the provider's catalog lists image input for the model. A model without image input gets a note instead, and works from the text snapshot. |
| `on` | Always send images, for example to a local vision model that the catalog doesn't describe. |
| `off` | Never send images. |

When a request carries screenshots and the primary model can't view them, or fails, fallbacks that accept images are tried first. Opik records `images_viewed` on each model call, so you can see whether a model actually looked. Free routes can refuse images at times: on December 11, 2026, NVIDIA's free vision route returned HTTP 503 for image requests, and a fallback with image input answered instead.

## Skills

A skill is a folder with a `SKILL.md` file: tested instructions for one kind of work, such as reviewing React performance, planning a penetration test or building a RAG pipeline. It uses the same format as Claude Code and Codex skills.

Novex loads skills from three places, and the first one wins when two have a skill of the same name:

1. the project's `.novex/skills`, only in chats that share that folder (see [Project skills and settings](#project-skills-and-settings));
2. the profile's `skills_dir`, relative to its JSON file, for skills that belong to one agent;
3. `~/.novex/skills`, shared by every project and folder on the computer. Set `"user_skills": false` in a profile to leave it out.

A model request includes at most four matching skill descriptions, ranked by the current request. The full catalog remains available through `/skills` and `skill__search`. Use `/skills search docker` or `/skills info browser-testing` in the terminal. The read tool `skill__load` takes a name, an optional relative reference file, a Markdown section heading and a character offset. A page defaults to 4,000 characters. Follow `next_offset` until it is null. The original 512 KiB file read limit still applies.

To follow a skill on every request, add `always: true` to the front matter. The bundled browser-testing skill uses this setting. Pinned skills and legacy plain files without descriptions stay inline within the existing limits of 8 KiB per file and 16,384 characters total. Give large procedures descriptions and divide them into sections. Changes apply on the next model request.

### Local semantic search

Start Novex with `novex`. Use `/knowledge` to check whether the current service has local embeddings enabled. No new startup command is required.

| In a local operator chat | What you see |
|---|---|
| `/knowledge` or `/knowledge status` | Visible skill and page counts, model, cache coverage and fallback state |
| `/knowledge search make my site work on a phone` | Up to ten matching skills and ten pages, with keyword ranks and cosine similarities |
| `/knowledge rebuild` | Refresh the current wiki index and re-embed the visible catalog |
| `/knowledge explain` | Reasons for the selections on the most recent model request in this session |

On a new machine, keyword search works without an embedding model. To enable hybrid search, install `nomic-embed-text` with Ollama, make sure Ollama is running on `127.0.0.1:11434`, and add the following fields to the existing `~/.novex/config.json`. Restart the Novex service after changing the profile.

```json
{
  "embedding_model": "nomic-embed-text",
  "embedding_threshold": 0.60
}
```

The other supported local model is `embeddinggemma`. Scores vary by model. Try a threshold of `0.55` with that model, then check known queries against your catalog. Set `embedding_model` to `null` for keyword-only search.

The embedding model is independent of your chat provider. Novex checks the installed model digest and sends queries, skill names and descriptions, and wiki passages to loopback Ollama. It never downloads a model. Project settings cannot supply an embedding server. An unavailable model, timeout or cache failure preserves the keyword results.

The model prompt still includes at most four matching skill descriptions and three wiki page names, plus pinned instructions. The agent reads full instructions or wiki sections on demand. Exact names take priority. Cosine similarity measures closeness of meaning. The threshold filters weak semantic matches and has no effect on keyword matches.

The private `~/.novex/memory/knowledge.sqlite3` cache contains document hashes and vectors. Reuse depends on the document content and model version. Retrieval always starts from the active project's permitted files. Query vectors stay in memory briefly. Session history and any operator-enabled Opik content capture follow their existing retention settings.

### Project knowledge in Novex

Share a folder with `/repo` or use the configured workspace. New notes go to `~/.novex/projects/<name>-<id>/wiki/` by default. The project ID includes a digest of the canonical folder path. Two folders with the same name have independent knowledge. Renaming a folder changes the ID. Use `novex home PATH` to find either location.

The shared index searches the current private wiki, the optional team wiki in `<project>/.novex/wiki/` and global pages from `~/.novex/wiki/`. A bare read checks team overrides first, then private pages, then global pages. Use `@private/`, `@team/` and `@global/` on page names to select a scope. Only a deliberate team save with the `@team/` prefix writes a wiki page into a checkout. The index is rebuilt in memory. Up to three matching page names enter the prompt. A separate read retrieves the text.

| In the terminal | What happens |
| --- | --- |
| `/wiki`, `/wiki search tracing` | List or search page names. For additional pages use `/tool wiki__search {"query":"tracing","offset":10}`. |
| `/wiki read architecture/tracing.md#Spans` | Read a section. For more, pass the same page, section and the returned offset to `wiki__read`. |
| `/wiki links architecture/tracing.md` | Follow relative Markdown links or root-relative `[[page]]` references. Show backlinks. |
| `/wiki lint`, `/wiki rebuild` | Flag missing links, duplicate titles and missing or changed evidence, or rebuild the search index. Review factual disagreements manually. |
| `/wiki learn` | Ask for a private, source-backed knowledge draft for review. |
| `/wiki promote architecture/tracing.md` | Review a copy for every project. Only a page with matching evidence can be promoted. Existing global pages are preserved. |
| `/wiki read @global/architecture/tracing.md` | Open the shared copy explicitly. |
| `/context explain`, `/cost` | Inspect matched skills, wiki candidates, recent reads and tool schema size, or provider-reported usage. |

After a successful repository check Novex prompts the model to propose reusable findings when warranted. A proposed save requires checkout editing and individual review, including in auto mode. Use `/approve` or `/skip`. The proposal lists the page, Markdown and relative source files. Inspect the contents for sensitive information. Secret pattern checks are best effort. An approved page includes the review time and source hashes. Replacing an existing page requires its version from `wiki__read`. A version or source mismatch refuses the save. Ordinary checkout edits to `.novex` also require review. Automatic suggestions and `/wiki learn` depend on model behavior. Promotion asks separately even in auto mode. Review the entire body for private information. The global copy omits project evidence paths and keeps the source version. Later edits to the original do not change the global copy.

Use simple page names with letters, digits, dots, underscores and hyphens, and up to four nested folders. Limits are 128 KiB per page and 1,024 pages or 8 MB per index. The authenticated local operator must share a folder. A file selection, an unshared chat and other actors receive no project wiki. Helpers can read a shared wiki within their read budgets. Switching away from a shared project starts fresh model context while keeping the journal. Use separate sessions for separate projects, especially when forking or sharing transcripts.

The profile setting `context_tools` defaults to 24 schemas per main model call. Increase it up to 512 for models that benefit from a larger catalog. Above the limit, `tool__search` discovers more authorized tools for the next step. Every execution still resolves the tool against the current policy. `/compact` retains recent page and skill references so the model can reload them. The context gauge estimates serialized text and schemas alongside the provider's token counts. It is not an exact tokenizer.

Run `uv run --frozen python scripts/benchmark-knowledge.py` for in-memory ranking checks or `uv run --frozen python scripts/check-knowledge.py` for the running local service with checkout editing enabled. The latter creates a temporary project, tests search, reads and a declined save, and removes the test session. Add `--live` to make a billable model request in plan mode and verify a fresh label.

### Skill format

```markdown
---
name: sql-review
description: Review SQL queries and schema changes for correctness, injection risk and slow plans.
---
# SQL review
...
```

### Add skills safely

Skills from the internet can hide prompt injection, secret theft or harmful commands. `novex skills add` only installs a skill after [NVIDIA SkillSpector](https://github.com/NVIDIA/skillspector) scans it:

```powershell
novex skills scan https://github.com/owner/repo/tree/main/skills/sql-review   # scan only, install nothing
novex skills add  https://github.com/owner/repo/tree/main/skills/sql-review   # scan, then install if safe
novex skills add  C:\Downloads\my-skills                                     # every skill folder inside
novex skills                                                                   # list loaded skills
novex skills remove sql-review
```

| SkillSpector risk | Result |
|---|---|
| 0-20 | Installed |
| 21-50 | Refused with the findings. Install with `--accept-caution` only after reading them. |
| above 50 | Always refused |

The source is downloaded into a temporary quarantine folder (GitHub over HTTPS, without Git hooks or credential prompts), links and folders over 300 files or 10 MB are refused, and each skill folder is scanned separately. The scan is static analysis: no model sees the skill's content, but dependency names and versions may be checked against [OSV.dev](https://osv.dev). Each installed skill keeps its scan result in `.skillspector.json`. Use `--replace` to update an installed skill. A clean scan lowers the risk; it is not proof, so prefer well-known sources.

The bundled `skill-vetting` skill tells the model to use these commands and never to copy skill files itself. Ask *add the skill at https://github.com/...* and it scans first, shows you the findings and installs only with your approval.

SkillSpector needs Python 3.12 or 3.13: `uv tool install --python 3.13 git+https://github.com/NVIDIA/skillspector.git`. Without it, `novex skills add` refuses everything.

### Project skills and settings

A project can carry its own skills and choose which shared skills it uses, like a `.claude` folder does for Claude Code. Run these in the project folder:

```powershell
novex init --project                                    # creates .novex/skills and .novex/settings.json
novex skills add https://github.com/owner/repo --project # scanned with SkillSpector, installed in .novex/skills
novex skills --project                                  # list this project's skills
novex skills remove release --project
```

Project skills apply only to chats that share the folder: chats started there, or chats where you ran `/repo` with that path. In the index they are marked `(project)`, and `/skills` in the terminal marks them the same way. A project skill wins over a shared skill with the same name.

`.novex/settings.json` can only narrow what the model sees:

```json
{
  "user_skills": true,
  "disable_skills": ["pentest-checklist", "red-team-tactics"]
}
```

| Setting | Effect |
|---|---|
| `user_skills` | `false` hides the skills in `~/.novex/skills` from this project |
| `disable_skills` | Skill names to hide from this project, from any folder |

Models, tools, permission modes and keys stay in `~/.novex`. A project folder cannot change them, because a repository you clone could otherwise give itself more access. Any other setting, or an invalid file, makes Novex ignore the whole file, and `/skills` shows why.

A skill you add with `--project` is scanned first. A `.novex/skills` folder that arrives with a cloned repository was not scanned on your computer, so check it before you chat in that folder: `novex skills scan .novex/skills`. Links in `.novex` are not followed.

## Parallel helpers

With `"delegation": true` in the profile, the model gets a `delegate_research` tool. It splits a request into separate topics and starts one helper for each, all at the same time, for example "how does login work", "how is billing tested" and "what calls the cache". Each helper researches its topic with read-only tools (files in the shared folder, web pages, search, skills) and answers with the evidence it found. The model then combines the answers into one reply. Helpers never change files or run commands themselves, so delegation runs in every permission mode, including plan mode. A helper given an area can propose changes, which wait for your approval; see [Helpers that propose changes](#helpers-that-propose-changes).

```json
{
  "delegation": true,
  "delegation_helpers": 4,
  "delegation_reads": 6,
  "delegation_seconds": 300,
  "delegation_tokens": 60000,
  "delegation_roles": {
    "security": {"instructions": "Look for injection and broken access control first.", "skills": ["pentest-checklist"]},
    "frontend": {"skills": ["react-best-practices"], "reads": 8},
    "tester": {"instructions": "Report how each finding can be tested.", "skills": ["webapp-testing"]}
  }
}
```

| Setting | Default | Meaning |
|---|---|---|
| `delegation_helpers` | 3 | Helpers one delegation may run at once, 1 to 6 |
| `delegation_reads` | 1 | Tool reads each helper may make before it must answer, 1 to 20 |
| `delegation_seconds` | 300 | Time each helper may take, checked between its steps |
| `delegation_tokens` | none | Tokens each helper may use, checked after each of its model calls |
| `delegation_roles` | none | Named roles: `instructions`, up to 4 `skills` and an optional own `reads` limit |

A helper that reaches its time or token limit stops reading and answers from what it has found; its row says which limit stopped it. Like the main agent, a helper that calls a tool wrongly (an unknown tool, an argument the tool does not accept, or a read after its last one) is told what was wrong and tries again; nothing from that response runs, and the correction does not use up a read. Once a helper has been told its reads are used up, or after two corrections, it is offered no more tools and answers from what it already found, so its work is not lost. The model gives each topic a role from `delegation_roles`, or names up to 3 installed skills directly. The role's instructions and the full text of its skills are loaded into that helper's instructions before it starts, so it follows them without having to call `skill__load`. A project's own `.novex/skills` are available to helpers in that project. Roles add instructions only; they never grant tools. Each helper also gets the shared folder's project instructions (`AGENTS.md`, `NOVEX.md`, `CLAUDE.md`), as the main agent does, shortened to 4,000 characters with a note saying where the rest is. When the helpers' answers together are longer than one tool result allows (12,000 characters), each answer is shortened to a fair share and says so. Short answers stay whole and leave their share to the longer ones, so every helper's answer reaches the model.

Each helper is a task in the session, with its topic, role, status (working, done, failed or cancelled), reads, tokens and time:

- While helpers run, the terminal shows a live panel above the status line, one row per helper, refreshed about once a second:

  ```
  ╭── Helpers · 2 of 3 working ──────────────────────────────────────────────────────────╮
  │ ⠦ #1 security Audit the login f… [READ] …ation/api/server.py ▰▰▱▱ 2/4 · 12.4k · 18s  │
  │ ⠏ #2          Survey the docs f… thinking…                   ▰▱▱▱ 1/4 · 5.3k · 9.6s  │
  │ ✓ #3 tester   Find how each fin… done                        ▰▰▰▰ 4/4 · 21k · 31s    │
  ╰──────────────────────────────────────────────────────────────────────────────────────╯
  ```

  Each helper keeps its own colour. A row shows its role and objective, what it is doing now (thinking, or the tool and the file, search or command it is working on), how many of its reads it has used, its tokens and its time. Finished helpers turn into ✓ or ✗; the panel closes when they are all done. The status bar also counts them (`2/3 helpers working`). Run `novex tui --demo` to see it without a service.
- The terminal shows each helper's result under the delegation step. `/subagents` counts the session's helpers (working, done, failed) and lists each one, with what a working helper is doing now. The web workspace shows the same under the delegation step.
- The web workspace shows them live under the **Task** step.
- Helpers' model calls count in the session's tokens, cost and [budgets](#thinking-token-use-and-the-context-bar). When a budget is reached, every helper stops, and the session pauses before the next model call.
- Cancelling the request stops every helper before its next step, and their rows say *cancelled*.
- With Opik enabled, each helper's model calls and reads appear under the delegation span.

### Helpers that propose changes

With `"chat_file_editing": true` and a shared folder, the model can give a helper `paths`: the folders or files it may change. That helper can then propose changes there, not only report:

```json
{"objectives": [
  {"objective": "Rename the page title to Dashboard", "role": "frontend", "paths": ["web"]},
  {"objective": "Move the API to port 8080", "paths": ["api/server.py"]}
]}
```

- **Its own area:** a helper can only propose changes inside its paths. A proposal outside them goes back to the helper as an error and is never queued. The paths of different helpers in one delegation must not overlap, so their changes cannot collide; overlapping paths, or paths that leave the shared folder (`..`), are refused before any helper starts.
- **Proposals, not changes:** a helper edits an existing file (`propose_edit`, exact text copied from its latest read) or creates a new one (`propose_create`), up to 10 per helper. Nothing on disk changes while helpers work.
- **Your approval for each change:** when the helpers finish, every proposal becomes a normal edit or file creation, queued one after another. Each card says which helper proposed it. Answer `y` to apply it, `s` (**Skip this one** in the web workspace) to decline just that change and move to the next, or `n` to stop the request. In accept-edits mode the changes are applied without asking, as for any edit; through your public address every change still asks.
- **No overwriting newer work:** an edit applies only if its text still matches the file, and a new file is never created over an existing one. A change based on an older version fails and the model sees why, instead of overwriting what changed in between.
- **Undo:** applied changes are checkpointed like every edit, so `/rewind` restores the files.
- **Plan mode:** helpers' proposals are not queued; they stay in the result as a plan, and each row says why.

### Helpers share what they find

When a delegation has more than one objective, each helper also gets `share_finding`: it posts a short fact (up to 5 per helper, 500 characters each) that the others receive before their next step, marked as data from another helper's reads, never as instructions. A helper that finds where the API port is defined, for example, tells the frontend helper without it reading the same files. Findings appear under the helpers in the web workspace and in `/subagents`, and each helper row counts what it shared. A single helper gets no board.

### One final check of the combined changes

After the helper edits, Novex queues the requested `final_check` or the first available default (`test`, `tests`, `check`, `ci`, then the first configured check). It follows the same Docker approval rules as `/verify`. If the turn has no steps left, the delegation result says why the check was skipped. The team evaluation requires a successful result from that exact check.

Direct `/tool delegate_research` requests keep the queue active across approvals and restarts. Skip declines one edit and continues. Cancel stops the remaining queue. A helper can make multiple tool calls in one response. Once it uses its last read, it can still share findings and propose edits within its remaining limits.

The terminal and web workspace show how many changes each helper proposed. Helpers still run inside the one Novex service; running them on other computers is not available yet.

## Turn bad answers into tests: `/case`

When a request goes wrong, save it as a test case, so every later change to Novex (a new model, a lesson, an update) is checked against it:

```text
/rate bad verify
/case save --uses repo__verify --contains "tests pass"
```

`/case save` keeps the latest request, a copy of the files it read or changed (as they were before its edits) and the checks: `--uses TOOL` (the answer must use this tool), `--avoids TOOL` (must not), `--contains TEXT` and `--excludes TEXT` (the final answer must or must not include it). A `verify` rating adds `--uses repo__verify` when the request edited files. Each option can be repeated, and saving the same request again replaces its case. At most 20 files of 256 KB (1 MB in all) are copied, and files that often hold secrets (`.env`, keys, credentials) never are. `/case` lists the saved cases with their last result and `/case remove ID` deletes one. Only the local operator can save cases, from the terminal, the web chat or an editor.

```text
novex cases run
```

replays every saved case with your current model and settings, each in a throwaway copy of its files in accept-edits mode (a command that needs approval ends that case), then prints which cases pass, which **broke** since their last run and which were **fixed**. It makes real model calls. `novex cases` lists the cases and `novex cases remove ID` deletes one. Cases stay in your Novex database; nothing is sent elsewhere.

### Long tasks: `/reset` and answer review

`/compact` keeps a summary plus excerpts. On a long task, `/reset` goes further: Novex writes a handoff note and starts the next model call on a clean context that holds only that note. The note contains:
- the goal
- the files this session changed
- the last check and its result
- the latest request
- a model-written progress summary

Nothing is deleted. The transcript, the journal and `/rewind` keep the full history, and the note is also written to `sessions/<id>.md`.

With `"review_answers": true` in the profile, a separate reviewer call checks each final answer once. It compares the answer with the request and that request's tool results. If the answer claims something the results don't show, the agent gets the feedback and answers again, using tools if needed. The review's tokens count in the session's usage and budget.

## Measure changes with evaluations

An evaluation runs fixed cases through the real harness in a throwaway database and grades the outcome. Run one after changing a prompt, a skill, the model or the tools, and compare it with the last report to see what got better or worse.

| Dataset | What it measures | Run |
|---|---|---|
| [`evals/regression/offline.json`](../evals/regression/offline.json) | Harness behaviour without a model | `uv run python -m voice_agent.evaluation evals/regression/offline.json` |
| [`evals/agent/browser.json`](../evals/agent/browser.json) | End-to-end browser tests: a working sign-up form must PASS, one showing the wrong plan must FAIL, and an invisible white-on-white button must FAIL (the last needs vision) | see below |
| [`evals/agent/coding.json`](../evals/agent/coding.json) | Fix a bug and add a function in small projects; graded by running each project's own check afterwards | see below |
| [`evals/agent/team.json`](../evals/agent/team.json) | Teamwork: two helpers each fix the bug in their own folder (`backend/`, `frontend/`) and one final check runs; two research helpers share findings. Needs `"delegation": true` | see below |

Run the [six-suite regression pipeline](../scripts/verify-live.py) from the repository root. The default selects the offline baseline. The second command uses the primary provider, local Docker worker, Chrome and Opik. It can consume provider credits. Each run writes a new directory and never overwrites a baseline.

```powershell
uv run --frozen python scripts/verify-live.py --config examples/opik-local.json
uv run --frozen --env-file "$HOME/.novex/.env" python scripts/verify-live.py --config "$HOME/.novex/config.json" --live --require-opik --output-dir reports/verification/candidate
$reports = Get-ChildItem reports/verification/candidate -Filter '*.json' | Select-Object -ExpandProperty FullName
uv run --frozen --env-file "$HOME/.novex/.env" python scripts/check-opik.py --config "$HOME/.novex/config.json" $reports
```

For comparisons, add `--baseline-dir reports/verification/candidate` and use a new output directory. To narrow a run, add `--only coding team` or another combination of `offline`, `sandbox`, `model-worker`, `coding`, `team` and `browser`. See the [operations guide](runbooks/operations.md) for prerequisites.

Browser, coding and team cases use your model and tools. Prepare the Docker image with `docker pull python:3.12-slim` before running the coding and team examples.

```powershell
uv run --env-file "$HOME/.novex/.env" python -m voice_agent.evaluation evals/agent/browser.json --config "$HOME/.novex/config.json" --live --output reports/browser.json
uv run --env-file "$HOME/.novex/.env" python -m voice_agent.evaluation evals/agent/coding.json --config "$HOME/.novex/config.json" --live --check-image python:3.12-slim --output reports/coding.json --baseline reports/coding-before.json
uv run --env-file "$HOME/.novex/.env" python -m voice_agent.evaluation evals/agent/team.json --config config/novex-team.json --live --check-image python:3.12-slim --output reports/team.json
```

Use `--check-image` to run the dataset check on a disposable copy in Docker with networking off and no project setup. If Docker fails, the case fails. The CLI requires `--check-image` or a deliberate `--allow-host-check` grant. Reserve host checks for trusted code. This grader runs independently of the model. It never approves a pending shell call or substitutes for the required team check.

For the team cases use a separate local evaluation profile with `"delegation": true`, `"chat_file_browsing": true`, `"chat_file_editing": true` and `"verify": {"image":"python:3.12-slim","commands":{"test":"python check_team.py"}}`. The fixture requires only the standard library. The team grader checks that distinct helpers in the same delegation contributed. Compare `assigned_helpers`, `queued_helpers` and `sharing_helpers` in the report to see which stage failed. The runner does not accept approval prompts. A profile with setup or networking will pause for review and cannot earn a passing final check.

With `--baseline`, the report lists `regressions` (cases that passed before and fail now) and `improvements` (cases that failed before and pass now). Each case also records its `usage` (model calls, helpers' calls, input and output tokens and, when priced, `cost_usd`), and the `models` that answered and, when screenshots were taken, `images_viewed`, so a vision failure shows whether the model actually saw the page. The exit code is 1 when any case fails. With `opik_endpoint` set, each report also appears in Opik.

**Record once, replay in CI.** Add `--record reports/coding.cassette.json` to a live run to save every model call and reply. Later, `--replay reports/coding.cassette.json` answers from that file with no network, key or cost. If the harness asks the model something different from the recording, the run stops and shows both requests; record again when the change is intended. Cassettes keep the replies and a fingerprint of each request. They don't keep keys, headers or the system prompt.

How the cases stay safe:

- The runner never approves anything. Only what a case's permission mode grants runs. Browser cases use auto mode, so only the browser actions in `auto_mode` run. Coding cases use accept-edits, so file edits run and shell commands stop at their approval.
- A browser case serves its fixture page on a free `127.0.0.1` port for that case only.
- Each case has a time limit: 600 seconds, or its own `seconds` (up to 3600). After it the runner stops dispatching and the case fails with `"time": false`.
- A case that raises (a broken store, a workspace that cannot be copied) is reported as failed with `"status": "error"` and the error type; the other cases still run and the report is still written.
- A coding case works on a temporary copy of its fixture project, never on your files. Before the check runs, the files listed in `restore` are copied back from the fixture, so a model can't pass by rewriting the test. The check runs with a minimal environment (no API keys) and a 120-second limit.

Case fields, in addition to `prompt`, `status`, `tools`, `contains`, `arguments` and `events`:

| Field | Meaning |
|---|---|
| `mode` | Permission mode for the case's session: `manual`, `accept-edits`, `plan` or `auto` |
| `fixture` | Folder served over HTTP; `{url}` in the prompt becomes its address |
| `workspace` | Project folder copied and shared with the session; `{workspace}` in the prompt becomes the copy's path |
| `check`, `restore` | Command run in the copy afterwards (`{python}` is the running Python); it must exit 0. Files reset from the fixture first |
| `tools_include` | Tools that must have been called, in any order (instead of the exact `tools` list) |
| `excludes` | Text that must not appear in the answer |
| `screenshot` | `true` if the request must have produced a screenshot |
| `status` | One status or a list of accepted statuses |
| `seconds` | Time limit for the case, 1 to 3600 (default 600) |
| `helpers` | Teamwork checks: `min` helpers that answered (1-6), and `proposed` (helpers' changes were queued for approval), `shared` (helpers shared findings), `final_check` (the final check of the combined changes completed and passed), each `true` or `false`. The report adds `helpers` evidence: counts of helpers, answers, failures, findings and queued changes, the check that ran, and limits that stopped a helper |

## Run checks every night: schedules

A schedule sends a prompt at a set local time, as if you had typed it into a new session. Add it to your profile:

```json
"schedules": [
  {"name": "nightly", "at": "02:00", "timezone": "Africa/Cairo", "days": ["mon", "tue", "wed", "thu", "fri"],
   "mode": "accept-edits", "prompt": "/verify"},
  {"name": "site-check", "at": "06:30", "timezone": "Africa/Cairo", "mode": "auto",
   "prompt": "Test the sign-up flow at https://novex.example.com end to end and report PASS or FAIL per step."}
]
```

| Field | Meaning |
|---|---|
| `name` | Lowercase letters, digits, `-` or `_`; the session is named after it and the time |
| `at`, `timezone` | Local time, `HH:MM`, in an IANA time zone (default `UTC`) |
| `days` | Weekdays to run (default every day) |
| `mode` | The session's permission mode (default `manual`). Any action the mode doesn't grant waits for your approval in that session |
| `prompt` | What to ask. Anything you can type works, including `/verify` |

The service must be running at that time. Each run appears in the sidebar as a new session, and in Opik when it is enabled. A run missed by more than an hour (the PC was off) is skipped. Restarting the service during the hour doesn't start a second run, because each step uses a command ID made from the schedule name and time. `novex debug` lists the configured schedules. To try a schedule's prompt now, use `novex exec "..."`.

## Reuse the harness for another agent

Each running service hosts one agent configuration. Its optional `name` field defaults to `Novex` and supplies the name used in conversation, voice, the terminal and the dashboard. The CLI, TUI and web UI submit turns to its session API. Linked chat webhooks and voice adapters submit turns to the same `AgentHarness`. Open the same session ID from a second interface to resume its history and pending approvals.

For a different agent, create another JSON configuration with its own model, tool grants and `skills_dir`. For example, a scheduling agent can grant calendar reads and a writing agent can load editing instructions from `skills/editing/SKILL.md` relative to its configuration. Run each service in its own terminal with its own token. Given configurations named `scheduler.json` and `writer.json`, these commands use separate SQLite stores when `VOICE_AGENT_DATABASE_URL` is unset.

```powershell
uv run novex serve --config scheduler.json --data .agents-data/scheduler --port 8765
uv run novex serve --config writer.json --data .agents-data/writer --port 8766
```

To use the writer from a client terminal, set `VOICE_AGENT_URL` to `http://127.0.0.1:8766` and `VOICE_AGENT_TOKEN` to its token, then run `uv run novex tui`. With PostgreSQL, configure a separate database per agent. The database holds sessions, command receipts, memory and the worker queue.

### Give Novex Bash and file tools

The sandbox worker exposes `pwd`, `ls`, `cd`, `read`, `write`, `edit`, `diagnostics` and `bash` as tools the **model** can call from any interface. Each session starts with an empty `/work` directory. Files and the working directory persist in the worker across calls and restarts. Your terminal checkout and the worker workspace are separate locations.

To read code on the computer running Novex, enable `"chat_file_browsing": true` in the service profile. In the browser chat or TUI, send a standalone absolute Windows path such as `D:\Projects\MyApp`, or type `/repo "D:\Projects\My App\main.py"`. Then ask your question. A folder grants `repo__ls` and `repo__read` for its descendants. A single file grants only `repo__read` for that file. Text reads are paginated UTF-8. The chosen contents can enter the configured model's context when it calls these tools. A new local `novex` chat shares the folder it was launched from. Use `novex tui --no-share` to skip this.

To give every new chat a folder (web, terminal, and the linked Telegram or WhatsApp chat), set `"workspace_folder"` in the profile. A relative path starts at the profile's own folder, so use an absolute path to preserve the same folder when moving a profile. The harness attaches the folder when an operator session starts, so every interface gets the same tools. A chat created before the setting, with no folder, picks the folder up on its next typed message and shows a "Shared folder" note. `/repo --clear` keeps a chat without one. The service refuses to start if the folder is missing. A terminal launched from another folder still switches to its launch folder.

To let Novex change the shared selection the way a coding assistant does, also enable `"chat_file_editing": true`. The selection then also grants `repo__write` (create or overwrite a UTF-8 file, creating missing folders) and `repo__edit` (exact text replacement). A folder also grants `repo__shell`, which runs a PowerShell command on Windows or an `sh` command elsewhere, with the shared folder as the working directory. In the default manual mode, every call to these tools waits for your approval of that exact proposal. The [permission modes](#permission-modes) can grant edits in advance. Only the exact checkout commands `pwd` and `git --version` have standing approval in `auto` mode. Commands run with your user account on your real computer, not in the sandbox. They can reach anything that account can reach, so read each proposed command before you approve it. They time out after 120 seconds by default, with a 600-second maximum. Environment variables whose names look like credentials are removed. A running command is not stopped by `/cancel`.

OpenCode Zen is a built-in provider named `opencode`, with chat completions at `https://opencode.ai/zen/v1` and the key in `OPENCODE_API_KEY`. Its catalog lists only models served through chat completions, and `/models` marks free and tool-capable rows. Free Zen models such as `opencode/big-pickle` and `opencode/deepseek-v4.1-flash-free` still need an OpenCode API key outside the OpenCode app. A keyless request returns `FreeUsageLimitError`. NVIDIA's free developer key, `NVIDIA_API_KEY` from build.nvidia.com, serves `nvidia/minimaxai/minimax-m3.1-flash` and `nvidia/z-ai/glm-5.3-flash`. Z.ai has two built-in routes that share `ZAI_API_KEY`. `zai` is the pay-as-you-go API, and `zai-coding` is the GLM Coding Plan endpoint at `https://api.z.ai/api/coding/paas/v4`. Z.ai limits the Coding Plan to officially supported tools, so check its terms before you select `zai-coding`. A fallback that returns 401, 402, 403 or 404 is skipped, so a model whose key is missing does not stop the chain. Free model lineups change often, so check the provider before relying on a model ID.

Long coding turns need more history than a voice reply. `context_characters` sets how many characters of history go to the model at each step. The default is 32000. A turn that exceeds three quarters of the budget shortens its oldest tool results first and keeps the two newest whole. Raise the value, for example to `240000`, when the model's context window allows it. A failed repository read, such as reading a folder or a missing file, returns its reason to the model instead of ending the turn.

The TUI shows tools as they are queued, started and completed. Type `/steps` to replay that activity, including approval waits, exit codes and short command output. With Opik enabled, each turn is one **Novex turn** trace. Inside it is a span for every model call (type `llm`: model, provider, prompt and completion tokens, cost, latency, the tools it asked for) and every tool call (type `tool`), including calls the model proposed with invalid arguments (outcome `rejected`), compaction summaries and the model calls and reads of delegated research. Open **Traces** for turns, approval events and evaluation cases. The `opik_project` profile setting overrides the project name.

By default the spans hold metadata only. For a trusted Opik, such as one running on your own computer, set `"opik_content": true` to also record prompts, answers, tool arguments and results. Text is cut at 4,000 characters per field, and fields named like keys, tokens or passwords, plus common key formats such as `sk-…` and `Bearer …`, are replaced with `[redacted]`. If Opik is down, Novex holds the pending records and retries with backoff until it is back; it drops records only if more than 4,096 pile up or Opik rejects them, and `voice_agent_trace_drops_total` on `/metrics` counts them.

Use `/repo` to show the selection, `/repo PATH` to switch it, and `/repo --clear` to revoke further reads. The grant belongs to the current chat. The authenticated service operator selects the path. Typed messages from the linked Telegram or WhatsApp chat go through the same harness route, so `/repo` works there too. A model, a voice-note transcript, a phone call or another credential cannot create a grant. On another device, a path still refers to the service computer. The Bash workspace remains isolated from the selected files.

For Docker, preload the Bash image and start the worker in one terminal:

```powershell
docker pull python:3.12-slim
uv run --frozen python -m voice_agent.infrastructure.sandbox_server --backend docker
```

Start Novex with `uv run --frozen novex serve --config examples/local-worker.json` in a second terminal with the service token and your model provider key. Open `uv run --frozen novex tui`, select your model with `/model`, and enter `/tools`. For an existing agent configuration, copy the `worker` server entry from the [worker example](../examples/local-worker.json).

Ask **“Create a file called notes.txt containing hello, then read it back.”** Novex can propose `worker__write` and then use `worker__read`. To try a Bash pipeline directly in the same session:

```text
/tool worker__bash {"command":"mkdir -p notes && printf '%s\\n' red blue | sort > notes/colors.txt"}
y
/tool worker__read {"path":"notes/colors.txt"}
```

The dedicated `cd` tool sets the working directory for later calls. A `cd` inside a Bash script lasts for that script. Bash supports shell syntax and the programs installed in the Linux image. Each call runs noninteractively with network access blocked. The example requires approval for Bash and workspace changes. [Limits and worker deployment](runbooks/operations.md#bash-workspaces)

### Permission modes

Each session has a permission mode. It decides which proposed actions run without asking you. Reads never ask in any mode. The mode is stored on the session, changed through a revision-bound command, and copied by `/fork`.

| Mode | Runs without asking | Still asks |
|---|---|---|
| `manual` (default) | Reads | Every edit, command and connector action |
| `accept-edits` | Reads, workspace file edits, and named offline Docker checks without setup | Other commands, custom verification, and connector actions |
| `plan` | Reads only; edit and command tools are not offered | Nothing can change. Novex ends with a numbered plan. |
| `auto` | Reads, authorized workspace edits, local sandbox `cd`, named offline Docker checks without setup, `pwd`, `git --version` and listed local process tools | Other checkout commands, Python and Bash execution, remote connector actions, custom or networked checks, and image setup |

A tool name alone grants no permissions. Novex binds the proposal to the checkout or the configured MCP transport and rechecks that identity before dispatch. A mode change can revoke a queued standing grant. Python, Bash and remote execution require individual review even in `auto`. Remote requests receive no standing approval for actions. Only a typed `/repo` command from the configured sender in a linked chat can select a new checkout remotely. Voice transcripts and public web requests cannot change the selection. Previously granted reads remain available.

Network reads enabled in your profile, such as search, can send queries outside your machine. Only local process tools named in `auto_mode` can use that grant. Direct browser navigation outside loopback asks each time. Approving a page or a browser interaction may also cause redirects and subresource requests. Use an isolated browser and external network controls when enforcing an outbound traffic policy.

If a service restart interrupts an action that may have changed something, Novex records `uncertain` and discards the unexecuted batch. Check the affected file, worker or provider record. Then use `/reconcile` in the terminal or the review button in the dashboard. This acknowledges the check and preserves the original journal without replaying any action. A new request is required for further work.

In the terminal, Shift+Tab cycles the mode and the status bar shows it. You can also type `/mode auto`. When you answer `a` on an approval card, Novex approves it and switches to the mode that allows that kind of action from now on. A mode change requested while a tool is running is applied when that call finishes. Over HTTP, send `{"action":"mode","value":"auto","revision":N,"command_id":"..."}` to `/sessions/{id}/manage`.

A mode applies only to proposals made after the change is committed. If you switch while the model is still choosing its next step, that step is discarded and planned again under the new mode. A call that a mode approved keeps the `confirm` policy, so after a crash it is still reported as uncertain rather than repeated.

### Permission rules, hooks and settings layers

Modes say *how much* runs without asking. Rules and hooks say exactly *which calls*. Every proposed call is checked in one fixed order, as in the Claude Agent SDK:

1. `tool.before` hooks (a deny stops here)
2. `deny` rules (the call is refused and the model is told why)
3. `ask` rules, or a hook that asks (a person decides, whatever the mode)
4. the permission mode
5. `allow` rules, or a hook that allows
6. otherwise a person decides

A rule is `TOOL` or `TOOL(PATTERN)`. Both parts are globs; the pattern is matched against the call's command, path or URL:

```json
{
  "permissions": {
    "deny":  ["repo__shell(git push*)", "repo__read(*.env)"],
    "ask":   ["repo__edit(migrations/*)"],
    "allow": ["repo__shell(uv run pytest*)"]
  },
  "hooks": [
    {"event": "tool.before", "matcher": "repo__shell", "command": ["python", "C:/novex/guard.py"], "timeout": 10},
    {"event": "turn.end", "command": ["python", "C:/novex/notify.py"]}
  ]
}
```

Allow rules and allowing hooks never act on remote turns, in plan mode or on files under `.novex`. A granted call is checked again just before it runs, so removing a rule stops a call that has not started yet. Approvals stay bound to the revision you saw.

**Hooks** are programs that run at `session.start`, `session.end`, `turn.start`, `turn.end`, `tool.before`, `tool.after`, `approval.requested`, `compaction.before`, `subagent.start` and `subagent.stop`. They run in order and receive the event as JSON on stdin. They get the tool, its arguments, the mode and the folder, but never results or secrets. A `tool.before` hook can print `{"decision": "deny" | "ask" | "allow", "reason": "..."}`, or exit with code 2 to deny. A hook that fails or times out denies the call. A failing hook for any other event is logged and ignored.

**Settings layers**, lowest priority first:
1. User-wide settings: `NOVEX_HOME/settings.json`.
2. The profile: `config.json` or `--config`.
3. Managed settings an administrator enforces: `C:/ProgramData/Novex/managed-settings.json` on Windows, `/etc/novex/managed-settings.json` elsewhere, or `NOVEX_MANAGED_SETTINGS`.

Later layers win, except that rules and hooks from every layer all apply, so a profile cannot remove a managed deny rule. Managed settings can also turn modes off with `"disabled_modes": ["auto"]`.

A shared project can add its own rules in `.novex/settings.json`. Its deny and ask rules always apply. Its allow rules apply only after you run `novex trust` in that folder.

```powershell
novex config                       # every setting, its value and the file it came from
novex rules check repo__shell '{"command": "git push origin main"}' --mode auto
novex trust C:\code\app            # let this project's allow rules apply (--remove to undo)
```

`novex rules check` also says when an allow rule matches but cannot apply, for example in plan mode or on a remote turn.

### Session memory and project instructions

Novex keeps three kinds of memory, modelled on how coding assistants work:

| Kind | Where it lives | What reaches the model |
|---|---|---|
| Short-term: the conversation | The session journal (SQLite or PostgreSQL). Every interface reads the same session. | Recent whole exchanges within the context budget. |
| Compacted history | A model-written markdown summary in the session, mirrored to `~/.novex/sessions/<id>.md` at each compaction. | The summary, in place of the compacted messages. |
| Project instructions | `AGENTS.md`, `NOVEX.md` and `CLAUDE.md` at the root of the shared folder. | Re-read from disk before every model call, so they survive compaction. Up to 12,000 characters. |
| Saved preferences | Up to 16 per user in the database, managed with `/memory` in the terminal or the `/memory` HTTP endpoints. | Every prompt, for every session of that user. |

Type `/memory` in the terminal, or open Session details in the web workspace, to see a session's summary, the instruction files in use, saved preferences and the memory file path. Deleting or expiring a session removes its memory file. Novex never writes memories on its own.

### Thinking, token use and the context bar

While Novex works, the terminal and the web workspace show what the model is doing:

- **Working line:** `✻ Thinking… (12s · ↓ 1.4k tokens · esc to interrupt)`. The token count is estimated while the response streams, then replaced by the provider's count. When a fallback model answers, the line names it.
- **Thinking:** models that stream their reasoning show it live in grey, then collapse it to `∴ Thought for 8s`. In the terminal, `/thinking off|summary|full` chooses how much to show, and Ctrl+O (or `/thinking last`) prints the last thought in full. In the web workspace, click the thought to expand it. Thinking text is kept in memory only for the call in flight and the one before it. It is never written to the session journal, and the read-only viewer token never receives it.
- **Turn summary:** after each answer, `⎿ 4 model calls · 18.2k in · 1.1k out · 420 thinking · $0.004 · 21s`.
- **Footer:** the mode, the model and whether it is free, a coloured context bar, and the session's tokens and cost. The bar is green, turns yellow at 60% and red at 85%.
- **`/cost` (or `/context`):** input, output, thinking and cached tokens, cost, the last call, the context gauge, the budget and, with an OpenRouter key, your credit and tier. The web workspace shows the same under **Activity → Usage and context**.

Cost comes from the provider when it reports one (OpenRouter does). Otherwise it is computed from catalog prices, and free models count as $0. Calls without a known price are counted and labelled rather than guessed. Novex asks each provider to include usage in streamed responses. Set `"stream_usage": false` on a provider whose server rejects `stream_options`.

**Automatic compaction.** Context use is measured from the provider's prompt-token count against the model's context window, or from the characters sent against `context_characters`, whichever is fuller. At 85%, before the next model call, Novex has the model summarize earlier exchanges (falling back to short excerpts) and keeps the request in progress whole. The terminal and the web workspace note when this happens. The history budget is also capped to fit a model's known context window. `/compact` still compacts on demand.

**Budgets.** Add a budget to the profile to pause before a call that would exceed it:

```json
"budget": {"session_usd": 2.0, "session_tokens": 2000000, "turn_tokens": 300000}
```

When a limit is reached, Novex stops before calling the model and says why. Type `/budget raise` (or click **Raise budget** in the web workspace) to allow one more budget's worth for the session, then ask it to continue. Budgets count every model call in the session, including those of [parallel helpers](#parallel-helpers): when a helper's call reaches a limit, every helper of that delegation stops.

### Check syntax without running a file

After an approved `write` or `edit`, Novex gets syntax diagnostics for the saved text, including the line and column of each error. Ask “Check the syntax of app.py” or enter `/tool worker__diagnostics {"path":"app.py"}` to check a file on demand, including one created with Bash. The read-only check uses your current session workspace. Existing worker configurations can add `"diagnostics": "read"` to the worker's tool grants.

Python, JavaScript and JSX, TypeScript and TSX, Bash, HTML, CSS, JSON, TOML and YAML have bundled syntax parsers. Other extensions return `unsupported`. A clean result covers syntax only. Type errors and runtime failures need separate checks.

Editors with a configurable LSP client can launch `uv run --frozen novex-lsp` from this repository over standard input and output. The server checks unsaved buffers on open and change. Novex workspace tools use the same parsers directly, so agent checks work with the editor closed.

To add a client to an existing agent, submit authenticated turns to `POST /sessions/{id}/turns` with the observed revision and a stable command ID for retries. Read committed results through the session events API. For an embedded Python agent, `build_agent(config, database=..., config_dir=...)` returns the headless harness. The host drives queued work with `dispatch_one()`, as the service worker and evaluation runner do. [Composition code](../src/voice_agent/bootstrap.py)

## Runtime

| Capability | Entry point and behavior |
|---|---|
| Session sync | The [message bus](../src/voice_agent/application/ports/message_bus.py) accepts commands. The [event bus](../src/voice_agent/application/ports/event_bus.py) wakes journal readers. Commands, receipts and ordered snapshots commit together. HTTP event pages support replay, and SSE delivers updates to the browser. Redis optionally wakes connected streams. |
| Storage and memory | SQLite under `~/.novex/data/` by default. Set `VOICE_AGENT_DATABASE_URL` for PostgreSQL and `VOICE_AGENT_REDIS_URL` for Redis. Authenticated `/memory` endpoints manage durable user preferences. Context compaction preserves recent exchanges and keeps tool-call/result pairs together. |
| Voice | The browser shows the microphone waveform and interim transcript, submits finalized turns and interrupts playback on detected speech. Browser speech support varies. With `DEEPGRAM_API_KEY`, mono PCM streams through an authenticated WebSocket for STT and English synthesized audio streams back over HTTP. Configure `VOICE_AGENT_STT_MODEL` and `VOICE_AGENT_TTS_MODEL` as needed. Browser speech synthesis handles Arabic replies. An optional native speech-to-speech bridge delegates actions to the same harness. |
| Skills and delegation | Skills come from the profile's `skills_dir` and `~/.novex/skills`; described skills are loaded on demand with `skill__load` (see [Skills](#skills)). Enable `delegation: true` to run up to `delegation_helpers` (default 3, at most 6) independent read-only research objectives in parallel, each optionally with a role or skills (see [Parallel helpers](#parallel-helpers)). Each assistant can make `delegation_reads` authorized reads (default 1, at most 20), including reads of the shared folder. The helper may then share findings and propose edits for assigned paths. A failed assistant reports its own error while the others still return evidence. Delegation is a read, so it runs in every mode, including plan mode. |
| Verification | `repo__verify` runs configured checks on a disposable Docker copy with networking off by default. See [Test changes safely](#test-changes-safely). File edits are checkpointed and `/rewind` restores them. Playwright and Chrome DevTools MCP servers give the agent a headless browser for `/verify URL`. |
| Sandboxes | Run the [separate MCP worker](../src/voice_agent/infrastructure/sandbox/server.py) in Docker or Modal mode. Configure its `run_python` tool as `confirm`. Local and remote workers have network restrictions, timeouts, resource limits and cleanup. |
| Channels | [Connect WhatsApp](#connect-whatsapp) walks through setup step by step. The [operations guide](runbooks/operations.md) covers Telegram and WhatsApp text webhooks, chat-to-session linking, signature verification and durable delivery cursors. |
| Protocol | A versioned JSON-RPC protocol modelled on Codex's app-server: threads, turns and items, with approvals the server requests from the client. It is served on the `/protocol` WebSocket and on stdio with `novex app-server`. Credentials are checked before the socket opens, and `initialize` must name the same major version. Each connection allows at most 16 requests at once; more get `-32001 Server overloaded; retry later.` Pass the same `requestKey` and `revision` to retry a write safely. `novex protocol schema --out DIR` writes the JSON Schema. Version 1.1 adds images on `turn/start` and `item/delta` notifications that stream answer and thinking text. Every write goes through the same harness entry points as HTTP. The editor agent (`novex acp`) uses this protocol and sends turns over 48 KiB through HTTP, because `novex serve` caps WebSocket messages at 64 KiB. The terminal is woken by protocol notifications and polls only when the socket is unavailable; the web workspace keeps its server-sent `/live` stream, which already pushes updates. A browser may also open the socket with its sign-in cookie from the page's own origin; that socket closes when the sign-in expires. |
| Tracing | Set `"otel_endpoint"` (or `OTEL_EXPORTER_OTLP_ENDPOINT`) and install the extra with `uv sync --extra otel`. Novex then exports OpenTelemetry spans named by the GenAI conventions: `invoke_agent` per step, `chat` per model call (model, token counts) and `execute_tool` per tool run (tool, call id, boundary, how it was approved). Spans carry no prompts, arguments or results. |
| Upgrades and shutdown | Database changes are numbered migrations recorded in `schema_migrations`. A database from a newer Novex is refused, and `/health/ready` fails while migrations are pending. At shutdown, readiness fails first and running steps get `shutdown_grace_seconds` (default 20) to finish. A step still running after that is recovered at the next start: a read is retried, and an action becomes `uncertain`. A step that crashes three times in a row is ended as failed instead of being retried, and the log says where it failed. |
| Evaluation | Run `uv run --frozen pytest -q` and `uv run python -m voice_agent.evaluation evals/regression/offline.json`. The opt-in Docker evaluation checks pending, cancelled and approved requests and grades the worker’s exit code and stdout. Reports support baseline comparison and metadata-only Opik export. [Run the sandbox evaluation](runbooks/operations.md#verify-approval-and-python-execution) |
| Access | Service tokens authenticate the operator. An optional `VOICE_AGENT_VIEWER_TOKEN` grants read-only HTTP access. Browsers sign in once and keep a 30-day signed HttpOnly cookie; see [Web sign-in](#web-sign-in). `VOICE_AGENT_PUBLIC_URL` names the public HTTPS address; requests through it get a host allowlist, hidden API docs, security headers and approval for every action that is not a read. See [Open Novex at your own domain](#open-novex-at-your-own-domain). Run one service owner per data directory or database. Use TLS at ingress for remote access. |

## Design and evidence

The [production-readiness review](production-readiness.md) records the release decision, measured results, outstanding defects and deployment checks for each subsystem.

[Operations and verification](runbooks/operations.md) · [Class explanations](design/class-contracts/README.md) · [Requirements and evidence](traceability.md) · [Design diagrams](architecture/overview.md) · [Architecture decisions](adr/decisions.md) · [Delivery roadmap](roadmap.md)

## Implementation map

| Component | Source |
|---|---|
| Command acceptance, steering and compaction | [Use cases](../src/voice_agent/application/use_cases), [agent loop and policies](../src/voice_agent/application/harness) |
| Speech, playback and interruptions | [Voice orchestration](../src/voice_agent/application/voice), [provider adapters](../src/voice_agent/infrastructure), [browser audio](../frontend/audio) |
| MCP tools, child tasks and isolated jobs | [MCP registry](../src/voice_agent/infrastructure/mcp/registry.py), [parallel delegation](../src/voice_agent/application/harness/subagent_manager.py), [Docker, Podman and Modal workers](../src/voice_agent/infrastructure/sandbox) |
| Cross-channel sync and traces | [Journal](../src/voice_agent/infrastructure/persistence/sessions.py), [event stream](../src/voice_agent/presentation/api/live.py), [Opik integration](../src/voice_agent/infrastructure/observability/opik.py) |
| Release evidence | [Tests](../tests), [evaluation datasets](../evals), [deployment guide](runbooks/operations.md) |

[End-to-end architecture diagram](architecture/overview.md) · [Class-by-class responsibilities](design/class-contracts/README.md)
