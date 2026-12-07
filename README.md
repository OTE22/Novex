# Voice Agent Harness

A tool-driven agent with CLI, interactive terminal, FastAPI, web and voice interfaces. Ask “What’s on my calendar tomorrow?” and the model selects a tool advertised by your external connector. That connector owns the calendar, account authorization and event semantics. Adding another business system uses the same registry.

## Start on Windows

From the repository root, install the locked dependencies and start the local service:

```powershell
uv sync --frozen
$env:VOICE_AGENT_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$server = Start-Process -FilePath ".\.venv\Scripts\python.exe" -ArgumentList "-m","voice_agent.cli","serve" -WindowStyle Hidden -PassThru
```

Open **http://127.0.0.1:8765/** and enter the service token from your shell (PowerShell can copy it with `$env:VOICE_AGENT_TOKEN | Set-Clipboard`). The token stays in browser memory. For an interactive terminal, run `uv run voice-agent tui --timezone Asia/Beirut`. CLI commands include `start`, `list`, `show`, `tools`, `turn`, `approve`, `cancel`, `end` and `events`. Reopen the same session with `tui --session ID`. Stop the example background process with `Stop-Process -Id $server.Id`. API documentation is at `/docs`.

## Connect your model and external tools

1. Copy [the example configuration](examples/agent.json) to a local file. It uses Google's external Calendar MCP endpoint as a read-only example. Keep it for Google Calendar or substitute your own authorized Streamable HTTP MCP endpoint. Use its exact advertised tool names. Mark trusted lookups as `read` and operations requiring review as `confirm`. The connector must already have access to the desired account.
2. Set the referenced credential environment variables on the server. The model endpoint accepts tool-capable chat completions. Configure a local endpoint or an enabled hosted model and its identifier. Optional `fallbacks` use the same configuration shape.
3. Set `VOICE_AGENT_CONFIG` to the configuration path and start or restart `voice-agent serve`. An empty configuration starts the UI with an empty tool catalog. Natural-language reasoning requires a model. Explicit tool invocation works with the connector alone.

```powershell
uv run voice-agent tools
$s = uv run voice-agent start --timezone Asia/Beirut | ConvertFrom-Json
uv run voice-agent turn $s.id "Check my calendar for tomorrow" --revision 0
uv run voice-agent show $s.id
uv run voice-agent events $s.id --after 0
```

Add an entry under `servers` for each trusted MCP server and grant individual tools. The registry has no fixed tool count. Each model still has a context window and may cap the number of tool schemas accepted per request.

The tool name exposed to the model is `server__tool`. For a direct call, enter `/tool work__list_calendars {}` in the TUI, replacing the example arguments with the schema returned by your connector. Approval applies to the exact pending arguments and revision. A correction supersedes a pending proposal. If a confirmed write loses its response, the harness records an uncertain outcome for reconciliation at the provider.

## Runtime

| Capability | Entry point and behavior |
|---|---|
| Session sync | The [message bus](src/voice_agent/application/ports/message_bus.py) accepts commands. The [event bus](src/voice_agent/application/ports/event_bus.py) wakes journal readers. Commands, receipts and ordered snapshots commit together. HTTP event pages support replay, and SSE delivers updates to the browser. Redis optionally wakes connected streams. |
| Storage and memory | SQLite under `.voice-agent/` by default. Set `VOICE_AGENT_DATABASE_URL` for PostgreSQL and `VOICE_AGENT_REDIS_URL` for Redis. Authenticated `/memory` endpoints manage durable user preferences. Context compaction preserves recent exchanges and keeps tool-call/result pairs together. |
| Voice | The browser shows the microphone waveform and interim transcript, submits finalized turns and interrupts playback on detected speech. Browser speech support varies. With `DEEPGRAM_API_KEY`, mono PCM streams through an authenticated WebSocket for STT and English synthesized audio streams back over HTTP. Configure `VOICE_AGENT_STT_MODEL` and `VOICE_AGENT_TTS_MODEL` as needed. Browser speech synthesis handles Arabic replies. An optional native speech-to-speech bridge delegates actions to the same harness. |
| Skills and delegation | Set `skills_dir` to an operator-controlled folder of `name/SKILL.md` files. Enable `delegation: true` to run up to three independent read-only research objectives. A child can make one authorized read. |
| Sandboxes | Run the [separate MCP worker](src/voice_agent/infrastructure/sandbox/server.py) in Docker or Modal mode. Configure its `run_python` tool as `confirm`. Local and remote workers have network restrictions, timeouts, resource limits and cleanup. |
| Channels | The [operations guide](docs/runbooks/operations.md) covers Telegram and WhatsApp text webhooks, chat-to-session linking, signature verification and durable delivery cursors. |
| Evaluation | Run `uv run --frozen pytest -q` and `uv run python -m voice_agent.evaluation evals/regression/offline.json`. The evaluator supports versioned read-only datasets and baseline comparisons. Opik export is asynchronous and metadata-only. |
| Access | Service tokens authenticate the operator. An optional `VOICE_AGENT_VIEWER_TOKEN` grants read-only HTTP access. Run one service owner per data directory or database. Use TLS at ingress for remote access. |

## Design and evidence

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
