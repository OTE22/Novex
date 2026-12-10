# Requirements traceability

Architecture boundaries are defined in [the design](architecture/overview.md). Each row identifies its design owner, implementation slice and acceptance test. Rows describe target coverage. The evidence below identifies the subset implemented and tested in the local headless profile.

| Requirement | Design owner | Slice | Planned test |
|---|---|---|---|
| FR-01 | AudioTransport | 3 | Duplex browser fixture |
| FR-02 | STTProvider | 3 | Chunked recording |
| FR-03 | TTSProvider | 3 | Incremental synthesis fixture |
| FR-04 | VADService | 3 | Noise and overlap corpus |
| FR-05 | TurnManager | 3 | Pauses, false starts and corrections |
| FR-06 | InterruptionManager | 3 | Interrupt during a slow calendar lookup |
| FR-07 | LLMProvider | 2 | Provider contract and failover suite |
| FR-08 | ToolExecutor | 2 | Read availability and book once |
| FR-09 | ContextManager | 4 | Compaction, restart and deletion |
| FR-10 | SkillManager | 4 | Load and revoke a skill |
| FR-11 | SandboxManager | 5 | Same lifecycle test locally and remotely |
| FR-12 | SubagentManager | 5 | Child timeout and parent cancellation |
| FR-13 | ToolRegistry | 4 | MCP schema and permission checks |
| FR-14 | PermissionGate | 2 | Reject stale approvals, reconcile duplicate delivery |
| FR-15 | EventBus | 6 | Compare UI to committed events after reconnect |
| FR-16 | STTProvider | 3 | Per-cohort recognition and scheduling scores |
| FR-17 | AgentHarness | 2 | Cross-channel scheduling and steering |
| FR-18 | EvaluationEngine | 6 | Side-effect-free replay and baseline comparison |
| NFR-01 | VoiceSessionOrchestrator | 7 | Client audio timestamps at target load |
| NFR-02 | SpeechOutputManager | 7 | Playback loopback capture |
| NFR-03 | VoiceSessionOrchestrator | 7 | Synthetic session success and incident accounting |
| NFR-04 | RemoteDispatcher | 7 | Mixed media and worker load; measure saturation |
| NFR-05 | PermissionGate | 7 | Cross-tenant denial, expiry and secret redaction |
| NFR-06 | ToolExecutor | 7 | Provider outage, worker loss, reconnect and replay |

## Implemented evidence

Novex is the default agent name. Profile tests check the name in model requests, including a custom agent and an evaluation run. The terminal and Chrome tests check the displayed name, and a local voice fixture checks the native speech instructions. Spoken self-identification with a hosted provider requires a live voice account. [Agent profiles](../tests/integration/test_agent_profiles.py) · [Terminal](../tests/integration/test_terminal_sessions.py) · [Dashboard](../tests/e2e/test_browser.py) · [Native voice](../tests/audio/test_native_voice.py)

| Capability | Implementation and contract evidence |
|---|---|
| FR-07 · Terminal provider setup | Keyboard regressions cover slash completion, model filtering, arrow selection, masked key entry and cancellation. A keyless engine can retry failed discovery. An authenticated HTTP fixture checks key persistence, viewer rejection, provider and endpoint isolation, model selection and inference. Hosted credential acceptance depends on the chosen provider account. [Terminal picker regressions](../tests/integration/test_terminal_picker.py) |
| FR-07, FR-08 · Local model engines | Ollama, vLLM and SGLang fixtures exercise keyless discovery, newly served IDs, tagged and namespaced IDs, streamed function calls, approval and tool-result replay. A real local Ollama server with installed `qwen2.5:1.5b` completed plain chat and a streamed harness turn that called a read-only MCP tool and returned its value. Live vLLM and SGLang inference and model-specific parser settings still require verification on deployed engines. [Provider regressions](../tests/integration/test_model_providers.py) · [Local setup](../README.md#run-local-models-with-ollama-vllm-or-sglang) |
| FR-08, FR-13 · Static syntax diagnostics | Regression tests exercise supported grammars, session isolation, read-only MCP diagnostics, and automatic checks following file edits. A Python fixture detects accidental execution. A real stdio LSP client opens an unsaved buffer, checks a UTF-16 range, fixes the error and closes the document. These checks run offline. Individual editor integrations need a check in the intended editor. [Parser and LSP regressions](../tests/contract/test_syntax.py) · [MCP regression](../tests/contract/test_workspace_tools.py) |
| FR-08, FR-11, FR-13, FR-14 · Bash and workspace tools | The model discovers workspace tools through MCP. Scope is supplied by the harness. Regressions exercise natural-language write proposals, approvals, private per-session files, restart, concurrent updates, Bash pipelines, exit codes and persistent cwd using Docker. Podman and hosted Modal need real-engine checks. [Workspace regressions](../tests/contract/test_workspace_tools.py) |
| FR-07, FR-13 · model providers | Local provider fixtures exercise discovery, paid-model metadata, terminal and browser selection, credential isolation, tool results and private continuation replay for JSON and SSE responses. Public OpenRouter and NVIDIA model catalogs were queried without inference. Authenticated inference, regional entitlements, rate limits and billing require real provider accounts. [Provider regression](../tests/integration/test_model_providers.py) · [Browser regression](../tests/e2e/test_browser.py) |
| FR-01 to FR-06, FR-16 | [Browser voice transport](../src/voice_agent/presentation/websocket/speech.py), [browser microphone and playback](../frontend/audio/voice.js), [generation and streaming checks](../tests/interruption/test_streaming.py). Acoustic and dialect quality baselines need consented fixtures. |
| FR-07, FR-08, FR-13 | [Model adapter](../src/voice_agent/infrastructure/llm/chat.py), [external MCP registry](../src/voice_agent/infrastructure/mcp/registry.py), [model-to-external-service regression](../tests/integration/test_api.py). |
| FR-09, FR-10 | [Context compaction](../src/voice_agent/application/harness/compaction.py), [skill loading](../src/voice_agent/application/harness/skill_manager.py), [memory, context and skills tests](../tests/unit/test_features.py). |
| FR-11, FR-12 | [Isolated local and remote MCP worker](../src/voice_agent/infrastructure/sandbox/server.py), [bounded delegation](../src/voice_agent/application/harness/subagent_manager.py), [child-grant tests](../tests/security/test_policy.py). Modal requires a provisioned account. |
| FR-14, NFR-05, NFR-06 | [Harness decisions and steering](../src/voice_agent/application/harness/agent_loop.py), [external write recovery tests](../tests/interruption/test_harness.py), [role tests](../tests/security/test_policy.py). |
| FR-15, FR-17 | The [React chat workspace](../frontend/dashboard/src/app.jsx) shares the session API with the [CLI](../tests/integration/test_cli.py) and [channel adapters](../src/voice_agent/presentation/webhooks/channels.py). [Chrome regressions](../tests/e2e/test_browser.py) cover mobile draft retention through login, keyboard submission, Markdown replies, chat search, linked sessions, masked provider setup, live approvals, replay and a WebRTC microphone fixture. Hosted model inference, real microphones and speech-provider quality require live services or hardware. |
| FR-18 | [Replayable journal](../src/voice_agent/infrastructure/persistence/sessions.py), [regression runner](../src/voice_agent/evaluation.py), [Opik export](../src/voice_agent/infrastructure/observability/opik.py). |
| Storage and synchronization | [PostgreSQL and Redis contract](../tests/contract/test_deployment.py). |
| Production targets | One-second first audio, 200 ms interruption, 100 live voice sessions and monthly 99.9% availability require deployment measurements. |
| Authenticated voice transports | [Real WebRTC data channel round trip](../tests/audio/test_webrtc.py), [signed Twilio callbacks and retry handling](../tests/contract/test_telephony.py). |
| Dispatch and closure | [Exclusive dispatcher lease, readiness and stale work after session close](../tests/integration/test_lifecycle.py). |
| Parallel delegation and command races | [Three-way concurrent delegation and overlapping retries](../tests/load/test_concurrency.py). |
| Remote worker lifecycle | [Modal SDK-boundary success and failure cleanup](../tests/contract/test_modal.py), [worker restart journal](../tests/contract/test_sandbox_journal.py). |
| Evaluation export | [Opik HTTP ingestion contract and saved delivery state](../tests/contract/test_opik.py). |
| Channel steering and end-to-end sandbox dispatch | [Signed WhatsApp steering](../tests/integration/test_whatsapp.py), [approval to MCP to Docker](../tests/contract/test_sandbox.py). |
| FR-09, FR-10, FR-17 | Terminal skill listing and manual context compaction use the active skill loader and durable session command path. Regressions exercise the TUI, CLI, resumed model prompt, ownership, retries and pending approvals using local fixtures. [Terminal context regressions](../tests/integration/test_context_commands.py) |
| Reusable agent profiles | Two profiles with separate SQLite stores use the same harness and expose their own skills, models and granted tools. The evaluation CLI uses the configured fallback, skills and delegation tool in a temporary store. The regression uses local HTTP model and MCP fixtures. [Profile regression](../tests/integration/test_agent_profiles.py) |
| Channel handoff | Local tests exercise signed WhatsApp steering, a signed Twilio turn and a native voice model handoff. Live chat delivery, telephone audio and hosted speech quality require configured external services. [WhatsApp](../tests/integration/test_whatsapp.py) · [Twilio](../tests/contract/test_telephony.py) · [Native voice](../tests/audio/test_native_voice.py) |
| FR-09, FR-14, FR-17 · terminal navigation | The CLI resumes an existing session. The TUI lists owner-scoped sessions, shows history, creates fresh sessions and preserves approval binding across a delayed event from the previous session. The HTTP regression checks that `/usage` and `/stats` display the same provider-reported total and that a fresh session reports missing usage. Provider-specific cost reporting requires a live model that supplies it. [Terminal regression](../tests/integration/test_terminal_sessions.py) |
| Operational release decision | The subsystem review records release blockers, service-backed test results, a SQLite restore, delegated usage and headless load measurements. Hosted delivery, remote sandbox lifecycle, speech quality, load and availability need deployment evidence. [Production readiness](production-readiness.md) |
| Terminal command compatibility | Authenticated controls check revisions, owners, retries, branch isolation and deletion. A real CLI retry recovers its original result after another client continues the session. Other tests cover plan mode, read grants, Git patches, file attachments, editor key bindings and browser session links. Live clipboard/display integration varies by desktop, and live sandbox cancellation needs a configured worker. Codex account and platform commands are deferred. [Inventory](codex-terminal-commands.md) · [Command regressions](../tests/integration/test_codex_commands.py) · [Browser check](../tests/e2e/test_browser.py) |
