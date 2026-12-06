# Requirements traceability

Architecture boundaries are defined in [the design](architecture.md). Each row identifies its design owner, implementation slice and acceptance test. Rows describe target coverage. The evidence below identifies the subset implemented and tested in the local headless profile.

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

| Capability | Implementation and contract evidence |
|---|---|
| FR-01 to FR-06, FR-16 | [Browser voice transport](../src/voice_agent/infrastructure/speech.py), [voice UI](../src/voice_agent/presentation/web/app.js), [generation and streaming checks](../tests/test_streaming.py). Acoustic and dialect quality baselines need consented fixtures. |
| FR-07, FR-08, FR-13 | [Model adapter](../src/voice_agent/infrastructure/model.py), [external MCP registry](../src/voice_agent/infrastructure/connectors.py), [model-to-external-service regression](../tests/test_api.py). |
| FR-09, FR-10 | [Context compaction](../src/voice_agent/application/compaction.py), [skill loading](../src/voice_agent/application/skills.py), [memory, context and skills tests](../tests/test_features.py). |
| FR-11, FR-12 | [Isolated local and remote MCP worker](../src/voice_agent/infrastructure/sandbox_server.py), [bounded delegation](../src/voice_agent/application/delegation.py), [child-grant tests](../tests/test_policy.py). Modal requires a provisioned account. |
| FR-14, NFR-05, NFR-06 | [Harness decisions and steering](../src/voice_agent/application/harness.py), [external write recovery tests](../tests/test_harness.py), [role tests](../tests/test_policy.py). |
| FR-15, FR-17 | [Web control center](../src/voice_agent/presentation/web/index.html), [CLI over HTTP](../tests/test_cli.py), [browser approval test](../tests/test_browser.py), [verified channel adapters](../src/voice_agent/presentation/channels.py). |
| FR-18 | [Replayable journal](../src/voice_agent/infrastructure/sessions.py), [regression runner](../src/voice_agent/evaluation.py), [Opik export](../src/voice_agent/infrastructure/telemetry.py). |
| Storage and synchronization | [PostgreSQL and Redis contract](../tests/test_deployment.py). |
| Production targets | One-second first audio, 200 ms interruption, 100 live voice sessions and monthly 99.9% availability require deployment measurements. |
