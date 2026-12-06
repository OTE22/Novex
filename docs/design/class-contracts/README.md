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
| OpikExporter | Exports redacted spans and evaluation metadata | Trace records → asynchronous export | Exporter outage leaves task responsive |
| EvaluationEngine | Runs versioned fixtures and compares measured outcomes | Dataset and configuration → per-case scores | Detect language-specific regressions |

## Implemented classes

| Class | Runtime responsibility | Source |
|---|---|---|
| DelegatingRegistry | Executes up to three independent, bounded research objectives with read-only tools. | [delegation](../../../src/voice_agent/application/harness/subagent_manager.py) |
| AgentHarness | Coordinates model turns, tool policy, steering, durable approvals and results. | [harness](../../../src/voice_agent/application/harness/agent_loop.py) |
| Tool | Binds an advertised schema to the operator's policy and external destination. | [ports](../../../src/voice_agent/application/ports/_original.py) |
| ToolRegistry | Discovers configured tools and invokes them at their external server. | [ports](../../../src/voice_agent/application/ports/_original.py) |
| LanguageModel | Produces an assistant reply or one structured tool request per step. | [ports](../../../src/voice_agent/application/ports/_original.py) |
| SkillManager | Reads bounded SKILL.md instructions from an operator-owned directory. | [skills](../../../src/voice_agent/application/harness/skill_manager.py) |
| NoRedirect | Keep the bearer credential on the API origin configured by the operator. | [cli](../../../src/voice_agent/presentation/cli/commands.py) |
| Conflict | The command conflicts with the current revision or an operation in flight. | [domain](../../../src/voice_agent/domain/exceptions.py) |
| Missing | The authenticated caller cannot access the requested session. | [domain](../../../src/voice_agent/domain/exceptions.py) |
| ServerConfig | Defines one trusted MCP endpoint and the tool names this operator permits. | [connectors](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| ModelConfig | Identifies the tool-capable chat-completions endpoint and its credential source. | [connectors](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| AgentConfig | Collects the allowed external connections for the single-owner local service. | [connectors](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| MCPRegistry | Lists allowed MCP tools and invokes their real, advertised names over HTTP. | [connectors](../../../src/voice_agent/infrastructure/mcp/registry.py) |
| ChatModel | Streams model text and assembles complete function arguments before validation. | [model](../../../src/voice_agent/infrastructure/llm/chat.py) |
| FallbackModel | Retries explicitly configured model providers until the first visible text is emitted. | [model](../../../src/voice_agent/infrastructure/llm/chat.py) |
| SessionStore | Serializes commands per database and atomically records their resulting snapshots. | [sessions](../../../src/voice_agent/infrastructure/persistence/sessions.py) |
| DeepgramSpeech | Streams mono PCM to STT and returns streaming PCM from the configured TTS voice. | [speech](../../../src/voice_agent/presentation/websocket/speech.py) |
| PostgresConnection | Adapts the store's static parameterized statements to psycopg's parameter syntax. | [storage](../../../src/voice_agent/infrastructure/persistence/storage.py) |
| OpikExporter | Sends traces outside the agent loop and counts discarded spans on backpressure. | [telemetry](../../../src/voice_agent/infrastructure/observability/opik.py) |
| StartRequest | Specifies the session timezone and a retry-safe client command ID. | [api](../../../src/voice_agent/presentation/api/server.py) |
| TurnRequest | Carries a text instruction bound to the revision the caller observed. | [api](../../../src/voice_agent/presentation/api/server.py) |
| DecisionRequest | Approves or cancels the exact revision displayed to the caller. | [api](../../../src/voice_agent/presentation/api/server.py) |
| ChatLink | Links an operator-authorized private sender to one existing local session. | [channels](../../../src/voice_agent/presentation/webhooks/channels.py) |
| ChannelConfig | Selects explicit private chats to receive session answers and approval requests. | [channels](../../../src/voice_agent/presentation/webhooks/channels.py) |
| Channels | Authenticates platform callbacks, accepts commands, and delivers committed updates. | [channels](../../../src/voice_agent/presentation/webhooks/channels.py) |
| MicrophoneCapture | Batches live microphone samples into bounded PCM frames. | [Audio worklet](../../../frontend/audio/capture.js) |
| SandboxJobs | Owns bounded worker-local jobs, status, cancellation and recent results. | [Sandbox worker](../../../src/voice_agent/infrastructure/sandbox/server.py) |
| RealtimeVoiceProvider | Streams native speech and delegates user objectives to the same durable harness and permission checks. | [Native voice](../../../src/voice_agent/infrastructure/realtime/native.py) |
