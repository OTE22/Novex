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

## Deferred phases (TODO)

The production plan of 13 December 2026 has seven phases. Phases 1, 3, 4 and 5 are implemented for a single workspace and verified locally (see [traceability](traceability.md#production-plan-phases-1-3-4-and-5)). The following phases are deferred by decision until their prerequisites exist.

| Phase | Deferred work | Prerequisites before starting |
|---|---|---|
| 2 · Multi-user foundation | OIDC sign-in, organizations and roles, encrypted provider-credential vault, per-organization budgets, a guidance canary across users, tenant isolation across shared storage. | Choose an OIDC issuer. Decide the tenancy model: one database per workspace, which `regional.py` already enforces, or shared storage with row-level isolation. The existing [regional service](../src/voice_agent/regional.py) validates signed device tokens for one workspace and is the starting point. |
| 6 · Multi-region deployment | Regional PostgreSQL, Redis, Opik and sandboxes, global routing, Terraform or OpenTofu, backup and failover drills, progressive delivery. | Choose a cloud and regions. Set retention, recovery point and recovery time objectives. Get a budget for duplicated regional infrastructure. One authoritative region per workspace stays the rule. |
| 7 · Novex models | Permissioned training datasets, fine-tuning (SFT, DPO), distillation where licensed, a model registry and release gates. | A licensed base model, GPU compute, a consented and deduplicated dataset with a held-out split that development cannot read, and a recurring limitation that harness, prompt or routing changes have not fixed. [evaluate-candidate.py](../scripts/evaluate-candidate.py) is the gate a trained model must pass. |
| Also deferred | Live Modal verification, live Telegram and WhatsApp delivery, WebRTC beyond 32 peers per service, device-targeted remote execution, MCP servers configured in an ACP editor, and the editor's own file and terminal access over ACP. | A Modal account, platform credentials, a media capacity plan, and the Phase 2 device identity. |
