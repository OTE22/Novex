# System design and review walkthrough

This document describes the target architecture. See [the operational profile](../runbooks/operations.md) for implemented transports and recovery semantics. The scheduling walkthrough illustrates interaction with an external connector. Its calendar data and provider-specific logic live outside the harness.

## Runtime connections

```mermaid
flowchart LR
    subgraph Clients
      CLI["CLI / TUI"]
      UI["Browser dashboard + microphone"]
      Chat["Telegram / WhatsApp"]
      Phone["Linked Twilio call"]
      Editor["Editors · Zed, JetBrains, Neovim"]
    end
    CLI --> API["Authenticated session API"]
    Editor -->|"ACP over stdio"| Bridge["novex acp bridge"]
    Bridge --> API
    UI --> API
    Chat --> Hook["Verified webhook adapters"]
    Phone --> Hook
    Hook --> Commands
    UI <-->|"PCM + speech events"| Media["Voice orchestration · WebSocket / WebRTC"]
    Media <--> Speech["STT / TTS or native speech provider"]
    Media -->|"native handoff"| Commands
    API --> Commands["Start, turn, steer, approve, cancel, end"]
    Commands --> Store[("SQLite / PostgreSQL · commands, receipts, journal")]
    Store -->|"queued or approved step"| Agent["Agent loop"]
    Agent --> Context["Context compaction + memory + skills"]
    Context --> Model["Configured LLM"]
    Model --> Gate["Tool schema + permission gate"]
    Gate -->|"requires approval"| Store
    Gate -->|"permitted dispatch"| Registry["Tool registry"]
    Registry --> Calendar["External MCP tools · calendar and others"]
    Registry --> Children["Parallel read-only subagents"]
    Registry --> Worker["Sandbox MCP worker"]
    Worker --> Docker["Docker / Podman"]
    Worker --> Modal["Modal remote sandbox"]
    Agent -->|"commit result or speech segment"| Store
    Agent -.-> Opik["Opik trace export"]
    Store --> Events["Sequenced replay and SSE"]
    Redis["Redis wakeups"] -.-> Events
    Events --> UI
    Store --> Hook
    Cases["Versioned eval cases"] --> Agent
    Store --> Scores["Score outcome, calls, arguments and events"]
    Scores -.-> Opik
    classDef durable fill:#e4f4f0,stroke:#16705b,color:#13372f
    classDef external fill:#eef2fb,stroke:#425fa8,color:#1b2943
    class Store,Events,Commands durable
    class Speech,Calendar,Modal,Opik,Model external
```

## Session boundary

CLI and TUI clients, the web control center, editors connected through `novex acp`, signed webhooks, and linked WhatsApp and Telegram accounts reach the same authenticated session service. New chats start independent conversations. An explicit, authorized resume links a channel to an existing session. Derive tenant and actor from verified identity. Enforce session membership on every command, subscription, replay and artifact fetch. Channel replies honor the destination's visibility, especially for shared chats. An editor bridge is a client like the terminal: it calls the same HTTP API with the user's token, so approvals, revisions and ownership checks are unchanged. Typed messages may be up to 32,000 characters and may carry up to four images (PNG, JPEG or WebP, 2 MiB each). Voice notes use transcription and ordinary turns. Browser PCM can use WebSocket or the opt-in WebRTC data channel.

## Scheduling walkthrough

1. Authenticate, resolve “tomorrow” in the user's timezone, resolve the engineering team to specific attendees, and clarify ambiguous times or recipients. Read availability through scoped calendar credentials.
2. Stream a spoken proposal for ten. On local speech onset stop playback and invalidate buffered audio tagged with the old generation. Endpoint detection and final transcription produce the correction “eleven.” Partial transcripts only update the UI.
3. Route the correction to the task's steering queue. Serialize proposal revision and approval transitions for this task. Expire the old proposal. Force context compaction here in the acceptance fixture. The revised intent and durable action reference must survive.
4. Present the exact calendar, attendees, timezone, start and duration. Accept a decision only from an authorized actor for that proposal version. Serialize the last validity check and acquisition of the dispatch claim. A correction arriving after the claim triggers reconciliation and, if needed, a separate approved amendment.
5. Persist the external operation ID before sending. If the worker loses its connection after the provider accepts the booking, reconcile by that ID. If the provider cannot establish the outcome, surface an uncertain outcome for review. Retry automatically only when duplicate effects can be ruled out.
6. Reconnect from any linked interface using the last acknowledged event sequence. Show one booking and the same result everywhere. Replaying the trace reads history without invoking external tools.

## Runtime interfaces

| Interface | Contract |
|---|---|
| Session API and CLI | Create, resume, list accessible history, end. Submit turns, steer, cancel tasks and decide approvals. Return command ID and accepted or rejected status. Task outcomes arrive asynchronously. |
| Command bus | Carry tenant, session, actor, command ID, task or turn ID and expected proposal revision where applicable. Deduplicate client and platform retries. Acknowledge durable acceptance before reporting success. |
| Session event stream | Persist state and outbox entry atomically in PostgreSQL. Publish committed events through Redis. Order by per-session sequence. Consumers deduplicate repeats and repair gaps from the log. Retention gaps require a fresh authorized snapshot. |
| Voice media | WebRTC transports audio. Bounded per-session queues report overruns. Drop obsolete playback frames, apply input backpressure, mark discontinuities and ask for repetition when input is incomplete. Cancel old provider streams with a deadline. |
| Execution | The same headless loop drives text and voice. A permission gate checks every native, MCP and delegated action. Subagents inherit a subset of parent permissions and share aggregate budgets. Worker leases, deadlines and dispatch IDs support recovery. |
| Storage and memory | PostgreSQL holds task state, approvals, ordered events and scoped memory. Separate session history from user-authorized long-term memory. Scope summaries and retrieval by tenant and user. Retention sweeps cover summaries, artifacts, traces and backups according to configured expiry. |
| Instrumentation | Correlate session, turn, task, tool call and sandbox IDs. Export redacted spans asynchronously to Opik. OpenTelemetry carries operational signals to monitoring. Bound exporter queues and expose dropped-span counts. Dashboard values come from committed events and measured telemetry. |

## Control center

Render the audio waveform from client media, partial and final transcripts from the voice stream, and execution graph, tool timeline, worker state, approvals, context and memory use from authorized session activity. Show latency, tokens, cost where known, history, replay and evaluation reports. Restrict provider configuration to administrators and reference secrets by ID. Reconnect recovers committed history. Ephemeral waveform samples and partial transcripts expire.

## Deployment and security

Deploy API/media orchestration and worker processes independently from one Python application. Place TLS ingress and verified channel callbacks at the edge. Isolate workers from the control database using scoped service identities. Scope sandbox files, secrets, outbound network access, CPU, memory, storage and runtime per job. The dispatcher chooses an enabled backend compatible with the job's data policy. Restrict hosted inference, remote artifact transfers and trace exports to explicitly enabled destinations. Keep raw audio transient by default. Treat retrieved documents, transcripts, skill descriptions, MCP results and model output as untrusted data. Validate structured arguments, enforce rate limits and record redacted authorization decisions. Production retention periods, credential provisioning, regions and recovery objectives require operator configuration.

## Editable design views

[Object snapshot](../design/uml/object.puml) · [Class relationships](../design/uml/class.puml) · [Scheduling sequence](../design/uml/sequence.puml) · [Execution activity](../design/uml/activity.puml) · [Components](../design/uml/component.puml) · [Deployment](../design/uml/deployment.puml) · [Independent state machines](../design/uml/state.puml)
