# Delivery roadmap

## Repository layout

```text
docs/                       requirements, architecture, ADRs, contracts, diagrams
src/voice_agent/
  domain/                   entities, value objects, events, state transitions
  application/
    ports/                  provider, transport, storage, bus, dispatch, sandbox
    voice/                  streaming, turn and interruption management
    harness/                steering, context, compaction, tools, skills, subagents
    use_cases/              session, turn, approval and cancellation operations
  infrastructure/
    audio/ webrtc/ stt/ llm/ tts/ realtime/
    persistence/ workers/ sandbox/ mcp/ telephony/ observability/
  presentation/             api, websocket, cli (including TUI), webhooks
  bootstrap.py              composition root
  config.py main.py         validated configuration and entry point
frontend/                   web voice client and operator dashboard
skills/                     versioned skill definitions
tests/                      unit, contract, integration, audio, interruption,
                            security, load and end-to-end suites
evals/                      speech, conversation, tool accuracy, latency, replay, regression
deploy/ scripts/            deployment and operations
.github/workflows/          continuous integration and release gates
pyproject.toml uv.lock      Python project and dependency lock
Dockerfile compose.yaml     service images and local stack
Makefile .env.example       reproducible commands and configuration template
README.md AGENTS.md SECURITY.md
```

## Original implementation phases

The [traceability matrix](traceability.md) and [verification record](runbooks/operations.md) describe the current implementation and release evidence.


1. Review requirements, domain model, UML, contracts, decisions, traceability and repository structure. Record reviewer decisions before building the foundation.
2. Introduce project configuration, CI, composition root and domain types. Implement headless CLI/API scheduling, steering, approvals, persistence, message bus and event replay. Verify against a standalone test MCP server, then an explicitly provisioned external connector.
3. Add browser media, provider adapters, endpointing, streaming and barge-in. Test Arabic and English fixtures and cancellation under slow tools.
4. Introduce persistent memory and compaction, skill loading, MCP, TUI, authenticated webhooks and account-linked Telegram and WhatsApp connectors. Verify cross-channel corrections and approvals.
5. Add bounded subagents, parallel remote dispatch and sandbox adapters. Run an artifact-producing analysis locally and remotely, terminate explicitly, recover lost leases and verify cleanup.
6. Build the control center, Opik integration, replay and evaluation reports against genuine events. Reject duplicate effects during replay.
7. Finish security, accessibility of approvals, load and quality gates. Stage deployment, restore backups, roll back a release and rehearse worker/provider outages. Observe monthly availability after release.

For each slice write the failing contract test, implement one class at a time with a responsibility docstring, integrate through the normal user entry point, and update the matrix with actual evidence.

## Evaluation and release evidence

Run deterministic contract, recovery and replay regressions on pull requests. Run opt-in live-provider comparisons nightly and before provider changes. Record fixture consent and version, prompts, model IDs, configuration, region, concurrency, timing method and uncertainty. Report WER/CER, false starts and missed endpoints, relevance and coherence, tool and argument correctness, objective completion, latency p50/p95 and cost per conversation minute. Score English, Levantine Arabic, MSA and mixed-language turns independently. Use reviewed human labels for conversation quality. Freeze baseline thresholds after the first reviewed corpus run. Treat unauthorized actions and duplicate bookings as hard failures.

Exercise the 100-session load target with concurrent worker jobs and reconnects. Monitor dropped frames, queue growth, redeliveries, worker lease expiry, cleanup failures and trace-export loss. Use client-side timestamps or calibrated audio loopback for perceptual latency. Define monthly availability as successful valid session probes divided by attempted valid probes, with probes exercising session creation and a simple spoken exchange. Production targets require deployment evidence.

## Open review items

Confirm initial calendar credentials and provider, consented speech corpus, hosted provider regions, retention periods and deployment recovery objectives before their respective integration gates. Hosted adapter costs, dialect performance, sandbox policy parity and realistic client latency remain unmeasured.
