# Requirements and acceptance criteria

Actors are the end user, session collaborator, administrator, evaluator and worker identity. The hybrid deployment explicitly enables each hosted provider. Targets below are proposed release criteria.

| ID | Capability | Acceptance |
|---|---|---|
| FR-01 | Bidirectional voice | Browser sends and receives overlapping audio |
| FR-02 | Streaming transcription | Partial and final text arrive in order during speech |
| FR-03 | Streaming synthesis | Playback begins before text generation ends |
| FR-04 | Voice activity detection | Detect speech in quiet and noisy audio |
| FR-05 | Automatic turn detection | Commit each completed utterance once |
| FR-06 | Barge-in | Fence old playback while preserving valid work |
| FR-07 | Provider independence | Swap providers through configuration and handle failure |
| FR-08 | Autonomous tools | Select a registered tool and validate its arguments |
| FR-09 | Short and persistent memory | Resume authorized context and honor expiry |
| FR-10 | Dynamic skills | Load scoped instructions at runtime |
| FR-11 | Local and remote sandboxes | Run, cancel and clean up isolated jobs |
| FR-12 | Multi-agent orchestration | Delegate concurrently within aggregate budget |
| FR-13 | MCP integration | Discover and call authorized tools through MCP |
| FR-14 | Human approval | Authorize exact external effects before dispatch |
| FR-15 | Live dashboard | Display live execution, usage and approvals |
| FR-16 | Multilingual conversation | Handle English, Levantine and MSA plus mixed turns |
| FR-17 | Headless operation | Use CLI, TUI, API, channels and ACP editors without audio |
| FR-18 | Replay and evaluation | Reconstruct traces and evaluate versioned fixtures |
| FR-19 | Image input | Attach up to four images to a typed message from web, terminal, API or editor; a model without vision says so |
| FR-20 | Check own changes | After untested edits, run one sandboxed check before answering, within the session's permission mode |
| FR-26 | Production operation | Apply numbered schema migrations once and refuse newer databases, fail readiness while draining or migrating, give running steps a shutdown grace, and export content-free OpenTelemetry GenAI spans |
| FR-25 | Long tasks | Reset the context to a written handoff note on request, and optionally have a separate reviewer check each final answer once against the tool results |
| FR-24 | Versioned protocol | Serve threads, turns, items and server-requested approvals as versioned JSON-RPC over WebSocket and stdio, through the same harness entry points as HTTP, with bounded in-flight requests |
| FR-23 | Hooks, rules and settings layers | Check every tool call in one order (hooks, deny, ask, mode, allow, person), run lifecycle hooks, merge user, profile and managed settings, and apply project rules only as far as trust allows |
| FR-22 | Saved test cases | Save a finished request with chosen checks and copies of its files, and replay saved requests against the current model, reporting what broke or was fixed |
| FR-21 | Phone approvals | Notify opted-in devices of a waiting approval without sending its content, and accept a tap or confirmed spoken decision bound to the shown revision |
| NFR-01 | First audible response | Simple turn p95 ≤ 1 s from actual speech end |
| NFR-02 | Playback stop latency | p95 ≤ 200 ms from speech onset to silence |
| NFR-03 | Availability | Proposed 99.9% monthly successful session SLO |
| NFR-04 | Concurrency and scaling | Sustain 100 simultaneous active sessions |
| NFR-05 | Privacy and isolation | TLS, RBAC, scoped credentials, retention and tenant boundaries |
| NFR-06 | Fault tolerance | Recover provider and worker failures consistently |
