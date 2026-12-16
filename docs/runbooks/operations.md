# Running the harness

## External connector boundary

To connect a remote MCP server, run `novex mcp add NAME URL`; it asks for the token, lists the server's tools and asks which to allow. `novex mcp tools NAME`, `novex mcp allow`, `novex mcp test` and `novex mcp remove` manage it later. See the [reference](../reference.md#connect-your-model-and-external-tools) for details. The rest of this section explains where credentials live.

A connected service account in a chat client does not automatically supply credentials to this standalone application. Configure an MCP endpoint backed by your chosen calendar, CRM or other service. Provider-side OAuth and token refresh belong to the connector or credential gateway. The harness reads a scoped bearer credential by environment variable name. No connector secret belongs in a prompt or example file. A trusted operator chooses the read/confirm policy for every exposed tool.

## Runtime configuration

- Run one service process per database. Four concurrent session workers run independent turns. The durable store serializes transitions and uses sequence checks to discard outdated plans and read results. On restart, interrupted reads are eligible for retry. An interrupted confirmed write requires outcome reconciliation. Direct calls and natural-language calls use the same validation, policy and trace.
- `skills_dir` is relative to the JSON configuration file. Install only operator-reviewed instructions. `delegation` enables bounded read-only child work. `retention_days` purges expired completed or idle session histories and receipts hourly. Linked chat sessions and uncertain writes remain available for reconciliation. Preferences remain until explicitly deleted. Configure backup, trace and external-provider retention separately.
- Set `opik_endpoint` to the full Opik traces batch URL, for example `http://127.0.0.1:5173/api/v1/private/traces/batch`. The exporter sends model-call and tool spans to the sibling `spans/batch` endpoint using the same credentials. Optionally configure `OPIK_API_KEY` and `OPIK_WORKSPACE`. `opik_content: true` adds bounded, redacted prompts, answers, tool arguments and results; enable it only for an Opik you control. While Opik is unreachable the exporter logs one warning, holds the batch and retries with backoff up to 30 seconds, then logs when it delivers; records are dropped only when the 4,096-record queue overflows, Opik rejects them with a 4xx status, or the service stops during an outage.

To test a local Docker Opik instance, run `uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --config examples/opik-local.json --baseline evals/regression/baseline.json --output "$HOME/.novex/evaluations/opik-docker-smoke.json"`. Check `opik_export_complete` in the report. In **Novex → Logs**, select **Traces** for individual tool events and evaluation cases. **Threads** groups runtime events by session. Runtime events carry the `runtime` tag and session thread ID. Evaluation cases carry the `regression` tag and dataset fingerprint. The project defaults to the agent profile name. Set the same `opik_project` in both profiles to override it. Earlier runs are still available under `voice-agent` and `voice-agent-evaluations`.

Open **Novex → Logs → Spans** to see tool invocations by name. They appear under the parent **Novex turn** trace. A proposal awaiting approval appears in **Traces**. Its tool span begins when the harness dispatches it. Delegated reads appear under the delegation span. The exporter records an argument count, timing, outcome and available counters such as characters read or process exit code. File contents, command text and stdout stay out of the exported span.

The live terminal status line shows the active tool and elapsed time. Completed steps stay in the transcript. Bash and Python results include the exit code and a short output preview when the worker supplies them. Type `/steps` to replay the recorded activity. Plain chat messages take the current revision at submission. Approvals remain bound to the revision visible when editing began.

The model can keep inspecting new files across batches. Choose a ceiling with `max_tool_steps` in the agent profile (default 64, range 1–256). Each proposed batch must fit the remaining allowance. Each confirmed operation gets its own revision and approval. When a proposed batch would exceed the ceiling, or asks exclusively for repository reads that twice produced identical results, Novex asks for an answer from existing results. An empty reply gets one answer-only retry. If the model still supplies no answer after tool results, the chat reports partial work and keeps the results in `/history`.

To repeat the live web tool check in PowerShell, set `$env:HARNESS_TEST_WEB_TOOLS = "1"` and run `uv run --frozen pytest -q tests/integration/test_everyday_tools.py`. It sends a public query and reads the official Python tomllib reference. The same file exercises model-selected search and reading with local fixtures during offline runs.
- `VOICE_AGENT_DATABASE_URL` selects a dedicated PostgreSQL database. `VOICE_AGENT_REDIS_URL` enables transient event notifications. SSE recovers from Redis interruption by reading committed events. Keep the database private and supply TLS settings appropriate to the deployment.
- The Compose recipe binds the web service to loopback. Place a configured `agent.json` in `config/` or set `VOICE_AGENT_CONFIG_DIR`. Supply the required environment variables, then run `docker compose up --build`. The generic store schema is created at startup. Back up the state directory or database before upgrading. Restore to an isolated instance and verify session history and pending writes before directing traffic to it.

## Sandboxes

For the local worker, provision a trusted Python image on a dedicated Docker host. Set `VOICE_AGENT_SANDBOX_IMAGE` to the preloaded image (pin by digest for deployment). Run:

```console
uv run python -m voice_agent.infrastructure.sandbox_server --backend docker --port 8766
```

Configure a server with URL `http://127.0.0.1:8766/mcp` and tool policy `{"run_python":"confirm"}`. For Modal, provision the Modal account and SDK credential on the worker host, then run `uv run --frozen --extra modal python -m voice_agent.infrastructure.sandbox_server --backend modal`. Optional `VOICE_AGENT_MODAL_APP` selects the app. Modal execution creates a remote sandbox only when the approved call runs. No host files or agent credentials are mounted into the guest. For background jobs register start_python and cancel_job with confirmation, and job_status for read access. Cancelling by job handle waits for worker cleanup. Both modes return bounded text. Optionally supply outputs with up to four filenames, each up to 64 KiB, written in the job's working directory. The harness persists validated artifacts and serves them to authorized session clients. The worker binds to loopback and trusts callers on its host. Place an authenticated gateway in front of it for use across machines.

## Sandboxed checks, checkpoints and browser servers

`repo__verify` needs Docker on the service host. The first check for a profile builds `novex-verify:<hash>` with the network on, running the `setup` commands on the `setup_files`; later checks reuse it until those inputs change. Remove old images with `docker image ls novex-verify` and `docker image rm`. Each check copies the shared folder into `<data>/verify/` (at most 20,000 files and 300 MB, without secret files, links, VCS or dependency folders) and deletes the copy afterwards. Containers run with `--network none`, `--cap-drop ALL`, `no-new-privileges`, a 512-process limit and the configured memory and CPUs; a timed-out container is removed with `docker rm -f`. Leave `network` off unless a check really needs it.

After a turn that edited files without testing them, the agent queues one final `repo__verify` check, labelled "final check of this turn's changes", which follows the session's permission mode. Set `"after_edits": false` in the `verify` block to turn this off. Any change to `verify` other than `after_edits` changes the tool identity, so pending checks need a fresh approval.

File checkpoints live in `<data>/checkpoints/<session>/` and are deleted with the session. Each session keeps the latest 200 edits.

Local MCP servers with `command` start on first use, one process each, in `<data>/mcp/<server>/`, with only a minimal environment plus the server's `env`. A call that times out or fails stops the process; the next call starts a new one. Stopping the service stops them. Pin each package version, as the example does, and download it once with `npx -y PACKAGE@VERSION --version` before the first call so it does not count against `tool_timeout_seconds`.

## Local retrieval

Use `/knowledge status` from a local operator session. Keyword mode without a model is the default for an unconfigured profile. Set `embedding_model` to `nomic-embed-text` or `embeddinggemma` in the operator profile, and restart the service. The default minimum cosine similarity is 0.60. Check `ollama list` and the local listener on port 11434 if the model is unavailable. Novex never starts a download. A provider error backs off for ten seconds. An explicit status or rebuild retries immediately.

The index uses skill descriptions and up to four 1,200-character passages per page. FTS5 covers the complete eligible wiki. Ordinary queries process at most 32 missing vectors per catalog within a four-second inference budget. The explicit rebuild has a sixty-second budget per catalog. Check pending counts afterward. Subsequent searches fill missing entries. The cache keeps up to 24,000 rows. Changed, removed and hidden documents are excluded by constructing candidates from the current view at query time. Older unreferenced vectors can remain until eviction.

If SQLite is damaged, stop the service, move only `memory/knowledge.sqlite3` and any of its SQLite sidecars together to a private backup directory and restart. Run `/knowledge rebuild`. The cache is derived from existing files. Keep the separate session journal and credential store intact.

Opik model spans record numeric retrieval fields with `skill_` or `wiki_` prefixes, including `semantic_selected`, `keyword_hits`, `embedded`, `cached`, `fallback`, `embedding_tokens` and `elapsed_ms`. Embedding tokens are separate from billed chat usage. Retrieval metadata omits text and vectors. Existing `opik_content` settings govern message and tool content.

## Home migration

Use the same Windows account that saved the provider keys. DPAPI protects them for that account. Start with a trusted checkout. A profile can launch programs and access its configured workspace.

1. Run `novex migrate-home PATH` to preview. The importer expects the checkout's `.env`, `.voice-agent/harness.sqlite3` and any profile referenced by `VOICE_AGENT_CONFIG`. Inspect conflicts before continuing. The preview makes no copies. Keep an existing home with conflicting data intact, or choose a separate `NOVEX_HOME`.
2. Allow pending turns, decisions and sandbox jobs to finish. Stop the old service and worker. Keep API-only processes and other writers stopped during migration.
3. Run `novex migrate-home PATH --apply`. The importer acquires both dispatcher leases where applicable, copies committed SQLite data using the backup API, checks integrity and table counts and verifies ordinary copies by digest. It publishes files using exclusive hard links within the home volume, with the service token last. A volume supporting hard links is required. No previous settings are overwritten. If interrupted, inspect partially published files before retrying.
4. Review `~/.novex/config.json`. Workspace and profile skill directories have been rebased to absolute paths. Inspect any custom program arguments that rely on the old working directory. Start the worker and service using their ordinary commands. Confirm `novex list`, `novex skills`, `novex home PATH` and `/wiki lint`. Check the model and existing session history.
5. Retain a private, access-controlled backup outside the workspace. The importer leaves the original files intact. Move retired runtime files, credentials and any migrated private wiki out of the repository once verified. An old project wiki left in place acts as a team override. Keep optional team skills and settings in the checkout.

For rollback, stop the new service and worker first. Preserve any new session activity. Restore the old paths from the backup and use the prior release and its original launch command. The importer does not merge diverged journals.

## Novex home, installation and skills

Installed and source clients use `NOVEX_HOME`, default `~/.novex`. Run `novex home` for the selected checkout. The local operator owns the home. Keep it outside all projects and restrict its permissions. The CLI reads its token and profile from there. The launcher keeps the service log in `logs/service.log`, and `novex serve` defaults to `data/harness.sqlite3`. A custom data directory retains its separate provider-keys, sessions and evaluations subfolders.

Skills load from the profile's `skills_dir` and from `~/.novex/skills` unless the profile sets `"user_skills": false`. Install skills only with `novex skills add <folder|GitHub URL>`; it needs NVIDIA SkillSpector on `PATH` (`uv tool install --python 3.13 git+https://github.com/NVIDIA/skillspector.git`) and refuses everything without it. Scores 0-20 install; 21-50 need `--accept-caution`; above 50 never install; incomplete scans are refused. Each installed skill keeps its report summary in `.skillspector.json`. To audit the installed set again, run `skillspector scan ~/.novex/skills --recursive --max-skills 500 --no-llm`.

A project folder can add `.novex/skills` and `.novex/settings.json` (`novex init --project`). They apply only to chats that share that folder and can only add project skills or hide shared ones, never change models, tools or permissions. If a project's skills look wrong, run `/skills` in a chat there: it marks project skills and prints why an invalid `settings.json` was ignored. Skills that came with a cloned repository were not scanned; check them with `novex skills scan .novex/skills`.

## Telegram and WhatsApp

For a step-by-step WhatsApp setup, including Meta developer registration, a public HTTPS address and troubleshooting, see [Connect WhatsApp](../reference.md#connect-whatsapp). Create a local session first, then configure an explicit private sender for each desired channel. Linking the same session exposes its subsequent replies and approval requests to each configured sender.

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

Run `scripts/verify-local.ps1` for the full Windows suite with headless Chrome, PostgreSQL, Redis and Docker. Its test databases and containers are disposable. The read-only `/metrics` endpoint exposes session counts by state in Prometheus format. Replay session in the web control center lets an operator scrub committed events while all action controls are disabled. Choose a provider and a model under Runtime configuration to set the service-wide primary for the lifetime of the process. Set the agent JSON `model` field to persist the choice.

## Historical verification before the repository reorganization

On December 6, 2026 the integrated Windows suite passed all 17 tests using headless Chrome, disposable PostgreSQL and Redis, and a restricted Docker worker. The browser test replayed a completed session without repeating the approved tool call. The two offline evaluation cases matched their baseline. The final Linux application image was built with verified locked wheels and networking disabled during installation, then started and checked for authenticated session creation and packaged web assets. The local image tag is `voice-agent-harness:local`. Live external account access and the production SLOs remain unverified.

## Service deployment

A database-scoped lease guards startup recovery. Run one dispatcher for each database. Additional HTTP replicas can use PostgreSQL and `VOICE_AGENT_API_ONLY=1`. Configure Redis on all replicas for worker notifications. Every client can catch up from the durable sequence cursor. Use `/health/live` for process liveness and `/health/ready` for database and dispatcher readiness. Select primary models per process or restart replicas with a shared configuration.

Browsers sign in once with a 30-day cookie, as described in the [reference](../reference.md#web-sign-in). Serve remote access over HTTPS, so the cookie is marked Secure. Forward the original `Host` header so the same-origin check matches the page, for example with `uvicorn --proxy-headers --forwarded-allow-ips=<proxy address>`. To sign out every browser, for example after a lost laptop, rotate `VOICE_AGENT_TOKEN` and restart. Sign-in links are single-use within one process. Opening one shows a confirmation page and only its same-origin POST redeems the code, so previews and prefetchers do not consume it; a proxy must pass POST `/auth/open` through. With several HTTP replicas behind a load balancer, a link could be reused once per replica within its five minutes.

Set `VOICE_AGENT_PUBLIC_URL` to the HTTPS origin of the tunnel or proxy, for example `https://novex.example.com`. The service rejects a value with a path, credentials or a loopback host at startup. With it set, the service accepts only loopback Host names and that host (421 for others), hides `/docs`, `/redoc` and `/openapi.json` from requests through the public host or with forwarding headers, and requires approval for every action on those requests that is not a read, whatever the session's mode. `novex serve` trusts forwarded headers only from `127.0.0.1`, which suits `cloudflared` on the same machine; for a proxy elsewhere, run uvicorn with that proxy's address. Keep the service bound to `127.0.0.1`. With the address set, startup refuses tokens shorter than 32 characters or with fewer than 12 distinct characters. Failed sign-ins are limited per client address (ten, then one every six seconds), and remote request bodies over 1 MiB are refused, except a chat message sent with credentials, which may be up to 12 MiB because it can carry four 2 MiB images. If your proxy has its own body limit, allow at least 12 MiB for `/sessions/*/turns`. The per-address limit trusts `cf-connecting-ip` and `X-Forwarded-For`, so never expose the port directly; keep the tunnel as the only way in. After any change at the edge, run `novex doctor`: it exits with status 1 when the public address is unreachable, exposes the API docs, answers the API without sign-in or blocks `/hooks/*` behind Cloudflare Access.

Apply the read-only container profile with `docker compose -f compose.yaml -f deploy/compose.readonly.yaml up --build`. The profile keeps the data volume writable and grants temporary scratch space under `/tmp`. Exercise backup restore and external write reconciliation in staging before accepting traffic.

## Upgrades, shutdown and tracing

- **Schema migrations.** On start, the store applies any missing numbered migrations inside one transaction and records them in `schema_migrations`. `/health/ready` returns 503 while any are pending and otherwise reports `"schema": N`. A database written by a newer Novex is refused; upgrade the binary rather than downgrading. To add a migration, append `(next number, name, change)` to `MIGRATIONS` in `infrastructure/persistence/migrations.py`. Use `add_column`, which is safe to rerun. Never edit or renumber an existing entry.
- **Graceful shutdown.** On stop, `/health/ready` immediately returns 503 "Shutting down.", no new steps start, and running steps get `shutdown_grace_seconds` (default 20) to finish. A step still running after that is recovered at the next start: reads are retried, and actions become `uncertain` for `/reconcile`.
- **Tracing.** Install the extra with `uv sync --extra otel`, then set `"otel_endpoint": "http://collector:4318"` (or `OTEL_EXPORTER_OTLP_ENDPOINT`). Without the extra, a warning is logged and tracing stays off.
- **Settings.** `novex config` shows every effective setting and its layer. `novex rules check TOOL JSON --mode MODE` shows how a call would be decided, without running it.

## Saved test cases

`/case save` stores a request, its checks and copies of the files it touched in the `eval_cases` table of the service database; back them up with it. `novex cases run` replays them inside the service with its profile, provider keys and current model, so it costs model calls and needs the same Docker image as `/verify` for cases that check with `repo__verify`. Only one run happens at a time; results stay with each case (`novex cases`). Remove a case with `novex cases remove ID` or `/case remove ID`.

## Phone approval notifications

Devices opt in from the web workspace (**Workspace connection**, then **Notify me on this device**). The service creates its signing key at `push/vapid.pem` in the data folder the first time a device asks for it; back it up with the database, because a new key makes every device register again. `push_delay_seconds` (default 20) sets how long an approval waits before devices are told. Each approval revision is announced once (`push_alerts`), even across restarts. Push services that report an address gone (404 or 410) remove it. To stop all notifications for an owner, have each device switch the setting off or sign out; deleting `push_subscriptions` rows also works. Pushes leave the service over HTTPS to the vendor's push service, so an egress filter must allow those hosts. Only one service process sends them (the worker; API-only replicas do not).

## Optional transports and workers

- Run `uv sync --frozen --all-extras` to install the locked WebRTC, Twilio and Modal SDKs. Start the service using `uv run --frozen --all-extras voice-agent serve`. The base service works with its core dependencies.
- Set `VOICE_AGENT_WEBRTC=1` and configure a streaming or native speech provider. Choose **WebRTC** in the browser. Negotiation uses an authenticated HTTP offer and an ordered data channel for the existing PCM protocol. This transport uses host ICE candidates and requires a directly reachable server address and UDP ports. Use the WebSocket transport on networks that need a relay.
- Set `VOICE_AGENT_TWILIO_URL` to the exact public HTTPS URL ending in `/webhooks/twilio/voice`, `VOICE_AGENT_TWILIO_CALL_SID` to the specific trusted call, `VOICE_AGENT_TWILIO_SESSION` to an existing local session, and `TWILIO_AUTH_TOKEN` for signature verification. Route the provisioned call to that URL by POST. TwiML Gather transcribes each utterance. TwiML Say reads the result. Review pending external writes in a linked client.
- Select `--backend docker`, `--backend podman` or `--backend modal` when starting `python -m voice_agent.infrastructure.sandbox_server`. Preload the trusted Linux Python image locally for Docker and Podman. Podman needs working resource limits. For Modal, provision the worker identity and app and install the optional SDK on the worker. Verify cleanup, artifact return and explicit cancellation in your target account.
- To deploy the bundled sample skill, configure `skills_dir` relative to the agent JSON file and make the repository's `skills/` directory readable there.

## Evaluation commands

```sh
uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --output baseline.json
uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --baseline baseline.json
uv run --frozen python -m voice_agent.evaluation evals/replay/denied.json
uv run --frozen python evals/latency/load.py --sessions 100
```

The tool and conversation datasets expect a dedicated fixture that advertises the read-only tool `work__list_events` and returns a “Design review” event for tomorrow. The integration suite runs them through the model and MCP wire adapters. For a quality comparison on a real model, run the same evaluation command with the relevant dataset and `--config` pointing to a dedicated read-only fixture configuration. A failing case exits with status 1. Opik delivery state is included in exported evaluation reports when configured.

### Browser, coding and nightly runs

Browser and coding datasets measure the configured model, prompts and skills. They need `--live` and the operator profile; the runner approves nothing, so only each case's permission mode grants actions:

```sh
uv run --frozen --env-file "$HOME/.novex/.env" python -m voice_agent.evaluation evals/agent/browser.json --config "$HOME/.novex/config.json" --live --output reports/browser.json
uv run --frozen --env-file "$HOME/.novex/.env" python -m voice_agent.evaluation evals/agent/coding.json --config "$HOME/.novex/config.json" --live --check-image python:3.12-slim --output reports/coding.json
```

Keep a passing report as the baseline and pass it with `--baseline` after a change to see `regressions`. Preload `python:3.12-slim` for the example. The runner restores protected files from the fixture and runs the check in a separate Docker copy with networking disabled and a 120-second limit. It never retries on the host if Docker fails. Only grant `--allow-host-check` for trusted code. With neither option the CLI rejects a workspace check before contacting the provider.

Schedules (`schedules` in the profile) start only in the process that holds the dispatcher lease, checking every 30 seconds. Each step's command ID comes from the schedule name and its UTC slot, so a restart within the hour replays the stored steps. A slot missed by more than an hour is skipped and the next one runs. Check `novex debug` for the configured schedules and the sidebar or Opik for each run.

### Verify approval and Python execution

Preload the default worker image with `docker pull python:3.13-alpine` or the verification image with `docker pull python:3.12-slim`. Start the Docker worker in one terminal. The following PowerShell example uses the same image as the Windows verification script.

```powershell
$env:VOICE_AGENT_SANDBOX_IMAGE = "python:3.12-slim"
uv run --frozen python -m voice_agent.infrastructure.sandbox_server --backend docker --port 8766
```

Keep the worker running while using Novex. Starting the local Novex service alone does not start the worker. If `worker__run_python` or `worker__bash` is missing, check port 8766, the workspace setting and the configured tool policies. After the worker starts, allow up to 30 seconds for the service to refresh its tool list.

Run the three gate cases from another terminal. The first leaves the proposal pending, the second cancels it, and the third approves the exact arithmetic probe. Only the third should start a job.

```powershell
uv run --frozen python -m voice_agent.evaluation evals/regression/sandbox.json --sandbox-check --config examples/sandbox-evaluation.json --baseline evals/regression/sandbox-baseline.json --output ~/.novex/evaluations/sandbox-gate.json
```

For a model-selected call, copy the evaluation profile, add your configured `model`, and run the same command with `evals/tool_accuracy/sandbox_model.json`. Provide the model credential through its environment variable or use `uv run --env-file "$HOME/.novex/.env"`. A different proposed program stays pending and fails the case. The opt-in is limited to the loopback `worker__run_python` connector with a confirmation grant and the exact source `print(sum(range(1, 11)))`. Interactive sessions use their normal approval controls.

The execution check follows the same call ID from proposal through approval, dispatch and completion. It requires a finished worker result, exit code 0 and the exact output `55\n`. The report includes the case checks, job counts, session ID and verified output. The evaluation database is disposable. Reports written under `~/.novex/evaluations` appear under **Activity → Evaluations**. To publish case scores to self-hosted Opik, set `opik_endpoint` in the evaluation profile to the batch trace URL from the Opik example. The report records delivery separately from the case score. CI runs on pushes and pull requests. Chat turns do not automatically launch the regression suite. [Opik example](../../examples/opik-local.json)

### Check the hosted Modal worker

This optional test needs a Modal account and may consume workspace credits. Sign in once from a local terminal. The test uses a temporary loopback worker and sends only the fixed arithmetic program to Modal after approval. The pending and cancelled cases must start zero jobs.

```powershell
uv run --frozen --extra modal python -m modal token new
$env:HARNESS_TEST_MODAL = "1"
try {
    uv run --frozen --extra modal pytest -q tests/contract/test_modal.py
} finally {
    Remove-Item Env:HARNESS_TEST_MODAL -ErrorAction SilentlyContinue
}
```

The other Modal tests use a simulated SDK. They cover cleanup and workspace transfer even without credentials.

For the container with optional provider SDKs, add `-f deploy/compose.providers.yaml` to the Compose invocation. Its build uses the hash-locked dependency export under `deploy/`.

The sandbox worker keeps its last 64 completed job results in a local SQLite journal under `~/.novex/data/sandbox`. Select a persistent directory with `--data`. A job that was in flight at process loss is reported as uncertain after restart. Recover its outcome at the worker or provider before submitting it again.

## Bash workspaces

Set `session_workspace: true` on the sandbox worker's MCP entry. The harness supplies an owner-and-session-derived identifier in MCP request metadata. The model only supplies tool arguments. Read-only subagents inherit the parent's workspace and read grants. All clients resuming the same session share that workspace. Forks and newly created sessions start with empty workspaces. The worker trusts callers authorized to reach its MCP port. Keep it on loopback or behind an authenticated gateway that limits access to the harness.

The worker stores workspace snapshots in `workspaces.sqlite3` under its `--data` directory. Protect and retain that directory independently of the harness database. A session deletion removes its harness records. The external worker has its own data lifecycle. A completed Bash call commits its regular files, directories and executable flags atomically. A nonzero exit code still commits filesystem changes. Timeout, an invalid snapshot or a concurrent workspace update discards that invocation's changes. Bash variables, background processes, symlinks and special files do not persist.

Each workspace can store 128 entries and 256 KiB of file content, up to 64 KiB per file. The `read` tool paginates UTF-8 text. Bash can handle binary files inside the guest. Commands run for up to 12 seconds and return an exit code and up to 8000 bytes of combined output. Use a directory under `/work` for persistent files. Bash can use utilities present in the chosen image. Set `VOICE_AGENT_BASH_IMAGE` on Docker or Podman workers to a locally preloaded Linux image with Python, Bash and `timeout`. The default is `python:3.12-slim`. The Modal backend uses a network-blocked Debian Python sandbox. [Worker configuration](../../examples/local-worker.json)

The worker checks the committed buffer after each `write` and `edit`. A syntax error leaves the file available for the next edit. An on-demand `diagnostics` call reads a consistent snapshot and returns its workspace revision. Use this after a Bash command has changed a file. Each check reports up to 12 syntax errors with one-based lines and columns. The worker starts at most four parser processes at a time and gives each five seconds. A timeout or parser failure returns `unavailable`. All grammars install with the locked project dependencies.

## Verification of the reorganized repository

On December 6, 2026 the complete local suite passed 30 tests with zero skips in 56.99 seconds. Starlette emitted one deprecation warning about the HTTP client used by its test client. Chrome sent synthetic microphone PCM through a real WebRTC connection to a fixture recognizer and displayed the resulting shared session turn. PostgreSQL, Redis, the Docker isolation and cancellation tests, signed Twilio form callbacks, Opik HTTP ingestion, parallel delegation and stale-generation handling also ran. The hosted speech, messaging, Opik, calendar and Modal accounts need staging verification. Podman needs verification on a host with that engine installed.

The two offline regression cases matched the checked-in baseline. The replay case matched the expected event sequence. The integration suite ran the tool-argument and grounded-conversation datasets against local MCP and model fixtures. The Python wheel served the dashboard and accepted a session command from an isolated extraction. The core Linux image built with offline locked wheels and ran with networking disabled and a read-only root filesystem.

Two 100-session SQLite runs on this development host measured p95 end-to-end headless turn times of 5,921 ms and 594 ms. The first overlapped other verification work. These tests used a deterministic model without speech or external inference. Live first-audio latency, barge-in timing, acoustic accuracy, 100 simultaneous voice sessions and sustained availability still require representative production measurements.

Each MCP server can set `tool_timeout_seconds` (5–300 seconds, default 45). The HTTP read timeout and invocation deadline share this budget. The worker example allows 90 seconds for provisioning, execution and cleanup. If a confirmed dispatch times out, reconcile the outcome before issuing a new command.

The Docker and Podman launchers allow 60 seconds on the host for container startup, execution and output collection. Inside the container, the guest command has a 15-second deadline. The engine removes successful containers automatically. An interrupted or failed launch triggers bounded cleanup by container name.

A signed WhatsApp correction appeared in the existing API session once under repeated delivery. The integrated worker regression confirmed an approved request traversed MCP, executed in Docker and returned 42. An earlier standalone smoke attempt produced an uncertain outcome. Its nested transport cause was unavailable. A fresh run completed successfully. The harness now logs nested exception types without request contents.

The optional Linux provider image also built from the pinned dependency hashes. It loaded the native media libraries and Modal SDK, exposed WebRTC capability and handled a signed Twilio fixture callback with networking disabled and a read-only root filesystem.

## Verify the approval and team workflow locally

Run the following from the checkout. The Docker checks require a running engine and a local `python:3.12-slim` image. The Opik check writes a synthetic metadata-only turn to the local `Novex` project on port 5173 and reads back each span by ID. It does not use your model provider.

```powershell
$env:HARNESS_TEST_DOCKER = "1"
$env:HARNESS_TEST_OPIK = "1"
.\scripts\verify-local.ps1
uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --baseline evals/regression/baseline.json --config examples/opik-local.json
```

A passing offline report contains no regressions and sets `opik_export_complete` to true when the local endpoint acknowledges delivery. The two baseline cases expect controlled failures. For a provider-backed run, use a separate team profile as described in the [evaluation instructions](../../README.md). Configure the named `test` check as `python check_team.py` without setup or container networking. The evaluation runner stops at approval requests. Only a matching, successful verification can satisfy `helpers.final_check`.

To review command execution interactively, share a folder and choose `/mode manual`. Request `/tool repo__verify {"command":"pwd"}`. Check the Docker image, resolved command and network setting before approving or skipping. A host shell request uses `repo__shell` and runs with the service account's access. Keep untrusted projects on the disposable Docker path.

## Phase 2 verification

Run `uv run --frozen pytest -q` first. On Windows, `.\scripts\verify-local.ps1` uses temporary PostgreSQL and Redis containers and local Chrome. Set `HARNESS_TEST_BROWSER_MCP=1`, `HARNESS_TEST_DOCKER=1` and `HARNESS_TEST_OPIK=1` to include the two browser servers, real Docker checks and local Opik.

For live regression runs, preload `python:3.13-alpine` and `python:3.12-slim`, start the loopback Docker worker on 8766, and configure the primary model with an environment credential. Install Chrome and cache the pinned server once with `npx -y @playwright/mcp@0.0.87 --help`. The browser fixture uses `npx --offline`, an isolated browser and the loopback host. The runner creates temporary profiles and stores reports outside the checkout under test. It does not import fallback models, shared folders, channels, scheduled work, user skills or additional MCP servers. The coding grader runs separately in Docker with networking disabled. Live model requests may cost money.

```powershell
uv run --frozen --env-file "$HOME/.novex/.env" python scripts/verify-live.py --config "$HOME/.novex/config.json" --live --require-opik --output-dir reports/verification/candidate
$reports = Get-ChildItem reports/verification/candidate -Filter '*.json' | Select-Object -ExpandProperty FullName
uv run --frozen --env-file "$HOME/.novex/.env" python scripts/check-opik.py --config "$HOME/.novex/config.json" $reports
```

Choose a new output directory for each run. Use `--baseline-dir` to compare against another directory with the same dataset versions. The runner exits nonzero for a failing case or required delivery failure. The readback command separately checks that each score links to the completed turn in the configured project. It compares model usage, helper parents, tool names and approval call IDs with the session report. It exits nonzero for missing evidence. Only metadata is exported by the CLI evaluator.

### Recovery and permission review

After a restart, an interrupted read can resume. For an interrupted action, inspect the pending tool and its original arguments. Check the actual file, worker journal or provider before using `/reconcile`, the review button, or `novex reconcile SESSION --revision N --command-id ID`. Acknowledgment never retries the action. Submit any subsequent work as a new request. Changing modes can revoke a queued standing permission. Any changed file or connector identity needs a fresh proposal.

### Distribution

Build with `uv build --wheel`. Run `uv run --frozen python scripts/check-wheel.py PATH_TO_WHEEL --previous PATH_TO_PREVIOUS_WHEEL` on each platform. This installs both local wheels in order into a temporary uv tool directory. It verifies CLI startup, bundled skills and retention of the token, profile and a locally edited skill. Without `--previous` it exercises a reinstall. The installers accept `NOVEX_SOURCE` for a pinned wheel or revision, and discover the executable using `uv tool dir --bin`. A running service keeps its loaded code until it restarts.

### Editor integration (`novex acp`)

The editor starts `novex acp` and reads protocol messages from its standard output; Novex writes its own messages and errors to standard error, which editors usually show in their agent or ACP log (in Zed: the command palette, `dev: open acp logs`). If the agent panel shows nothing, run `novex doctor` and check that the editor can find the `novex` executable. On first use with a local service, `novex acp` starts the service like the terminal does. Each editor session is a normal Novex session, visible in `novex list`.
