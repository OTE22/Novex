# Running the harness

## External connector boundary

A connected service account in a chat client does not automatically supply credentials to this standalone application. Configure an MCP endpoint backed by your chosen calendar, CRM or other service. Provider-side OAuth and token refresh belong to the connector or credential gateway. The harness reads a scoped bearer credential by environment variable name. No connector secret belongs in a prompt or example file. A trusted operator chooses the read/confirm policy for every exposed tool.

## Runtime configuration

- Run one service process per database. Four concurrent session workers run independent turns. The durable store serializes transitions and uses sequence checks to discard outdated plans and read results. On restart, interrupted reads are eligible for retry. An interrupted confirmed write requires outcome reconciliation. Direct calls and natural-language calls use the same validation, policy and trace.
- `skills_dir` is relative to the JSON configuration file. Install only operator-reviewed instructions. `delegation` enables bounded read-only child work. `retention_days` purges expired completed or idle session histories and receipts hourly. Linked chat sessions and uncertain writes remain available for reconciliation. Preferences remain until explicitly deleted. Configure backup, trace and external-provider retention separately.
- `opik_endpoint` accepts the full Opik traces batch URL, for example `http://127.0.0.1:5173/api/v1/private/traces/batch`. Optionally configure `OPIK_API_KEY` and `OPIK_WORKSPACE`. Export includes session IDs, sequence, status and event names. Review identifiers against your retention requirements.
- `VOICE_AGENT_DATABASE_URL` selects a dedicated PostgreSQL database. `VOICE_AGENT_REDIS_URL` enables transient event notifications. SSE recovers from Redis interruption by reading committed events. Keep the database private and supply TLS settings appropriate to the deployment.
- The Compose recipe binds the web service to loopback. Place a configured `agent.json` in `config/` or set `VOICE_AGENT_CONFIG_DIR`. Supply the required environment variables, then run `docker compose up --build`. The generic store schema is created at startup. Back up the state directory or database before upgrading. Restore to an isolated instance and verify session history and pending writes before directing traffic to it.

## Sandboxes

For the local worker, provision a trusted Python image on a dedicated Docker host. Set `VOICE_AGENT_SANDBOX_IMAGE` to the preloaded image (pin by digest for deployment). Run:

```console
uv run python -m voice_agent.infrastructure.sandbox_server --backend docker --port 8766
```

Configure a server with URL `http://127.0.0.1:8766/mcp` and tool policy `{"run_python":"confirm"}`. For Modal, provision the Modal account and SDK credential on the worker host, then run `uv run --with modal python -m voice_agent.infrastructure.sandbox_server --backend modal`. Optional `VOICE_AGENT_MODAL_APP` selects the app. Modal execution creates a remote sandbox only when the approved call runs. No host files or agent credentials are mounted into the guest. For background jobs register start_python and cancel_job with confirmation, and job_status for read access. Cancelling by job handle waits for worker cleanup. Both modes return bounded text. Optionally supply outputs with up to four filenames, each up to 64 KiB, written in the job's working directory. The harness persists validated artifacts and serves them to authorized session clients. The worker binds to loopback and trusts callers on its host. Place an authenticated gateway in front of it for use across machines.

## Telegram and WhatsApp

Create a local session first, then configure an explicit private sender for each desired channel. Linking the same session exposes its subsequent replies and approval requests to each configured sender.

```json
{"channels": {
  "telegram": {"sender": "TELEGRAM_PRIVATE_CHAT_ID", "session": "SESSION_ID"},
  "whatsapp": {"sender": "WHATSAPP_SENDER_ID", "session": "SESSION_ID"}
}}
```

- Telegram requires `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET`. Register the public HTTPS URL ending in `/hooks/telegram` with the same secret token at Telegram.
- WhatsApp requires `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID` and `WHATSAPP_GRAPH_VERSION` (including its v prefix). Configure the public HTTPS URL ending in `/hooks/whatsapp` and subscribe to messages for the sending number.
- Send a text instruction or `/approve REVISION` or `/cancel REVISION`. The service checks the signature or shared secret and the linked sender. Platform retries use the original message ID. Replies use a persisted event cursor. A crash between message delivery and cursor commit can repeat a notification. With DEEPGRAM_API_KEY, linked senders can also submit voice notes up to 8 MiB. A note becomes a text turn. Explicit approval commands are accepted only from text messages. Verify live delivery against your platform account.

## Verification and outstanding gates

- Loopback tests run the model wire protocol and a real MCP protocol server with fixture business data. The test server owns the data. Tests cover discovery, schema validation, read access, approvals, corrections, retries, recovery, replay, terminal access and account isolation.
- The Docker sandbox smoke test ran a bounded arithmetic job with the preloaded Python 3.12 slim image. PostgreSQL and Redis were tested using fresh local containers. Hosted model, personal calendar, Deepgram, Modal, Opik and messaging account verification require configured services.
- `evals/regression/offline.json` is an executable baseline for unavailable providers and denied tools. Supply a reviewed business dataset and read-only test configuration for quality comparisons. `evals/speech_accuracy/speech_scores.py` accepts consented JSONL reference/hypothesis pairs grouped by cohort. Report English, Levantine, MSA and mixed-language results separately.
- Browser/provider latency, speech quality, cost per minute, 100 simultaneous live voice streams, HA, live native speech-to-speech validation, hosted worker cancellation and artifact-transfer validation remain release gates. Compatible streaming model providers release speech segments before the final answer. Non-streaming providers synthesize the completed answer. Measure both paths at actual playback.

## Local benchmark

The 100-session deterministic headless SQLite workload completed with a measured p50 of 796 ms and p95 of 844 ms on the development host after retaining a write connection. These timings include command acceptance, a model fixture, journal commits and state reads. The workload bypasses provider and audio latency. Reproduce with `uv run python evals/latency/load.py`. Record live voice benchmarks separately.

Write evaluation reports under the data directory's evaluations/ folder to expose pass counts in the web console. A configured Opik endpoint also receives per-case regression traces with the dataset fingerprint and score. Model streaming releases speech segments before the answer completes. Browser barge-in fences queued audio independently of task cancellation.

For optional native speech-to-speech, set VOICE_AGENT_REALTIME_MODEL and VOICE_AGENT_REALTIME_KEY for the configured OpenAI Realtime account. Enable Native voice before starting the microphone. Its single function delegates to the same harness. External calls and approvals still run through the session. A configured chat model handles delegated natural-language instructions. The provider receives the audio when this mode is active.

For an account-free sandbox walkthrough, use [the local worker configuration](../../examples/local-worker.json), start the worker and harness, and submit `/tool worker__run_python {"source":"print(6 * 7)"}` in the terminal UI. Review the code and approve that revision. The worker returns 42 from an isolated container.

The read-only example uses Google's documented external endpoint and requires a user-delegated access token accepted by that service. Provision the OAuth client and enable the Calendar MCP service in your own project. [Google setup guide](https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server) ? [Google tool catalog](https://developers.google.com/workspace/guides/mcp-server-tools)

For the database-backed Compose profile, set a URL-safe HARNESS_DATABASE_PASSWORD and use `docker compose -f compose.yaml -f compose.services.yaml up --build`. PostgreSQL and Redis stay on the private Compose network. A local .env file can supply connector-specific credentials to the service.

Run `scripts/verify-local.ps1` for the full Windows suite with headless Chrome, PostgreSQL, Redis and Docker. Its test databases and containers are disposable. The read-only `/metrics` endpoint exposes session counts by state in Prometheus format. Replay session in the web control center lets an operator scrub committed events while all action controls are disabled. Select a configured fallback model in the control center to change the primary provider for the lifetime of the process.

## Verified build

On December 6, 2026 the integrated Windows suite passed all 17 tests using headless Chrome, disposable PostgreSQL and Redis, and a restricted Docker worker. The browser test replayed a completed session without repeating the approved tool call. The two offline evaluation cases matched their baseline. The final Linux application image was built with verified locked wheels and networking disabled during installation, then started and checked for authenticated session creation and packaged web assets. The local image tag is `voice-agent-harness:local`. Live external account access and the production SLOs remain unverified.
