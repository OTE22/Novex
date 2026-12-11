# Novex - CREATED BY OTE22-ALIABBASS

Novex is a tool-driven agent with CLI, interactive terminal, FastAPI, web and voice interfaces. Ask “What’s on my calendar tomorrow?” and the model selects a tool advertised by your external connector. That connector owns the calendar, account authorization and event semantics. Adding another business system uses the same registry.

## Start on Windows

From the repository root, install the locked dependencies and start the local service:

```powershell
uv sync --frozen
$env:VOICE_AGENT_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$server = Start-Process -FilePath ".\.venv\Scripts\novex.exe" -ArgumentList "serve" -WindowStyle Hidden -PassThru
```

Run `uv run novex web` to open **http://127.0.0.1:8765/** already signed in, or enter the service token once in the browser (PowerShell can copy it with `$env:VOICE_AGENT_TOKEN | Set-Clipboard`). See [Web sign-in](#web-sign-in). For an interactive terminal, run `uv run novex tui --timezone Asia/Beirut`. CLI commands include `start`, `list`, `show`, `tools`, `turn`, `approve`, `cancel`, `end` and `events`. Reopen the same session with `tui --session ID`. Stop the example background process with `Stop-Process -Id $server.Id`. API documentation is at `/docs`.

To reuse a token across restarts, store it as `VOICE_AGENT_TOKEN=...` in the Git-ignored `.env` file in the repository root. To start the service manually, run `uv run --frozen --env-file .env novex serve`. `novex web` reads it from there, so you don't need to paste it. The [environment template](.env.example) lists optional settings for models, voice and messaging.

### Web chat

### Web sign-in

You sign the browser in once, not on every visit:

- **From a terminal:** `novex web` opens the workspace signed in, and `novex web SESSION_ID` or `/web` inside the terminal opens a specific chat. The link is valid for two minutes, works once, and never contains the token. On a remote server, `novex web --print` prints the link so you can open it on another device.
- **In the browser:** choose **Connect to service** and paste the token. The service swaps it for a cookie, and the page does not keep the token.

The cookie lasts 30 days. JavaScript cannot read it (`HttpOnly`), other sites cannot send it (`SameSite=Strict`), and it is HTTPS-only when the service is reached over HTTPS. Any change sent with the cookie must come from the workspace's own origin. Opening the workspace renews the cookie. **Sign out** in the Workspace panel clears it. Changing `VOICE_AGENT_TOKEN` signs out every browser at once, because cookies are signed with a key derived from that token. A cookie from `VOICE_AGENT_VIEWER_TOKEN` stays read-only and cannot create sign-in links. Scripts and the terminal still send the bearer token in an `Authorization` header.

Open **http://127.0.0.1:8765/** and sign in as above. On a phone, use the sidebar button in the upper left. Choose **New chat** or resume a conversation from the sidebar. **Enter** sends a message and **Shift+Enter** inserts a new line. **Ctrl+K** or **⌘K** searches your chats.

The model menu at the top opens **Runtime configuration**. Choose a provider, enter its API key if required, and select **Use model**. In the composer, the microphone starts voice input and the sliders open voice settings. **Activity** opens session events, replay, tools and evaluation reports. Tool approvals appear directly in the conversation.

The service and Python wheel ship the built React client. To edit the frontend, run `npm ci` at the repository root, edit the components in `frontend/dashboard/src`, then run `npm run build:web` and reload the page.

### Interactive terminal commands

Type **`novex`** from any directory to start a chat. To install the command on a new machine, run `uv tool install --editable .` from this checkout, then `uv tool update-shell` and open a new terminal. The editable installation reads the checkout's `.env`. A bare launch starts the configured local service on port 8765 if needed. Use `novex resume SESSION_ID` to reopen a conversation on the running service. Inside the repository, `uv run --frozen novex` also opens the TUI.

While Novex works, the status line shows the current tool and elapsed time. Type a new message to steer the turn or **/** to see commands with descriptions. Use **↑/↓** to highlight a command and **Enter** to run it. Type `/help codex` to include deferred integrations. [Terminal command inventory](docs/codex-terminal-commands.md)

Enter **/models** to open the provider list. Highlight a provider and press **Enter**. For a hosted provider, paste the API key into the masked field or press **Enter** to reuse a configured key. A keyless local engine goes straight to its model list. Type to filter models, then use **↑/↓** and **Enter** to activate one across the running service. **Esc** goes back. Scripts can still use `novex models PROVIDER` and `novex model PROVIDER/MODEL-ID`.

The service stores keys entered here under its data directory in `provider-keys/`, scoped to the provider ID, endpoint and configured credential variable. Windows uses the service account's DPAPI protection. On POSIX the directory and files are owner-only. These keys take precedence over the corresponding environment credentials. The selected primary model lasts for the running service. Set `model` in your agent JSON to select the startup default.

Type `/help` at the `>` prompt to see the command list. From your shell, run `uv run novex list` to find a session ID and `uv run novex resume SESSION_ID` to open it. Existing scripts can continue using the `voice-agent` command.

| At the prompt | Behavior |
|---|---|
| `/new` or `/clear` | Start a new session in the current session's timezone. The previous history and pending work stay accessible by ID. Linked channels keep following the session to which they were linked. |
| `/sessions` or `/resume` | List the sessions accessible to your credential. Use `/resume ID` to switch this terminal to one of them. |
| `/history` | Print the active session's recorded messages, tool calls and results. |
| `/usage` or `/stats` | Show user turns, the last model context size in characters, and cumulative main-agent token counts and cost when the provider reports them. Missing usage appears as `unreported`. Delegated model usage is currently omitted. |
| `/models [PROVIDER [SEARCH]]` | Open the interactive provider and model picker. Supply a provider to print its catalog, optionally filtered by search text. |
| `/model [PROVIDER/MODEL-ID]` | Show or select the service-wide primary model. Previously configured model names also work. |
| `/fork`, `/side QUESTION`, `/plan PROMPT`, `/goal TEXT` | Branch a transcript, ask a side question, research read-only and write a plan, or track a persistent objective. |
| `/mode [manual\|accept-edits\|plan\|auto]`, Shift+Tab | Show or set the permission mode. Shift+Tab cycles manual → accept edits → plan → auto. See [Permission modes](#permission-modes). |
| `y`, `a`, `n` | Answer an approval card: yes; yes and switch to the mode that allows this kind of action; or no. `/approve` and `/cancel` still work in scripts. |
| `/rename NAME`, `/archive`, `/export FILE` | Name or archive an idle session, or export its transcript to a new Markdown file on this client. |
| `/quit` or `/exit` | Disconnect the terminal. Use `/end` to close the session itself. |

Use `/tool NAME [JSON]` for a direct tool call. For ordinary text beginning with a slash, enter two leading slashes, as in `//draft`, to send `/draft` to the agent.

At the interactive `>` prompt, type `/skills` to list the skill names loaded by the server. Configure `skills_dir` in your agent JSON to load skills. The path is relative to that JSON file. For example, a config in `examples/` can use `"skills_dir": "../skills"` to load the bundled `concise-answers` skill.

Type `/compact` after a turn finishes to shorten future model prompts. The model writes a markdown summary of the earlier conversation (goal, key facts and decisions, files and changes, open tasks, preferences), which replaces those messages in future prompts. If that call fails, bounded excerpts of up to eight recent exchanges are kept instead. The full transcript stays in the journal for replay. Pending approvals retain their original arguments and revision. A short conversation can already be compact enough. The commands are also available as `novex skills` and `novex compact SESSION_ID --revision REVISION`.

## Connect your model and external tools

### Web search and everyday tools

To add the everyday tools to your current agent, set `VOICE_AGENT_EVERYDAY_TOOLS=1` in `.env` and restart the service with the same profile. You can also set `"everyday_tools": true` in the agent JSON. An explicit profile setting takes precedence over the environment. The [minimal tools profile](examples/everyday-tools.json) works with direct tool calls before you select a model.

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

Set `"model"` in the agent JSON to keep a choice across service restarts. The [model-provider example](examples/model-providers.json) shows a paid OpenRouter model and a custom local NIM endpoint. Start it with `uv run novex serve --config examples/model-providers.json`. To enable automatic fallback, explicitly add selections such as `"fallbacks": ["local-nim/YOUR_DEPLOYED_MODEL_ID"]`. Only configured routes participate in automatic fallback. Switching in the terminal or dashboard affects all clients of the running service.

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

1. Copy [the example configuration](examples/agent.json) to a local file. It uses Google's external Calendar MCP endpoint as a read-only example. Keep it for Google Calendar or substitute your own authorized Streamable HTTP MCP endpoint. Use its exact advertised tool names. Mark trusted lookups as `read` and operations requiring review as `confirm`. The connector must already have access to the desired account.
2. Set the referenced credential environment variables on the server. The model endpoint accepts tool-capable chat completions. Configure a local endpoint or an enabled hosted model and its identifier. Optional `fallbacks` use the same configuration shape.
3. Set `VOICE_AGENT_CONFIG` to the configuration path and start or restart `novex serve`. An empty configuration starts the UI with an empty tool catalog. Natural-language reasoning requires a model. Explicit tool invocation works with the connector alone.

```powershell
uv run novex tools
$s = uv run novex start --timezone Asia/Beirut | ConvertFrom-Json
uv run novex turn $s.id "Check my calendar for tomorrow" --revision 0
uv run novex show $s.id
uv run novex events $s.id --after 0
```

Add an entry under `servers` for each trusted MCP server and grant individual tools. The registry has no fixed tool count. Each model still has a context window and may cap the number of tool schemas accepted per request.

The tool name exposed to the model is `server__tool`. For a direct call, enter `/tool work__list_calendars {}` in the TUI, replacing the example arguments with the schema returned by your connector. Approval applies to the exact pending arguments and revision. A correction supersedes a pending proposal. If a confirmed write loses its response, the harness records an uncertain outcome for reconciliation at the provider.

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

To give every new chat a folder (web, terminal, and the linked Telegram or WhatsApp chat), set `"workspace_folder"` in the profile. A relative path starts at the profile's own folder, so `".."` next to `config/novex-local.json` means the checkout. The harness attaches the folder when an operator session starts, so every interface gets the same tools. A chat created before the setting, with no folder, picks the folder up on its next typed message and shows a "Shared folder" note. `/repo --clear` keeps a chat without one. The service refuses to start if the folder is missing. A terminal launched from another folder still switches to its launch folder.

To let Novex change the shared selection the way a coding assistant does, also enable `"chat_file_editing": true`. The selection then also grants `repo__write` (create or overwrite a UTF-8 file, creating missing folders) and `repo__edit` (exact text replacement). A folder also grants `repo__shell`, which runs a PowerShell command on Windows or an `sh` command elsewhere, with the shared folder as the working directory. In the default manual mode, every call to these tools waits for your approval of that exact proposal. The [permission modes](#permission-modes) can let edits, or routine commands as well, run without asking. Commands run with your user account on your real computer, not in the sandbox. They can reach anything that account can reach, so read each proposed command before you approve it. They time out after 120 seconds by default, with a 600-second maximum. Environment variables whose names look like credentials are removed. A running command is not stopped by `/cancel`.

OpenCode Zen is a built-in provider named `opencode`, with chat completions at `https://opencode.ai/zen/v1` and the key in `OPENCODE_API_KEY`. Its catalog lists only models served through chat completions, and `/models` marks free and tool-capable rows. Free Zen models such as `opencode/big-pickle` and `opencode/deepseek-v4.1-flash-free` still need an OpenCode API key outside the OpenCode app. A keyless request returns `FreeUsageLimitError`. NVIDIA's free developer key, `NVIDIA_API_KEY` from build.nvidia.com, serves `nvidia/minimaxai/minimax-m3.1-flash` and `nvidia/z-ai/glm-5.3-flash`. Z.ai has two built-in routes that share `ZAI_API_KEY`. `zai` is the pay-as-you-go API, and `zai-coding` is the GLM Coding Plan endpoint at `https://api.z.ai/api/coding/paas/v4`. Z.ai limits the Coding Plan to officially supported tools, so check its terms before you select `zai-coding`. A fallback that returns 401, 402, 403 or 404 is skipped, so a model whose key is missing does not stop the chain. Free model lineups change often, so check the provider before relying on a model ID.

Long coding turns need more history than a voice reply. `context_characters` sets how many characters of history go to the model at each step. The default is 32000. A turn that exceeds three quarters of the budget shortens its oldest tool results first and keeps the two newest whole. Raise the value, for example to `240000`, when the model's context window allows it. A failed repository read, such as reading a folder or a missing file, returns its reason to the model instead of ending the turn.

The TUI shows tools as they are queued, started and completed. Type `/steps` to replay that activity, including approval waits, exit codes and short command output. With Opik enabled, open **Novex → Logs → Spans** for executed tools such as `repo__read` and `worker__bash`. Open **Traces** for turns, approval events and evaluation cases. The `opik_project` profile setting overrides the project name.

Use `/repo` to show the selection, `/repo PATH` to switch it, and `/repo --clear` to revoke further reads. The grant belongs to the current chat. The authenticated service operator selects the path. Typed messages from the linked Telegram or WhatsApp chat go through the same harness route, so `/repo` works there too. A model, a voice-note transcript, a phone call or another credential cannot create a grant. On another device, a path still refers to the service computer. The Bash workspace remains isolated from the selected files.

For Docker, preload the Bash image and start the worker in one terminal:

```powershell
docker pull python:3.12-slim
uv run --frozen python -m voice_agent.infrastructure.sandbox_server --backend docker
```

Start Novex with `uv run --frozen novex serve --config examples/local-worker.json` in a second terminal with the service token and your model provider key. Open `uv run --frozen novex tui`, select your model with `/model`, and enter `/tools`. For an existing agent configuration, copy the `worker` server entry from the [worker example](examples/local-worker.json).

Ask **“Create a file called notes.txt containing hello, then read it back.”** Novex can propose `worker__write` and then use `worker__read`. To try a Bash pipeline directly in the same session:

```text
/tool worker__bash {"command":"mkdir -p notes && printf '%s\\n' red blue | sort > notes/colors.txt"}
y
/tool worker__read {"path":"notes/colors.txt"}
```

The dedicated `cd` tool sets the working directory for later calls. A `cd` inside a Bash script lasts for that script. Bash supports shell syntax and the programs installed in the Linux image. Each call runs noninteractively with network access blocked. The example requires approval for Bash and workspace changes. [Limits and worker deployment](docs/runbooks/operations.md#bash-workspaces)

### Permission modes

Each session has a permission mode. It decides which proposed actions run without asking you. Reads never ask in any mode. The mode is stored on the session, changed through a revision-bound command, and copied by `/fork`.

| Mode | Runs without asking | Still asks |
|---|---|---|
| `manual` (default) | Reads | Every edit, command and connector action |
| `accept-edits` | Reads, plus `__write` and `__edit` in the shared folder and the sandbox | Commands and connector actions |
| `plan` | Reads only; edit and command tools are not offered | Nothing can change. Novex ends with a numbered plan. |
| `auto` | Reads, edits, sandbox tools and routine `repo__shell` commands | Risky commands and every third-party connector |

In `auto` mode a command still asks when it deletes recursively, force-resets or pushes Git, publishes a package, installs dependencies, uses the network (`curl`, `Invoke-WebRequest` and others), elevates, kills processes, changes the system, or hides what it does (`python -c`, nested shells, encoded commands). Connector tools such as email or calendar can reach other people, so no mode approves them. The check is a safeguard, not a sandbox: `repo__shell` runs with your user account, so use `auto` only in a folder you can restore, such as a Git checkout.

In the terminal, Shift+Tab cycles the mode and the status bar shows it. You can also type `/mode auto`. When you answer `a` on an approval card, Novex approves it and switches to the mode that allows that kind of action from now on. A mode change requested while a tool is running is applied when that call finishes. Over HTTP, send `{"action":"mode","value":"auto","revision":N,"command_id":"..."}` to `/sessions/{id}/manage`.

A mode applies only to proposals made after the change is committed. If you switch while the model is still choosing its next step, that step is discarded and planned again under the new mode. A call that a mode approved keeps the `confirm` policy, so after a crash it is still reported as uncertain rather than repeated.

### Session memory and project instructions

Novex keeps three kinds of memory, modelled on how coding assistants work:

| Kind | Where it lives | What reaches the model |
|---|---|---|
| Short-term: the conversation | The session journal (SQLite or PostgreSQL). Every interface reads the same session. | Recent whole exchanges within the context budget. |
| Compacted history | A model-written markdown summary in the session, mirrored to `.voice-agent/sessions/<id>.md` at each compaction. | The summary, in place of the compacted messages. |
| Project instructions | `AGENTS.md`, `NOVEX.md` and `CLAUDE.md` at the root of the shared folder. | Re-read from disk before every model call, so they survive compaction. Up to 12,000 characters. |
| Saved preferences | Up to 16 per user in the database, managed with `/memories` or `/memory` HTTP endpoints. | Every prompt, for every session of that user. |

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

When a limit is reached, Novex stops before calling the model and says why. Type `/budget raise` (or click **Raise budget** in the web workspace) to allow one more budget's worth for the session, then ask it to continue. Budgets count only the main agent's calls; delegated research assistants are not yet included.

### Check syntax without running a file

After an approved `write` or `edit`, Novex gets syntax diagnostics for the saved text, including the line and column of each error. Ask “Check the syntax of app.py” or enter `/tool worker__diagnostics {"path":"app.py"}` to check a file on demand, including one created with Bash. The read-only check uses your current session workspace. Existing worker configurations can add `"diagnostics": "read"` to the worker's tool grants.

Python, JavaScript and JSX, TypeScript and TSX, Bash, HTML, CSS, JSON, TOML and YAML have bundled syntax parsers. Other extensions return `unsupported`. A clean result covers syntax only. Type errors and runtime failures need separate checks.

Editors with a configurable LSP client can launch `uv run --frozen novex-lsp` from this repository over standard input and output. The server checks unsaved buffers on open and change. Novex workspace tools use the same parsers directly, so agent checks work with the editor closed.

To add a client to an existing agent, submit authenticated turns to `POST /sessions/{id}/turns` with the observed revision and a stable command ID for retries. Read committed results through the session events API. For an embedded Python agent, `build_agent(config, database=..., config_dir=...)` returns the headless harness. The host drives queued work with `dispatch_one()`, as the service worker and evaluation runner do. [Composition code](src/voice_agent/bootstrap.py)

## Runtime

| Capability | Entry point and behavior |
|---|---|
| Session sync | The [message bus](src/voice_agent/application/ports/message_bus.py) accepts commands. The [event bus](src/voice_agent/application/ports/event_bus.py) wakes journal readers. Commands, receipts and ordered snapshots commit together. HTTP event pages support replay, and SSE delivers updates to the browser. Redis optionally wakes connected streams. |
| Storage and memory | SQLite under `.voice-agent/` by default. Set `VOICE_AGENT_DATABASE_URL` for PostgreSQL and `VOICE_AGENT_REDIS_URL` for Redis. Authenticated `/memory` endpoints manage durable user preferences. Context compaction preserves recent exchanges and keeps tool-call/result pairs together. |
| Voice | The browser shows the microphone waveform and interim transcript, submits finalized turns and interrupts playback on detected speech. Browser speech support varies. With `DEEPGRAM_API_KEY`, mono PCM streams through an authenticated WebSocket for STT and English synthesized audio streams back over HTTP. Configure `VOICE_AGENT_STT_MODEL` and `VOICE_AGENT_TTS_MODEL` as needed. Browser speech synthesis handles Arabic replies. An optional native speech-to-speech bridge delegates actions to the same harness. |
| Skills and delegation | Set `skills_dir` to an operator-controlled folder of `name/SKILL.md` files. Enable `delegation: true` to run up to three independent read-only research objectives in parallel. Each assistant can make `delegation_reads` authorized reads (default 1, at most 8), including reads of the shared folder, and then answers without tools. A failed assistant reports its own error while the others still return evidence. Delegation is a read, so it runs in every mode, including plan mode. |
| Sandboxes | Run the [separate MCP worker](src/voice_agent/infrastructure/sandbox/server.py) in Docker or Modal mode. Configure its `run_python` tool as `confirm`. Local and remote workers have network restrictions, timeouts, resource limits and cleanup. |
| Channels | The [operations guide](docs/runbooks/operations.md) covers Telegram and WhatsApp text webhooks, chat-to-session linking, signature verification and durable delivery cursors. |
| Evaluation | Run `uv run --frozen pytest -q` and `uv run python -m voice_agent.evaluation evals/regression/offline.json`. The opt-in Docker evaluation checks pending, cancelled and approved requests and grades the worker’s exit code and stdout. Reports support baseline comparison and metadata-only Opik export. [Run the sandbox evaluation](docs/runbooks/operations.md#verify-approval-and-python-execution) |
| Access | Service tokens authenticate the operator. An optional `VOICE_AGENT_VIEWER_TOKEN` grants read-only HTTP access. Browsers sign in once and keep a 30-day signed HttpOnly cookie; see [Web sign-in](#web-sign-in). Run one service owner per data directory or database. Use TLS at ingress for remote access. |

## Design and evidence

The [production-readiness review](docs/production-readiness.md) records the release decision, measured results, outstanding defects and deployment checks for each subsystem.

[Operations and verification](docs/runbooks/operations.md) · [Class explanations](docs/design/class-contracts/README.md) · [Requirements and evidence](docs/traceability.md) · [Design diagrams](docs/architecture/overview.md) · [Architecture decisions](docs/adr/decisions.md) · [Delivery roadmap](docs/roadmap.md)

## Implementation map

| Component | Source |
|---|---|
| Command acceptance, steering and compaction | [Use cases](src/voice_agent/application/use_cases), [agent loop and policies](src/voice_agent/application/harness) |
| Speech, playback and interruptions | [Voice orchestration](src/voice_agent/application/voice), [provider adapters](src/voice_agent/infrastructure), [browser audio](frontend/audio) |
| MCP tools, child tasks and isolated jobs | [MCP registry](src/voice_agent/infrastructure/mcp/registry.py), [parallel delegation](src/voice_agent/application/harness/subagent_manager.py), [Docker, Podman and Modal workers](src/voice_agent/infrastructure/sandbox) |
| Cross-channel sync and traces | [Journal](src/voice_agent/infrastructure/persistence/sessions.py), [event stream](src/voice_agent/presentation/api/live.py), [Opik integration](src/voice_agent/infrastructure/observability/opik.py) |
| Release evidence | [Tests](tests), [evaluation datasets](evals), [deployment guide](docs/runbooks/operations.md) |

[End-to-end architecture diagram](docs/architecture/overview.md) · [Class-by-class responsibilities](docs/design/class-contracts/README.md)
