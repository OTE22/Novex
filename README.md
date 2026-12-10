# Novex

Novex is a tool-driven agent with CLI, interactive terminal, FastAPI, web and voice interfaces. Ask “What’s on my calendar tomorrow?” and the model selects a tool advertised by your external connector. That connector owns the calendar, account authorization and event semantics. Adding another business system uses the same registry.

## Start on Windows

From the repository root, install the locked dependencies and start the local service:

```powershell
uv sync --frozen
$env:VOICE_AGENT_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$server = Start-Process -FilePath ".\.venv\Scripts\novex.exe" -ArgumentList "serve" -WindowStyle Hidden -PassThru
```

Open **http://127.0.0.1:8765/** and enter the service token from your shell (PowerShell can copy it with `$env:VOICE_AGENT_TOKEN | Set-Clipboard`). The token stays in browser memory. For an interactive terminal, run `uv run novex tui --timezone Asia/Beirut`. CLI commands include `start`, `list`, `show`, `tools`, `turn`, `approve`, `cancel`, `end` and `events`. Reopen the same session with `tui --session ID`. Stop the example background process with `Stop-Process -Id $server.Id`. API documentation is at `/docs`.

To reuse a token across restarts, store it as `VOICE_AGENT_TOKEN=...` in the Git-ignored `.env` file in the repository root. Start the service with `uv run --frozen --env-file .env novex serve`. Paste the value after the equals sign into **Service token**. Use the same `--env-file .env` option for terminal clients. The [environment template](.env.example) lists optional settings for models, voice and messaging.

### Web chat

Open **http://127.0.0.1:8765/**, choose **Connect to service** in the sidebar, and enter your Novex service token. On a phone, use the sidebar button in the upper left. Choose **New chat** or resume a conversation from the sidebar. **Enter** sends a message and **Shift+Enter** inserts a new line. **Ctrl+K** or **⌘K** searches your chats.

The model menu at the top opens **Runtime configuration**. Choose a provider, enter its API key if required, and select **Use model**. In the composer, the microphone starts voice input and the sliders open voice settings. **Activity** opens session events, replay, tools and evaluation reports. Tool approvals appear directly in the conversation.

The service and Python wheel ship the built React client. To edit the frontend, run `npm ci` at the repository root, edit the components in `frontend/dashboard/src`, then run `npm run build:web` and reload the page.

### Interactive terminal commands

Start the interactive client with `uv run --frozen --env-file .env novex tui`. Type **/** to see commands with descriptions as you type. Use **↑/↓** to highlight a command and **Enter** to run it. Type `/help codex` to include deferred integrations. [Terminal command inventory](docs/codex-terminal-commands.md)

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
| `/fork`, `/side QUESTION`, `/plan PROMPT`, `/goal TEXT` | Branch a transcript, ask a side question, plan with tools disabled, or track a persistent objective. |
| `/rename NAME`, `/archive`, `/export FILE` | Name or archive an idle session, or export its transcript to a new Markdown file on this client. |
| `/quit` or `/exit` | Disconnect the terminal. Use `/end` to close the session itself. |

Use `/tool NAME [JSON]` for a direct tool call. For ordinary text beginning with a slash, enter two leading slashes, as in `//draft`, to send `/draft` to the agent.

At the interactive `>` prompt, type `/skills` to list the skill names loaded by the server. Configure `skills_dir` in your agent JSON to load skills. The path is relative to that JSON file. For example, a config in `examples/` can use `"skills_dir": "../skills"` to load the bundled `concise-answers` skill.

Type `/compact` after a turn finishes to shorten future model prompts. The server saves bounded excerpts of up to eight recent completed exchanges and keeps the full transcript for replay. Pending approvals retain their original arguments and revision. A short conversation can already be compact enough. The commands are also available as `novex skills` and `novex compact SESSION_ID --revision REVISION`.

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

For Docker, preload the Bash image and start the worker in one terminal:

```powershell
docker pull python:3.12-slim
uv run --frozen python -m voice_agent.infrastructure.sandbox_server --backend docker
```

Start Novex with `uv run --frozen novex serve --config examples/local-worker.json` in a second terminal with the service token and your model provider key. Open `uv run --frozen novex tui`, select your model with `/model`, and enter `/tools`. For an existing agent configuration, copy the `worker` server entry from the [worker example](examples/local-worker.json).

Ask **“Create a file called notes.txt containing hello, then read it back.”** Novex can propose `worker__write` and then use `worker__read`. To try a Bash pipeline directly in the same session:

```text
/tool worker__bash {"command":"mkdir -p notes && printf '%s\\n' red blue | sort > notes/colors.txt"}
/approve
/tool worker__read {"path":"notes/colors.txt"}
```

The dedicated `cd` tool sets the working directory for later calls. A `cd` inside a Bash script lasts for that script. Bash supports shell syntax and the programs installed in the Linux image. Each call runs noninteractively with network access blocked. The example requires approval for Bash and workspace changes. [Limits and worker deployment](docs/runbooks/operations.md#bash-workspaces)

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
| Skills and delegation | Set `skills_dir` to an operator-controlled folder of `name/SKILL.md` files. Enable `delegation: true` to run up to three independent read-only research objectives. A child can make one authorized read. |
| Sandboxes | Run the [separate MCP worker](src/voice_agent/infrastructure/sandbox/server.py) in Docker or Modal mode. Configure its `run_python` tool as `confirm`. Local and remote workers have network restrictions, timeouts, resource limits and cleanup. |
| Channels | The [operations guide](docs/runbooks/operations.md) covers Telegram and WhatsApp text webhooks, chat-to-session linking, signature verification and durable delivery cursors. |
| Evaluation | Run `uv run --frozen pytest -q` and `uv run python -m voice_agent.evaluation evals/regression/offline.json`. The opt-in Docker evaluation checks pending, cancelled and approved requests and grades the worker’s exit code and stdout. Reports support baseline comparison and metadata-only Opik export. [Run the sandbox evaluation](docs/runbooks/operations.md#verify-approval-and-python-execution) |
| Access | Service tokens authenticate the operator. An optional `VOICE_AGENT_VIEWER_TOKEN` grants read-only HTTP access. Run one service owner per data directory or database. Use TLS at ingress for remote access. |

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
