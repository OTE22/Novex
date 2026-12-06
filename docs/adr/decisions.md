# Architecture decision records

Status for each decision is proposed for architectural review.

| ID | Decision and rationale | Consequence and validation |
|---|---|---|
| 001 | Use a Python modular application with separate worker processes. A shared domain model supports every interface. | Load-test independent worker and media scaling before considering further service boundaries. |
| 002 | Use WebRTC with LiveKit and interchangeable streaming STT, LLM and TTS adapters. Native speech-to-speech has its own port. | Benchmark endpointing, Arabic cohorts, provider privacy, first audio and cost. Fail over at safe boundaries and suppress old-generation output. |
| 003 | Commit authoritative state, command receipts and outbox records in PostgreSQL. Use Redis for live distribution. | Consumers tolerate duplicates. Restart and reconnect tests must recover after publication fails. |
| 004 | Track steering, playback interruption and task cancellation independently. Compact history separately from authoritative approvals. | Race tests exercise correction before and after external dispatch. |
| 005 | Start local sandbox validation with restricted Docker on isolated workers. Evaluate Modal as the first remote adapter, E2B for batch analysis and Daytona for resumable workspaces. | Compare compatible isolation policies, cold start, artifacts, cancellation, cleanup, residency and cost. Remote backends are opt-in. Firecracker and gVisor are infrastructure alternatives; Wasmtime suits compatible plugins. |
| 006 | Keep durable task state self-hosted. Export redacted spans to configured Opik asynchronously and use OpenTelemetry for operations. | Test outage isolation and data deletion. Exclude raw audio, prompts, secrets and uploaded files from default exports. |
| 007 | Use Compose to establish a reproducible deployment. Introduce a cluster scheduler when availability and scale evidence justify it. | Production release requires recovery, multi-instance behavior, rollback and soak-test evidence. |

## Implemented profile

The agent discovers operator-authorized external MCP tools. Calendar is an example external service. An unknown write outcome is recorded for reconciliation and never automatically replayed. SQLite and PostgreSQL implement durable commands and events, and optional Redis notifications wake SSE streams. Local media options are browser-native speech or authenticated PCM WebSockets. Browser duplex media is independent of the worker loop. The single-owner deployment and remaining verification gates are documented in [operations](../runbooks/operations.md).
