# Novex - CREATED BY OTE22-ALIABBASS

**A coding and voice agent you can trust with your real computer.** Novex reads your project, proposes edits and commands, and waits for you before it changes anything. You can work with it from the terminal, the browser, your phone, your editor or a chat app. All of them show the same session.

<p align="center">
  <img src="docs/images/terminal-hero.png" alt="The Novex terminal: a welcome card, a thinking block, read and search tool cards, two parallel helpers and an approval card for an edit" width="820">
</p>

This README is a **guided build**. It starts with the smallest possible agent, a single model call. It then adds one idea at a time until you have all of Novex: tools, a durable journal, approvals bound to revisions, a service with many clients, helpers, sandboxes and evaluations. Each step says:

- **the principle:** the problem and the idea that solves it;
- **how Novex does it:** the real file and function;
- **try it:** a command or a few lines of Python you can run.

Every command, setting and integration is documented in the **[reference](docs/reference.md)**. Nothing that used to be in this README was removed; it moved there.

---

## Contents

1. [Quick start](#quick-start)
2. [The map: six layers](#the-map-six-layers)
3. [Layer 1 · A model call](#layer-1--a-model-call)
4. [Layer 2 · Tools and the loop](#layer-2--tools-and-the-loop)
5. [Layer 3 · The journal](#layer-3--the-journal)
6. [Layer 4 · Approvals, modes, rules and hooks](#layer-4--approvals-modes-rules-and-hooks)
7. [Layer 5 · The service and its clients](#layer-5--the-service-and-its-clients)
8. [Layer 6 · Making it smart and durable](#layer-6--making-it-smart-and-durable)
9. [Build from source and run the checks](#build-from-source-and-run-the-checks)
10. [Map of the code](#map-of-the-code)
11. [Where to go next](#where-to-go-next)

---

## Quick start

Install Novex once and use it in any folder. The installer adds [uv](https://docs.astral.sh/uv/) if it is missing. It then installs Novex and [NVIDIA SkillSpector](https://github.com/NVIDIA/skillspector), and runs `novex init`.

```powershell
# Windows
irm https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.ps1 | iex
```

```sh
# macOS or Linux
curl -LsSf https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.sh | sh
```

`novex init` creates your Novex home, `~/.novex`, with a random service token in `~/.novex/.env`. Paste your model provider's API key into that file. Then open any project folder:

```powershell
cd C:\code\my-app
novex            # chat in the terminal
novex web        # open the web workspace, already signed in
novex web --qr   # show a QR code to open it on your phone
```

The first command starts one background service on `127.0.0.1:8765`, and that service serves every folder. Each chat works on the folder it was started in. To look around before you connect a model, run `novex tui --demo`. It plays a scripted coding task with no service, model or network.

> Other install methods (uv, npx, pipx), per-project installs and migrating an old checkout are in the reference: [Install](docs/reference.md#install).

---

## The map: six layers

<p align="center"><img src="docs/images/build-path.svg" alt="Six layers: model call, tools and loop, journal, approvals, service, smarter features" width="100%"></p>

Most "agent" demos stop at layer 2: a loop that calls a model and runs whatever tool it asks for. That is enough for a toy. It is not enough for a program that edits your files and runs commands on your machine. Each later layer answers a question a toy leaves open:

| Layer | Question it answers |
|---|---|
| 1 · Model call | How do we talk to any model the same way? |
| 2 · Tools + loop | How does the model act, see the result and continue? |
| 3 · Journal | What happens when the process crashes, a client reconnects or a request is retried? |
| 4 · Approvals | How do we let a person decide, without the decision going stale? |
| 5 · Service | How do the terminal, browser, phone and editor all see the same session? |
| 6 · Smarter | How does it stay useful on long tasks, big projects and future versions? |

The whole system looks like this once all six layers are in place. You will build up to it.

<p align="center"><img src="docs/images/architecture.svg" alt="Clients send commands to a FastAPI service, which calls the AgentHarness. The harness writes snapshots to the session store; a worker advances one step at a time; the model and tools live outside." width="100%"></p>

---

## Layer 1 · A model call

**The principle.** A language model is a function: *messages in → a reply out*. The reply is either text for the person or a request to call a tool. If the rest of the program depends only on that shape, any provider can be plugged in. That includes OpenRouter, OpenAI-compatible APIs, a local Ollama, or a fake model in a test.

**How Novex does it.** The whole contract is one method, in [`application/ports/llm_provider.py`](src/voice_agent/application/ports/llm_provider.py):

```python
class LanguageModel(Protocol):
    """Produces an assistant reply or one structured tool request per step."""
    def respond(self, messages: list[dict], tools: dict[str, Tool], on_text=None) -> dict: ...
```

A reply is `{"content": "…"}` or `{"tool_calls": [{"id", "function": {"name", "arguments"}}]}`, in the OpenAI chat format that most providers speak. These classes implement the method:

| Class | Where | What it adds |
|---|---|---|
| `ChatModel` | [`infrastructure/llm/chat.py`](src/voice_agent/infrastructure/llm/chat.py) | Streaming, reasoning text, usage and cost, rate-limit waits |
| `FallbackModel` | same file | A chain of models. A provider that fails or has no key is skipped, and the answering model is named in the UI. |
| `ReplayModel` | [`infrastructure/llm/cassette.py`](src/voice_agent/infrastructure/llm/cassette.py) | Replays recorded replies, so evaluations need no network |

`on_text` is how the reply streams: the provider calls it with each piece of text, and the terminal and browser show it live.

**Try it.** This is the smallest possible model, and it is the one the guided example uses. It answers with a tool call first, then with text:

```python
class ScriptedModel:
    def __init__(self, *calls):
        self.calls = list(calls)

    def respond(self, messages, tools, on_text=None):
        if not self.calls:
            return {"content": "Finished."}
        name, arguments = self.calls.pop(0)
        return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
```

With a real key, `novex` then `/models` opens a picker for every configured provider. See [Choose a hosted model](docs/reference.md#choose-a-hosted-model) and [Run local models](docs/reference.md#run-local-models-with-ollama-vllm-or-sglang).

---

## Layer 2 · Tools and the loop

**The principle.** A tool is a name, a description and a JSON Schema for its arguments. The model sees the list and asks for one; the program runs it and gives the result back as a new message; the model is called again. This repeats until the model answers with text. Two details make this safe:

- Each tool carries a **policy**. `read` tools can run at once. `confirm` tools change something, so a person must agree first.
- Each tool carries a **boundary** and an **identity**: where it runs and exactly which server it is. A tool with the same name on another server is a different tool.

**How Novex does it.** [`application/harness/tool_registry.py`](src/voice_agent/application/harness/tool_registry.py):

```python
@dataclass(frozen=True)
class Tool:
    """Binds an advertised schema to the operator's policy and external destination."""
    name: str
    description: str
    schema: dict
    policy: str            # "read" or "confirm"
    identity: str          # which server or folder, so a look-alike cannot pass as this tool
    boundary: str = "external"   # checkout, sandbox, network, ...

class ToolRegistry(Protocol):
    def discover(self) -> dict[str, Tool]: ...
    def invoke(self, tool: Tool, arguments: dict) -> Any: ...
```

Tools come from several places, and they all look the same to the loop:

| Source | Tools | Code |
|---|---|---|
| Your shared folder | `repo__ls`, `repo__read`, `repo__edit`, `repo__write`, `repo__shell`, `repo__verify` | [`infrastructure/chat_files.py`](src/voice_agent/infrastructure/chat_files.py) |
| MCP servers you add | anything they advertise, for example `calendar__list_events` | [`infrastructure/mcp/registry.py`](src/voice_agent/infrastructure/mcp/registry.py) |
| The sandbox worker | `worker__bash`, `worker__read`, `worker__write`, … in a container | [`infrastructure/sandbox`](src/voice_agent/infrastructure/sandbox) |
| Novex itself | `skill__load`, `wiki__*`, `delegate_research` | [`application/harness`](src/voice_agent/application/harness) |

The loop is **not** a `while` loop around the model. It is one step at a time, `AgentHarness.dispatch_one()` in [`agent_loop.py`](src/voice_agent/application/harness/agent_loop.py). Each step is either one model call or one approved tool call, and its result is saved before the next step starts. Splitting the work this way makes layers 3 to 5 possible: a crash, a restart, a person's decision or another client can come between any two steps. With many tools, only the 24 most relevant to the request are shown to the model (`shortlist` in [`retrieval.py`](src/voice_agent/application/harness/retrieval.py)). A turn stops after 64 tool calls.

<p align="center"><img src="docs/images/dispatch-one.svg" alt="One worker step: claim, discover tools, then plan a queued session or execute an approved call, then save with advance" width="100%"></p>

**Try it.** The guided example builds the real harness with a profile that shares a folder, then lists the tools it gets:

```powershell
uv run --frozen python examples/first_principles.py
```

```text
== Step 2: build the harness and share a folder ================
  tool repo__edit           policy=confirm  boundary=checkout
  tool repo__ls             policy=read     boundary=checkout
  tool repo__read           policy=read     boundary=checkout
  tool repo__shell          policy=confirm  boundary=checkout
  tool repo__write          policy=confirm  boundary=checkout
  ...
== Step 3: one turn, one step at a time ========================
  step -> approved   sequence 4  revision 3
  step -> queued     sequence 6  revision 3
  step -> done       sequence 7  revision 3
```

The output is from a real run. The read was approved on its own because its policy is `read`. Three calls to `dispatch_one()` made one model call that asked for `repo__read`, one tool run, and one model call that answered.

---

## Layer 3 · The journal

**The principle.** An agent that keeps its state in memory loses everything when it crashes. Worse, it cannot tell whether the command it was running *had already happened*. Novex keeps every session as a sequence of **whole snapshots** in a database. Every change is a **command** that commits in one transaction. Three numbers make this work:

- **`sequence`** goes up by one on every committed step. A worker that read sequence 6 writes only if the session is still at 6, so two workers can never both advance a session.
- **`revision`** goes up when what a person sees changes. Every command from a person must name the revision it was based on (see layer 4).
- **`command_id`** is chosen by the client for each command. The answer is saved under that ID as a **receipt**, so a retried request gets the saved answer instead of running twice.

<p align="center"><img src="docs/images/journal.svg" alt="A command with a command_id and revision enters one database transaction that checks the receipt, checks the revision, writes the new snapshot to sessions and events, and saves the receipt." width="100%"></p>

**How Novex does it.** [`infrastructure/persistence/sessions.py`](src/voice_agent/infrastructure/persistence/sessions.py), `SessionStore`:

- `command(owner, sid, key, request, transition)` is the only way a person changes a session. It looks up the receipt for `key`, runs `transition(state)`, and saves the snapshot to `sessions` (the latest) and `events` (the history). It then writes the receipt, all in one transaction. Reusing a key for a different request raises `Conflict`.
- `advance(owner, state, expected_sequence, kind)` is how the worker saves a step. It writes only if the sequence is still `expected_sequence`.
- `recover()` runs at startup. A step cut off while `executing` is handled by what it was. A **read** is safe to repeat, so it is retried. An **action** might already have happened, so it becomes `uncertain`, and a person checks it and runs `/reconcile`. Novex never runs it again on a guess.

The same code runs on SQLite (the default, under `~/.novex/data/`) and PostgreSQL (`VOICE_AGENT_DATABASE_URL`). Database changes are numbered migrations in [`persistence/migrations.py`](src/voice_agent/infrastructure/persistence/migrations.py).

**Try it.** Steps 4 and 5 of the example print the real journal and retry a command:

```text
== Step 4: the journal holds every snapshot ====================
  seq  1  started              status=ready              revision=0
  seq  2  repository_selected  status=done               revision=1
  seq  3  turn_submitted       status=queued             revision=2
  seq  4  tool_requested       status=approved           revision=3
  seq  5  tool_started         status=executing          revision=3
  seq  6  tool_completed       status=queued             revision=3
  seq  7  answered             status=done               revision=3

== Step 5: a retried command is answered from its receipt ======
  same command_id, same request -> saved answer, status queued | new journal rows: 0
  same command_id, different request -> Command ID reused for a different request.
```

The retry returned `queued`, the state *at the time of the original command*, and wrote nothing new. A client that lost its connection after sending a turn can always resend it safely.

---

## Layer 4 · Approvals, modes, rules and hooks

**The principle.** Once a tool can change files or run commands, a person must stay in control. Three problems come up, and Novex has an answer for each:

1. **A stale decision.** You approve "edit app.py", but while you were reading, the model was steered and proposed something else. The approval must apply to *the exact proposal you saw*. Novex ties each decision to the **revision**; if the session moved on, the decision is refused with `409 Session changed`.
2. **A changed world.** You approve an edit, but someone changed the file before it ran. Novex freezes the proposal with the **file version**. If the file is different at dispatch, the edit is refused and you review it again.
3. **Too many prompts.** Approving every read is tiring. **Modes** grant whole kinds of action. **Rules** and **hooks** grant or forbid specific calls.

The session moves through these states. Every arrow is one committed snapshot:

<p align="center"><img src="docs/images/agent-loop.svg" alt="States: ready, queued, awaiting_approval, approved, executing, done, plus failed, uncertain, cancelled and ended" width="100%"></p>

One approved edit, end to end. The sequence and revision numbers come from the real run in the example:

<p align="center"><img src="docs/images/approval-sequence.svg" alt="Sequence: the client sends a turn, the worker asks the model, the model proposes repo__edit, the session waits at revision 5, the client approves revision 5, the worker checks the file and runs the edit, the model is called again" width="100%"></p>

**How Novex does it.**

- [`permission_gate.py`](src/voice_agent/application/harness/permission_gate.py), `check_revision`, runs inside every command's transaction.
- [`use_cases/approve_action.py`](src/voice_agent/application/use_cases/approve_action.py), `decide_action`, has four decisions:
  - **approve**;
  - **skip:** only this action is declined, the model is told, and the rest continues;
  - **cancel:** the whole request stops;
  - **reconcile:** for an `uncertain` outcome.
- [`permission_modes.py`](src/voice_agent/application/harness/permission_modes.py) has the four modes:

  | Mode | Runs without asking |
  |---|---|
  | `manual` (default) | reads |
  | `accept-edits` | reads and file edits in the shared folder |
  | `plan` | reads only; nothing that changes state is even offered |
  | `auto` | reads, edits and a few safe commands; Python, Bash and remote actions still ask |

- [`permission_rules.py`](src/voice_agent/application/harness/permission_rules.py) and [`hooks.py`](src/voice_agent/application/harness/hooks.py) hold rules like `repo__shell(git push*)` and hook programs that receive each call as JSON.

Every proposed call is reviewed in one fixed order. The first stage that decides wins:

<p align="center"><img src="docs/images/permission-pipeline.svg" alt="Hooks, deny rules, ask rules, the mode, allow rules, then a person" width="100%"></p>

Rules come from layered settings. A higher layer wins for values, and rules from every layer add up, so a profile cannot remove an administrator's deny:

<p align="center"><img src="docs/images/settings-layers.svg" alt="User settings, then the profile, then managed settings; a project's .novex/settings.json adds deny and ask rules, and allow rules only after novex trust" width="100%"></p>

The approval card is the same everywhere. It shows the exact diff, where the action runs, and the choices: yes; yes, and switch to the mode that allows this from now on; skip; or no.

<p align="center">
  <img src="docs/images/approval.png" alt="The web workspace showing an approval card for an edit to app.py with a red and green diff" width="62%">
  &nbsp;
  <img src="docs/images/phone-approval.png" alt="The same approval on a phone, with large buttons and an answer-by-voice option" width="24%">
</p>

**Try it.** Steps 6 and 7 of the example approve an old revision (refused), then the current one (runs), and then show a deny rule at work:

```text
== Step 6: an edit waits for a person, at a revision ===========
  status awaiting_approval | tool repo__edit | revision 5
  approve an older revision -> Session changed. Review the current revision.
  seq  9  tool_requested       status=awaiting_approval  revision=5
  seq 10  approved             status=approved           revision=5
  seq 11  tool_started         status=executing          revision=5
  seq 12  tool_completed       status=queued             revision=5
  seq 13  answered             status=done               revision=5
  app.py now holds: value = 'new'

== Step 7: a deny rule refuses a call in every mode ============
  blocked_by: repo__shell(git push*)
```

From your shell, ask Novex how it would treat a call without running anything:

```powershell
novex rules check repo__shell '{"command": "git push origin main"}' --mode auto
novex config        # every setting, its value and the file it came from
```

In the terminal, **Shift+Tab** cycles the mode. Details: [Permission modes](docs/reference.md#permission-modes) · [Rules, hooks and settings layers](docs/reference.md#permission-rules-hooks-and-settings-layers).

---

## Layer 5 · The service and its clients

**The principle.** So far everything runs in one Python process. To use the same session from a terminal, a browser and a phone, the harness has to live in a **service**. Clients must not call the model or the tools themselves. They only send commands and read the journal. Two rules keep this simple:

- **One entry point.** Every client, including webhooks and voice, enters through the same `AgentHarness` methods (`submit`, `decide`, `manage`, …). An approval from your phone is exactly the same command as one from the terminal.
- **One writer per step.** A **worker** claims the next `queued` or `approved` session and runs `dispatch_one()`. With several workers, each claim is a lease that expires, so a dead worker's step is recovered and not run twice.

**How Novex does it.**

| Piece | Code | Notes |
|---|---|---|
| Composition | [`bootstrap.py`](src/voice_agent/bootstrap.py) | `build_harness(data_dir, profile)` wires the store, registry, model, skills, rules and hooks. It is the one place where infrastructure is chosen. |
| HTTP API | [`presentation/api`](src/voice_agent/presentation/api) | FastAPI. `POST /sessions/{id}/turns`, `/decisions`, `/manage`, event pages, and the `/live` server-sent stream |
| Worker | [`infrastructure/workers/dispatch.py`](src/voice_agent/infrastructure/workers/dispatch.py) | Up to 4 steps at once, each in a thread. A step that crashes 3 times in a row is ended as `failed`, and the log says where. |
| Wakeups | Redis, optional | When a step commits, connected streams wake at once instead of polling |
| Protocol | [`presentation/protocol`](src/voice_agent/presentation/protocol) | Versioned JSON-RPC on the `/protocol` WebSocket and on stdio (`novex app-server`) |

The protocol is how rich clients talk to Novex. A **thread** is a session, a **turn** is one request and everything it causes, and an **item** is a message, a tool call or a summary. The client sends requests, and the server pushes notifications as the journal changes. A write carries the same `requestKey` (the command ID) and `revision` as over HTTP:

<p align="center"><img src="docs/images/protocol.svg" alt="initialize, thread/start, thread/subscribe, turn/start; then item/started, item/delta, approval/requested; approval/respond; item/completed and turn/completed" width="100%"></p>

The clients are all thin. They are views of the same journal:

| Client | How it connects | Code |
|---|---|---|
| Terminal (`novex`) | HTTP for commands; a protocol feed wakes it when something changes | [`presentation/cli`](src/voice_agent/presentation/cli) |
| Web workspace (`novex web`) | HTTP plus the `/live` stream. Sign in once with a 30-day cookie. | [`presentation/web`](src/voice_agent/presentation/web), [`frontend/dashboard`](frontend/dashboard) |
| Editors (Zed, JetBrains, Neovim) | `novex acp` translates the Agent Client Protocol to `/protocol` | [`presentation/acp`](src/voice_agent/presentation/acp) |
| WhatsApp, Telegram, phone | Signed webhooks → the same harness | [`presentation/webhooks`](src/voice_agent/presentation/webhooks) |
| Voice | Speech-to-text → an ordinary turn → speech. Interrupting playback never cancels an external action. | [`application/voice`](src/voice_agent/application/voice) |

<p align="center"><img src="docs/images/acp-bridge.svg" alt="The editor speaks ACP over stdio to novex acp, which speaks the Novex protocol to the service" width="100%"></p>

<p align="center">
  <img src="docs/images/thinking.png" alt="The web workspace while the model thinks, with a working line, token count and context bar" width="49%">
  <img src="docs/images/done.png" alt="The web workspace after the edit was approved and applied, with tool cards and the final answer" width="49%">
</p>

**Try it.**

```powershell
novex web            # the workspace in your browser, already signed in
novex                # the terminal; type / to see every command
novex list           # sessions; then: novex resume SESSION_ID in another terminal
novex protocol schema --out schema   # JSON Schema of every protocol message
```

Open the same session in the terminal and the browser, approve from one, and watch the other update. Details: [Web chat](docs/reference.md#web-chat) · [Terminal commands](docs/reference.md#interactive-terminal-commands) · [Editors](docs/reference.md#use-novex-in-your-editor-zed-jetbrains-neovim) · [WhatsApp](docs/reference.md#connect-whatsapp) · [Runtime](docs/reference.md#runtime).

---

## Layer 6 · Making it smart and durable

The first five layers make Novex *safe*. This layer makes it *good at long, real work*. Each feature is small, and each one reuses the layers below: it is a tool, a command or a part of the prompt.

### Context: what the model sees

**The principle.** A model can only read so much. Novex measures how full the context is, from the provider's token count or the characters sent. At **85%**, it has the model summarize the earlier conversation, keeping the request in progress whole. The full transcript stays in the journal.

**How Novex does it.**
- [`prompt_assembly.py`](src/voice_agent/application/harness/prompt_assembly.py) builds each call's messages.
- [`compaction.py`](src/voice_agent/application/harness/compaction.py) shortens history: the oldest tool results first, while keeping each call next to its result.
- [`handoff.py`](src/voice_agent/application/harness/handoff.py) implements `/reset`. On a long task it starts a clean context from a handoff note: the goal, the files changed, the last check and a progress summary.

| Memory | Where | Reaches the model |
|---|---|---|
| The conversation | the journal | recent exchanges within the budget |
| Compacted history | a summary in the session, mirrored to `~/.novex/sessions/<id>.md` | in place of the old messages |
| Project instructions | `AGENTS.md`, `NOVEX.md`, `CLAUDE.md` in the shared folder | re-read before **every** call, so they survive compaction |
| Saved preferences | up to 16 per user, `/memory` | every prompt |

**Try it:** `/cost` or `/context` in the terminal, `/compact`, `/reset`, `/memory`. Details: [Memory](docs/reference.md#session-memory-and-project-instructions) · [Tokens and the context bar](docs/reference.md#thinking-token-use-and-the-context-bar).

### Skills and project knowledge

**The principle.** Instructions for a special task, such as reviewing SQL or testing in a browser, should not take up space in every prompt. A **skill** is a folder with a `SKILL.md`. Only its one-line description is listed, and the model loads the rest with `skill__load` when it needs it. A skill from the internet is untrusted code and text, so `novex skills add` scans it with SkillSpector before it is installed.

**How Novex does it:** [`skill_manager.py`](src/voice_agent/application/harness/skill_manager.py). Skills come from `~/.novex/skills` for every project and from `.novex/skills/` in a project, where a project skill wins. A private project wiki holds reviewed notes with citations ([Project knowledge](docs/knowledge.md)).

**Try it:** `/skills`, `novex skills add PATH`. Details: [Skills](docs/reference.md#skills).

### Parallel helpers

**The principle.** Some questions split into independent parts: "how do tests build requests?", "is a limiter already configured?". Helpers answer them **in parallel**, each with read-only tools, a budget of reads, time and tokens, and a briefing from the project's `AGENTS.md`. They can post to a shared findings board. They can also *propose* edits, which then wait for your approval like any other edit. Delegation itself is a read, so it runs in every mode.

<p align="center"><img src="docs/images/delegation.svg" alt="The main agent calls delegate_research; helpers run in parallel with read-only tools, share findings, propose edits that wait for approval, and their answers share the result fairly" width="100%"></p>

**How Novex does it:** [`subagent_manager.py`](src/voice_agent/application/harness/subagent_manager.py).
- Helpers run on their own threads. One that fails reports its error, and the others still answer.
- `fit_results` shares the 12,000-character result fairly. A long answer cannot push the others out, and a cut answer says that it was cut.
- Budgets count every helper call.

<p align="center"><img src="docs/images/web-helpers.png" alt="The web workspace showing a task step with two helpers that both answered, with their reads, tokens and time" width="80%"></p>

**Try it:** add `"delegation": true` to `~/.novex/config.json` and ask a question with several independent parts. Details: [Parallel helpers](docs/reference.md#parallel-helpers).

### Checking work: sandbox, `/verify` and `/rewind`

**The principle.** "The tests pass" should be something Novex *ran*, not something it *said*.
- `repo__verify` copies the project into a disposable Docker container, with networking off by default, and runs the configured checks there.
- Every approved edit is checkpointed first, so `/rewind` restores the files from any earlier request, as long as nobody changed them since.
- With `"review_answers": true`, a separate reviewer call checks each final answer once against the tool results. If the answer claims something they don't show, the agent tries again.

**How Novex does it:**
- [`infrastructure/verification.py`](src/voice_agent/infrastructure/verification.py)
- [`infrastructure/checkpoints.py`](src/voice_agent/infrastructure/checkpoints.py)
- [`answer_review.py`](src/voice_agent/application/harness/answer_review.py)
- browser checks through Playwright or Chrome DevTools MCP servers

**Try it:** `/verify`, `/verify http://127.0.0.1:3000`, `/checkpoints`, `/rewind`. Details: [Test changes safely](docs/reference.md#test-changes-safely).

### Getting better without getting worse

**The principle.** Every change to Novex, whether a new model, a prompt, a setting or a lesson, can fix one thing and break another. So Novex turns bad sessions into **test cases** and runs them again after every change. It proposes **lessons**, but none takes effect until a person approves it, and each one can be rolled back.

<p align="center"><img src="docs/images/learning-loop.svg" alt="Rate a bad session, save it as a case, rerun cases after a change, compare pass, broke and fixed, and review proposed lessons" width="100%"></p>

**How Novex does it:**
- [`cases.py`](src/voice_agent/application/harness/cases.py) for `/case`
- [`learning.py`](src/voice_agent/application/harness/learning.py) for `/rate` and `/improvements`
- [`evaluation.py`](src/voice_agent/evaluation.py), the offline runner, compared with [`evals/regression/baseline.json`](evals/regression/baseline.json)

**Try it:**

```text
/rate bad verify
/case save --uses repo__verify --contains "tests pass"
```

```powershell
novex cases run      # replays every saved case with your current model and settings
```

Details: [Turn bad answers into tests](docs/reference.md#turn-bad-answers-into-tests-case) · [Evaluations](docs/reference.md#measure-changes-with-evaluations) · [Learning](docs/learning.md).

### Production details

These come up only when something goes wrong, which is why they matter:

- **Shutdown.** Readiness fails first, then running steps get 20 seconds to finish. Anything still running is recovered at the next start, by the rules in layer 3.
- **Upgrades.** Numbered migrations are recorded in `schema_migrations`. A database from a newer Novex is refused, and `/health/ready` fails while migrations are pending.
- **Tracing.** OpenTelemetry spans follow the GenAI names: `invoke_agent`, `chat` and `execute_tool`. They carry no prompts, arguments or results. Opik export is optional.
- **Access.**
  - One service token for the operator, plus an optional read-only viewer token.
  - A public HTTPS address gets a host allowlist and security headers.
  - A turn that comes in over the internet gets no standing approvals.
- **Budgets.** `"budget": {"session_usd": 2.0}` pauses before the call that would go over it. `/budget raise` allows more.

Details: [Runtime](docs/reference.md#runtime) · [Operations guide](docs/runbooks/operations.md) · [Production readiness](docs/production-readiness.md).

---

## Build from source and run the checks

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). Node.js is needed only if you change the web client.

```powershell
git clone https://github.com/OTE22/Novex.git
cd Novex
uv sync --frozen
uv run --frozen novex init

uv run --frozen python examples/first_principles.py   # the guided example above
uv run --frozen novex tui --demo --fast               # the terminal, scripted
uv run --frozen novex                                 # the real thing
```

Before you send a change, run the same checks as the project:

| Check | Command | When |
|---|---|---|
| Tests | `uv run --frozen pytest -q` | every change |
| Offline evaluation | `make eval`, or `uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --baseline evals/regression/baseline.json` | every change to agent behaviour |
| Full verification | `powershell -File scripts/verify-local.ps1` (PostgreSQL, Redis, Docker, Chrome) | changes to storage, the browser or the sandbox |

To change the web client, run `npm ci` and edit [`frontend/dashboard/src`](frontend/dashboard/src). Then run `npm run build:web`. Project conventions are in [`AGENTS.md`](AGENTS.md), and the evidence for each requirement is in the [traceability matrix](docs/traceability.md).

---

## Map of the code

Novex follows a layered ("clean") architecture. Inner layers never import outer ones, so the harness can be tested with no web server, database server or model.

```text
src/voice_agent/
├── domain/            states, events, entities (VoiceSession, ConversationTurn), ToolResult, Conflict
├── application/
│   ├── ports/         interfaces: LanguageModel, MessageBus, EventBus, Sandbox, STT/TTS, ...
│   ├── use_cases/     one file per command: start, process_turn, approve_action, interrupt, manage, end
│   └── harness/       AgentHarness (agent_loop.py), permissions, hooks, compaction, skills, helpers, cases
├── infrastructure/    SQLite/PostgreSQL store, worker, LLM providers, MCP, chat files, sandbox, tracing
├── presentation/      api (FastAPI), protocol (JSON-RPC), cli (terminal), acp (editors), web, webhooks
├── bootstrap.py       the composition root: build_agent / build_harness
└── evaluation.py      the offline evaluation runner
```

| To understand… | Start reading |
|---|---|
| one step of the agent | `AgentHarness.dispatch_one` in [`agent_loop.py`](src/voice_agent/application/harness/agent_loop.py) |
| how a command commits | `SessionStore.command` and `advance` in [`sessions.py`](src/voice_agent/infrastructure/persistence/sessions.py) |
| an approval | [`approve_action.py`](src/voice_agent/application/use_cases/approve_action.py), [`permission_modes.py`](src/voice_agent/application/harness/permission_modes.py) |
| what the model is sent | [`prompt_assembly.py`](src/voice_agent/application/harness/prompt_assembly.py) |
| the protocol | [`protocol/models.py`](src/voice_agent/presentation/protocol/models.py), [`protocol/handler.py`](src/voice_agent/presentation/protocol/handler.py) |
| every class's responsibility | [class contracts](docs/design/class-contracts/README.md) |

---

## Where to go next

- **[Reference](docs/reference.md):** every command, setting and integration, including models, MCP tools, WhatsApp, web sign-in, your own domain, skills, schedules and sandboxes.
- **[Architecture overview](docs/architecture/overview.md):** runtime connections, session boundary and interfaces, with [UML views](docs/design/uml).
- **[Operations guide](docs/runbooks/operations.md):** deploying, credentials, recovery and verification.
- **[Architecture decisions](docs/adr/decisions.md)** · **[Production readiness](docs/production-readiness.md)** · **[Roadmap](docs/roadmap.md)**
