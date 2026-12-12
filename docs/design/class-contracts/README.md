# Class and interface contracts

These contracts describe the initial design. Concrete adapters implement the contract of their port. During implementation every class receives a docstring explaining its responsibility and lifecycle, with a linked test. Extend this catalog and traceability when adding a class. Provider errors, cancellation and deadlines cross boundaries as typed outcomes.

## Domain objects

| Class or port | Responsibility | Input → output | Contract test |
|---|---|---|---|
| User | Represents a verified actor and tenant membership | Identity claims → actor ID and roles | Reject a cross-tenant session resume |
| VoiceSession | Owns the conversation identity and linked client access | Session ID and memberships → authorized session view | Resume after disconnect |
| AudioFrame | Carries timestamped audio with format and playback generation | Bytes and metadata → immutable frame | Reject a stale output generation |
| Transcript | Carries recognized text, language and finality | Speech update → typed transcript | Partial text cannot commit a turn |
| ConversationTurn | Groups input and response under one turn ID | Final transcript or text → turn record | Deduplicate repeated final transcript |
| AgentTask | Tracks objective, revision, budget and lifecycle | Commands → versioned transitions | Race steering against dispatch |
| ToolCall | Describes one validated operation and its external ID | Tool name and arguments → proposed action | Bind approval to exact arguments |
| ToolResult | Records success, failure or uncertain external outcome | Provider response → structured outcome | Represent timeout after commit |
| Interruption | Records speech onset and invalidated output generation | Onset timestamp → interruption event | Repeated onset is harmless |
| PermissionRequest | Binds a decision to actor scope, action revision and expiry | Action proposal → approval record | Reject expired or superseded approval |
| SandboxSession | Identifies isolated workspace, backend, lease and limits | Job allocation → sandbox handle | Reclaim expired lease |
| SubagentTask | Links delegated work to its parent and remaining budget | Parent grant → bounded child task | Prevent permission expansion |
| VoiceResponse | Associates outgoing speech with turn and generation | Text chunks → response identity | Discard late chunks after interruption |
| AgentEvent | Represents a committed session fact | Transition → sequenced event | Replay duplicates once |

## Media and models

| Class or port | Responsibility | Input → output | Contract test |
|---|---|---|---|
| VoiceSessionOrchestrator | Runs per-session audio and command loops independently | Input frames and events → transcripts, commands and speech | Slow tool leaves microphone responsive |
| AudioPipeline | Normalizes and bounds audio streams | Frames → timestamped normalized frames | Handle overrun and discontinuity |
| VADService | Detects speech onset and silence | Frames → activity observations | Noise and overlapping speech fixtures |
| TurnManager | Combines VAD and transcript finality into turns | Activity and transcripts → completed input | Avoid duplicate and premature endpoints |
| InterruptionManager | Advances generation and coordinates playback cancellation | Speech onset → stop and flush | Late audio after barge-in |
| SpeechOutputManager | Streams synthesis and fences playback by generation | Text fragments → playable frames | Cancel a blocked synthesizer |
| AudioTransport | Abstracts bidirectional audio and playback control | Send, receive, stop, flush → frames and acknowledgments | Disconnect during speech |
| STTProvider | Streams recognition updates | Async audio → partial and final transcripts | Arabic and English contract fixtures |
| LLMProvider | Streams model text and structured action proposals | Context and tool definitions → deltas | Handle incomplete tool arguments |
| TTSProvider | Synthesizes incrementally | Text stream → audio stream | Verify first playable frame precedes stream end |
| RealtimeVoiceProvider | Adapts native speech-to-speech sessions | Audio and controls → audio and structured events | Enforce the same permission and interruption contracts |

## Harness and infrastructure

| Class or port | Responsibility | Input → output | Contract test |
|---|---|---|---|
| AgentHarness | Runs the headless task loop for every interface | Turn and durable state → events and proposed work | Identical task behavior via CLI and voice |
| SteeringQueue | Orders user corrections for a running task | Versioned commands → pending instructions | Apply correction before the next external action |
| ContextManager | Constructs the next model input within budget | Task state, memory and tools → prompt context | Preserve pending approval reference |
| ContextCompactor | Summarizes older turns while retaining active constraints | History and token allowance → summary and references | Force compaction after corrected meeting time |
| MemoryStore | Persists and retrieves scoped memories | Authorized query → scoped entries | Expiry and tenant isolation |
| SkillManager | Loads versioned skills from configured sources | Skill declaration → task instructions | Reject incompatible or unauthorized skill |
| ToolRegistry | Resolves typed native and MCP definitions | Task and grants → relevant tool schemas | Reject duplicate names and invalid schemas |
| PermissionGate | Enforces permissions and approval revision before dispatch | Actor, action and policy → allow, deny or request approval | Race approval with correction |
| ToolExecutor | Validates, dispatches and reconciles an operation | Authorized call → durable result | Recover from timeout after external commit |
| SubagentManager | Delegates independent work within parent limits | Parent task → child tasks and aggregated progress | Bound concurrency and cancel descendants |
| RemoteDispatcher | Claims jobs and supervises remote workers | Job ID and deadline → lease and progress | Recover stale lease without repeating side effects |
| SandboxManager | Selects an allowed backend and manages cleanup | Job policy → sandbox handle and artifact references | Reclaim resources after timeout |
| Sandbox | Defines create, run, collect, cancel and release operations | Scoped job → result and workspace artifacts | Apply lifecycle suite to every backend |
| DockerSandbox | Implements the local restricted sandbox contract | Job specification → local isolated process | Resource limits and workspace separation |
| ModalSandbox | Implements the optional remote sandbox contract | Authorized job → remote handle and result | Cancel and confirm remote cleanup |
| MessageBus | Delivers commands and worker jobs to their owners | Idempotent command → durable acceptance | Recover redelivery after crash |
| EventBus | Distributes committed session facts to subscribers | Outbox records → live notifications | Recover gaps using sequence cursor |
| OpikExporter | Exports session events, turn traces, model-call and tool spans and evaluation results | Queues an `llm` span for every model call (turn, compaction, delegated assistant) with tokens and cost, tool starts and completions with a shared span ID, and rejected proposals. Delegated calls reference their parent span. Content capture is opt-in, bounded and redacted. Delivery holds batches through outages. The evaluation runner waits for batch acknowledgments. | Operators can follow actual tool executions in the Spans view and check evaluation delivery in the report. |
| EvaluationEngine | Runs versioned fixtures and compares measured outcomes. Browser cases serve a fixture page on a loopback port; coding cases share a temporary copy of a fixture project and run its check (protected files restored, no credentials, time-limited). Cases that act require `--live` and never receive approvals from the runner: only their permission mode grants actions. | Dataset and configuration → per-case scores and regressions against a baseline | Measure every change to prompts, skills, tools or the model |

## Implemented classes

| Class | Runtime responsibility | Source |
|---|---|---|
| AgentHarness | Coordinates model turns, tool policy, steering, durable approvals and results. Starts operator sessions with the configured `workspace_folder` and routes typed text from every adapter through `submit`, which handles `/repo`. Compacts with a model-written summary (falling back to excerpts), mirrors it to `sessions/<id>.md`, and adds the shared folder's project instruction files to each prompt. Expands `/verify` and `/verify URL` into verification requests. Attaches the current request's newest screenshots (application `vision` module) to the next model call only, never to stored history, unless `vision` is `off`. Records a content-addressed checkpoint before each `repo__write`/`repo__edit` and serves `checkpoint_turns` and a revision-bound, idempotent `rewind` that refuses, changing nothing, when a file changed after Novex's edit. Marks turns from public adapters as remote, so standing approvals and mode upgrades never apply to them. | [agent_loop](../../../src/voice_agent/application/harness/agent_loop.py) |
| SkillManager | Indexes skills from the profile's `skills_dir` and the Novex home (`~/.novex/skills`), first folder winning on a name clash. Described skills (front matter `description`) appear in the prompt as one bounded index line each and are read on demand through the read tools `skill__load` (instructions or a text reference file confined to the skill's folder) and `skill__search`, offered only while a described skill exists; skills without a description stay inline under the legacy 8 KB/16 KB limits. Re-reads changed files on each call. | [skill_manager](../../../src/voice_agent/application/harness/skill_manager.py) |
| SkillRefused | Signals a skill that `novex skills add` did not install (unsafe score, link, oversize, no description, missing scanner or failed scan); the message says why. | [skill_install](../../../src/voice_agent/infrastructure/skill_install.py) |
| DelegatingRegistry | Executes up to three independent research objectives in parallel. Each assistant gets only the read-policy tools of the session's registry, including shared-folder reads, and a budget of `delegation_reads` reads. It then answers without tools. One assistant's failure is returned as that objective's error, while a superseded session still stops the whole call. Standing permission modes are applied by the harness through `standing_approval`, which approves reads in every mode, workspace edits in `accept-edits`, and workspace tools and non-risky commands in `auto`. It never approves third-party connectors. | [subagent_manager](../../../src/voice_agent/application/harness/subagent_manager.py) |
| Tool | Binds an advertised schema to the operator's policy and external destination. | [tool_registry](../../../src/voice_agent/application/harness/tool_registry.py) |
| ToolRegistry | Discovers configured tools and invokes them at their external server. | [tool_registry](../../../src/voice_agent/application/harness/tool_registry.py) |
| AudioTransport | Exchanges bounded microphone PCM and transcript or playback events with a client. | [audio_transport](../../../src/voice_agent/application/ports/audio_transport.py) |
| EventBus | Wakes live consumers after a committed session update. | [event_bus](../../../src/voice_agent/application/ports/event_bus.py) |
| LanguageModel | Produces an assistant reply or one structured tool request per step. | [llm_provider](../../../src/voice_agent/application/ports/llm_provider.py) |
| MemoryStore | Reads the authenticated owner's durable preferences for model context. | [memory_store](../../../src/voice_agent/application/ports/memory_store.py) |
| RealtimeProvider | Connects a native speech stream with the same session and tool permissions. | [realtime_provider](../../../src/voice_agent/application/ports/realtime_provider.py) |
| SandboxRunner | Executes one bounded program and returns its status, output and requested artifacts. | [sandbox](../../../src/voice_agent/application/ports/sandbox.py) |
| STTProvider | Streams microphone audio and produces partial, final and onset events. | [stt_provider](../../../src/voice_agent/application/ports/stt_provider.py) |
| TTSProvider | Yields little-endian 24 kHz PCM chunks for assistant speech. | [tts_provider](../../../src/voice_agent/application/ports/tts_provider.py) |
| InterruptionManager | Tracks provider response IDs whose remaining audio the client must discard. | [interruption_manager](../../../src/voice_agent/application/voice/interruption_manager.py) |
| TurnManager | Accumulates committed STT fragments until endpointing closes the utterance. | [turn_manager](../../../src/voice_agent/application/voice/turn_manager.py) |
| ServerConfig | Defines one trusted MCP server, either a `url` endpoint or a local stdio `command` with a non-secret `env`, the tool names this operator permits, and the `auto_mode` subset of confirm tools that auto mode may run without asking. | [config](../../../src/voice_agent/config.py) |
| ModelConfig | Identifies the tool-capable chat endpoint, optional credential source and optional inference timeout. | [config](../../../src/voice_agent/config.py) |
| ProviderConfig | Holds an operator-approved API base, credential variable, model allowlist and shared chat settings. | [config](../../../src/voice_agent/config.py) |
| ProviderCatalog | Resolves qualified IDs to server-owned routes, manages route-scoped operator credentials, refreshes local engine inventories and caches hosted catalogs and prices. | [catalog](../../../src/voice_agent/infrastructure/llm/catalog.py) |
| SlashCompleter | Lists implemented command names and aliases from terminal help as the operator types, with a description beside each suggestion. | [editor](../../../src/voice_agent/presentation/cli/editor.py) |
| AgentConfig | Defines the agent's display name, model, tool grants, skills and optional service integrations, including `vision` and `schedules`. The service and evaluator share the headless agent construction path. | [config](../../../src/voice_agent/config.py) |
| ScheduleConfig | Defines one unattended task: name, local time `at`, IANA `timezone`, weekdays, the session's permission `mode` and the prompt. | [config](../../../src/voice_agent/config.py) |
| Scheduler | Starts each due schedule once per slot in a new operator session through the harness's start, manage and submit commands. Command IDs derived from the schedule name and slot make restarts and repeated checks replay instead of starting a second run. Runs only in the dispatcher that holds the lease; slots missed by more than an hour are skipped. | [scheduler](../../../src/voice_agent/application/scheduler.py) |
| Conflict | The command conflicts with the current revision or an operation in flight. | [exceptions](../../../src/voice_agent/domain/exceptions.py) |
| Missing | The authenticated caller cannot access the requested session. | [exceptions](../../../src/voice_agent/domain/exceptions.py) |
| Transcript | Represents a bounded partial or final utterance for a single conversation turn. | [transcript](../../../src/voice_agent/domain/value_objects/transcript.py) |
| AudioBuffer | Queues complete PCM frames and signals overload before audio silently drifts. | [audio_buffer](../../../src/voice_agent/infrastructure/audio/audio_buffer.py) |
| ChatModel | Sends chat requests, connects directly to loopback model servers, streams reply text and assembles complete function arguments before validation. | [chat](../../../src/voice_agent/infrastructure/llm/chat.py) |
| FallbackModel | Selects the service-wide model and retries configured alternatives before visible output. Restores private tool continuations scoped to the issuing model. When a request carries screenshots, sends them only to models whose catalog entry lists image input (or to every model with `vision: on`), replaces them with a note for the rest, tries image-capable fallbacks first and reports `images_viewed`. | [chat](../../../src/voice_agent/infrastructure/llm/chat.py) |
| MCPRegistry | Lists allowed MCP tools, plus in-process read tools from `add_local` (installed skills, which survive an outage of every server), and invokes their real, advertised names over HTTP or, for command servers, through `StdioSessions`. Turns image content into conversation artifacts and returns local server errors to the model as results. A tool the server marks destructive is always `confirm`. Caches the discovered catalog for 30 seconds, shared by its per-session copies; `discover_call` lists only the owning server afresh, so a dispatched call is always checked against the tool as advertised now. | [registry](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| DiscoveryUnavailable | Identifies complete external catalog unavailability so an agent with local tools can continue serving them. | [registry](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| EverydayRegistry | Adds read-only arithmetic, time-zone and JSON tools to the profile's MCP grants. Shares the same schema checks, session binding, and audit path as external calls. | [everyday tools](../../../src/voice_agent/infrastructure/everyday_tools.py) |
| ChatFileRegistry | Adds read-only listing and paginated UTF-8 reading for the file or folder the operator shared with one chat. It confines host access to that selection while forwarding configured tools to the existing registry. With a `verify` profile it adds `repo__verify` for folders, a read that runs in the sandbox. | [chat files](../../../src/voice_agent/infrastructure/chat_files.py) |
| EditableChatFileRegistry | Extends the chat file reader with `repo__write`, `repo__edit` and, for folders, `repo__shell` when `chat_file_editing` is enabled. Each tool uses the `confirm` policy, so it runs only after a revision-bound approval. Writes refuse links, special files and paths outside the selection. Refused changes return an error result without modifying anything. Commands run on the operator's computer in the shared folder with a timeout, bounded output and secret-named environment variables removed. | [chat edits](../../../src/voice_agent/infrastructure/chat_edits.py) |
| LiveProgress | Holds the in-flight model call's progress per session, in memory only: phase, model, a bounded tail of thinking text, streamed sizes and timings. The harness starts and finishes an entry around each model call, and adapters feed it while streaming. Clients read it through `/sessions/{id}/progress` and unsequenced SSE `progress` frames, with thinking text removed for the read-only viewer. It never changes session state, approvals or sequencing, and it is lost on restart. | [live progress](../../../src/voice_agent/application/harness/live_progress.py) |
| Renderer | Formats session snapshots for an interactive terminal: header, tool and result lines, approval cards with removed and added lines, answers and notices. It strips control characters from remote text and uses color only on a terminal that allows it, honoring `NO_COLOR` and the plain theme. It falls back to ASCII when the output encoding cannot show its symbols. It also draws the welcome card, the working line, collapsed thoughts, the turn summary, the footer with its coloured context bar, and the `/cost` report. It shows the permission-mode badge and offers the `a` answer only when a mode would approve that kind of proposal. It never changes session data. | [terminal renderer](../../../src/voice_agent/presentation/cli/render.py) |
| Unchanged | Signals a refused local write that left the shared selection untouched. | [chat edits](../../../src/voice_agent/infrastructure/chat_edits.py) |
| OpikExporter | Exports turn traces with a span for every model call and tool call (including rejected proposals, compaction and delegated model calls), and acknowledged evaluation batches, to the configured project. Metadata-only unless `opik_content` is set; then bounded content with secret-looking fields redacted. Holds batches and retries with backoff while Opik is unreachable. | [opik](../../../src/voice_agent/infrastructure/observability/opik.py) |
| SessionStore | Serializes commands per database and atomically records their resulting snapshots. | [sessions](../../../src/voice_agent/infrastructure/persistence/sessions.py) |
| PostgresConnection | Adapts the store's static parameterized statements to psycopg's parameter syntax. | [storage](../../../src/voice_agent/infrastructure/persistence/storage.py) |
| RealtimeVoiceProvider | Bridges native speech to durable harness turns and speaks their committed results. | [native](../../../src/voice_agent/infrastructure/realtime/native.py) |
| SandboxJobs | Owns worker-local job handles, bounded concurrency, cancellation and recent results. | [server](../../../src/voice_agent/infrastructure/sandbox/server.py) |
| AgentWorkspace | Stores each session's sandbox files and working directory, pages text reads and atomically commits changes against the observed workspace revision. Returns syntax diagnostics for the exact text of a committed write or edit and permits read-only checks of a session file. | [workspace](../../../src/voice_agent/infrastructure/sandbox/workspace.py) |
| DeepgramSTT | Forwards PCM frames to the recognizer and returns endpointed transcript events. | [deepgram](../../../src/voice_agent/infrastructure/stt/deepgram.py) |
| DeepgramTTS | Streams mono 24 kHz PCM for a configured provider voice. | [deepgram](../../../src/voice_agent/infrastructure/tts/deepgram.py) |
| PeerAudio | Receives bounded PCM messages and sends transcript or playback events over SCTP. | [peer](../../../src/voice_agent/infrastructure/webrtc/peer.py) |
| PeerService | Owns authenticated peer connections, negotiation deadlines and provider task cleanup. | [peer](../../../src/voice_agent/infrastructure/webrtc/peer.py) |
| StartRequest | Specifies the session timezone and a retry-safe client command ID. | [server](../../../src/voice_agent/presentation/api/server.py) |
| TurnRequest | Carries a text instruction bound to the revision the caller observed. | [server](../../../src/voice_agent/presentation/api/server.py) |
| RevisionRequest | Names the observed session revision and retry-safe command identifier. | [server](../../../src/voice_agent/presentation/api/server.py) |
| DecisionRequest | Approves or cancels the exact revision displayed to the caller. | [server](../../../src/voice_agent/presentation/api/server.py) |
| SessionControl | Validates a named session action, optional value, observed revision and retry key. | [server](../../../src/voice_agent/presentation/api/server.py) |
| TerminalWorkspace | Tracks the operator's local directory and unsent file mention independently for each session. | [workspace](../../../src/voice_agent/presentation/cli/workspace.py) |
| BrowserSessions | Signs the web workspace in without the page holding the token: exchanges a pasted token, or a two-minute single-use terminal link, for a 30-day HttpOnly, SameSite=Strict cookie signed with a key derived from the actor's token, so rotating the token signs every browser out. Cookie changes and the speech socket must come from the page's own origin. Viewer cookies stay read-only. | [browser_auth](../../../src/voice_agent/presentation/api/browser_auth.py) |
| EdgeGuard | ASGI middleware in front of the service. With host restriction on, accepts only loopback names and the `VOICE_AGENT_PUBLIC_URL` host (421 otherwise). Marks requests remote when they arrive through the public host or carry forwarding headers, hides the API docs from remote requests, and adds security headers, CSP on pages and HSTS over HTTPS. Answers 429 to clients that `FailureLimiter` has blocked and refuses remote request bodies over 1 MiB. | [edge](../../../src/voice_agent/presentation/api/edge.py) |
| FailureLimiter | Counts failed sign-ins (a 401 to a request that carried a bearer token, a session cookie or the sign-in form) per client address, allowing a burst of ten and then one more every six seconds, so only the guessing client is slowed. Bounded to 4,096 addresses. | [edge](../../../src/voice_agent/presentation/api/edge.py) |
| RemoteHarness | Wraps the harness for a remote speech connection so every `turn` and `submit` it forwards is marked remote. | [remote](../../../src/voice_agent/application/harness/remote.py) |
| VerifyConfig | Validates the sandbox profile: image name, one-line setup commands, setup files relative to the folder, named check commands, exclusions, timeout and resource limits, and whether the check may use the network (off by default). | [config](../../../src/voice_agent/config.py) |
| DockerVerifier | Runs one check for `repo__verify`: copies the shared folder without secrets, links, VCS or dependency folders, applies candidate edits to the copy only, builds or reuses a cached setup image, and runs the command in a container with no network, no capabilities, resource limits and a read-only source mount. A timeout removes the container. Refuses rather than running on the host when Docker is unavailable. | [verification](../../../src/voice_agent/infrastructure/verification.py) |
| FileCheckpoints | Stores the before and after contents of files Novex edits as content-addressed blobs per session, and restores them only when the file still holds the recorded content, deleting files Novex created. | [checkpoints](../../../src/voice_agent/infrastructure/checkpoints.py) |
| StdioSessions | Owns one long-lived process and MCP session per local command server on a background loop, queues calls to it, starts it in its own folder under the data directory with a minimal environment, and restarts it after an error or timeout. | [stdio](../../../src/voice_agent/infrastructure/mcp/stdio.py) |
| NoRedirect | Keep the bearer credential on the API origin configured by the operator. | [commands](../../../src/voice_agent/presentation/cli/commands.py) |
| ChatLink | Links an operator-authorized private sender to one existing local session. | [config](../../../src/voice_agent/config.py) |
| ChannelConfig | Selects explicit private chats to receive session answers and approval requests. | [config](../../../src/voice_agent/config.py) |
| Channels | Authenticates platform callbacks, accepts commands, and delivers committed updates. Typed messages use `AgentHarness.submit`; voice-note transcripts stay ordinary turns. | [channels](../../../src/voice_agent/presentation/webhooks/channels.py) |
| DeepgramSpeech | Supplies the paired recognition and synthesis interfaces for a single account. | [speech](../../../src/voice_agent/presentation/websocket/speech.py) |
| PeerOffer | Carries an authenticated browser SDP offer and PCM capture settings. | [speech](../../../src/voice_agent/presentation/websocket/speech.py) |
| MicrophoneCapture | Batches live microphone samples into bounded PCM frames. | [Audio worklet](../../../frontend/audio/capture.js) |
| JobJournal | Persists bounded job results and marks interrupted jobs for reconciliation at startup. | [Worker journal](../../../src/voice_agent/infrastructure/sandbox/journal.py) |
| VoiceSession | Creates the initial persisted conversation snapshot. | [Session](../../../src/voice_agent/domain/entities/voice_session.py) |
| ConversationTurn | Validates an instruction and renders its journal message. | [Turn](../../../src/voice_agent/domain/entities/conversation_turn.py) |
| ToolCall | Binds a dispatch proposal to the external destination, schema identity and policy. | [Tool call](../../../src/voice_agent/domain/value_objects/tool_call.py) |
| MessageBus | Accepts commands atomically and replays the original receipt on retry. SessionStore implements this protocol. | [Command contract](../../../src/voice_agent/application/ports/message_bus.py) |
