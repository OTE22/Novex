# Session feedback and reviewed learning

In an interactive terminal, use `/end` to finish a conversation or `/exit` to leave it available for later. Novex offers a short rating if there is an unrated completed local turn. Press Enter to skip. In the dashboard, use the feedback card below the latest answer. The card is absent during playback of recorded events. A fresh turn can be rated even if you rated an older one.

## Example

Suppose Novex edited a file and did not check its work. After the turn finishes, run the following commands one at a time.

```text
/reflect
/rate bad verify
/improvements
```

The draft recommends checking changes and reporting any unverified work. Read the guidance and copy the ID printed beside it. Each following command is a separate decision. Replace `ID` with that value.

| Command | Effect |
|---|---|
| `/learn test ID` | Authorize a local Docker run of the fixed matching checks. The image must already exist as `python:3.12-slim`. No image is downloaded. |
| `/learn approve ID` | Activate the displayed, tested version for matching requests in the same scope. |
| `/learn reject ID` | Discard a draft or tested lesson before publication. |
| `/rollback ID` | Retire the active version and stop adding it to later model requests. This leaves files and previous answers unchanged. |

Open `/improvements` again after a revision change or a switch to another client. A stale review cannot publish a lesson. The web card exposes the same actions. Neither auto mode nor a good rating approves a lesson.

## Commands

| Command | Description |
|---|---|
| `/rate` | Open the terminal survey. A rating can also be submitted directly in either client. |
| `/rate good`, `/rate fine`, `/rate bad`, `/rate skip` | Record satisfaction through the latest completed turn or dismiss the survey. A skip creates no score. |
| `/rate bad tools Used the wrong search tool` | Supply an optional reason and explanation. The service keeps the category and discards the wording. |
| `/diagnostics report.json` | Save a terminal-only diagnostics report to a new file. |
| `/reflect` | Inspect observed tool calls, error indicators, edits, verification, model duration and token counts for the latest turn. |
| `/learn verify` | Draft a specific lesson without a rating. Use `/learn` alone to infer a category from an observed failure or edit. |
| `/learning` | Inspect recent history and counts across the latest 50 ratings in this scope. |
| `/improvements` | Inspect pending, tested and active versions and the next available actions. |
| `/regressions` | Group fine and bad ratings by reason. Two occurrences in the latest 50 ratings flag a recurring issue. |
| `/case save [--uses TOOL] [--avoids TOOL] [--contains TEXT] [--excludes TEXT]` | Save the latest request as a test case with these checks, plus a copy of the files it touched. `/case` lists cases and `/case remove ID` deletes one. `novex cases run` replays them. See the [reference](reference.md#turn-bad-answers-into-tests-case). |

Available lesson categories are `accuracy`, `tools`, `execution`, `instructions`, `speed`, `tokens`, `permissions` and `verify`. An unclassified rating may remain `other`. Novex can suggest verification after unverified edits or an execution check after a failed tool. This is a suggestion from observed signals. The user decides whether it diagnoses the issue correctly.

## Boundaries

- The existing authenticated `POST /sessions/{sid}/turns` endpoint accepts typed commands with a command ID and the displayed revision. The result is in `learning_result`. Commands leave the conversation history, pending tools and previous assistant answer intact. They cannot interrupt an executing action or approve a pending tool. Only an idle local operator outside plan and read-only modes can test and publish.
- Ratings and lessons are scoped by owner and the selected file or folder. Sessions without a selection share that owner's personal scope. Switching the selection invalidates the pending survey. Linked messaging and public clients cannot execute these management commands. Learning events do not replay the last answer to messaging channels.
- A rating can create a draft from a fixed catalogue. An optional explanation is matched against local keywords. The database retains the score, category, counters, a request digest for retry checks and the review state. Feedback text is excluded from the conversation, guidance, test code and Opik export. Existing storage of normal chat messages is unchanged. When configured, Opik receives rating metadata and a link to the turn trace.
- The test runs without network or checkout mounts. It evaluates positive, negative, unrelated and length checks and, when available, one matched term from the fixed vocabulary. Checks measure selection behavior. They cannot establish that a provider will follow the advice or improve answer quality.
- At most two matching approved instructions are added per local model request. Changed catalogue entries require review again. A lesson cannot edit executable code, grant permissions, alter a model's weights, rewrite a wiki page or change a skill file. Durable facts and corrections still go through [knowledge review](knowledge.md).
- A saved test case is different from a lesson: it keeps the request text and copies of up to 20 files from the shared folder (never names that usually hold secrets) in the owner's database, because replaying the request needs them. It is created only by `/case save`, stays until `/case remove`, survives session deletion, and is never exported. Rating wording is still discarded.
- Session deletion or expiry removes its ratings and unpublished drafts. Approved guidance persists separately without the source session ID. Use `/rollback ID` to retire it. Session deletion does not erase telemetry already delivered to an external service.

## Verification

Run `uv run --frozen pytest -q tests/integration/test_learning.py`. Set `HARNESS_TEST_DOCKER=1` with the image installed and `HARNESS_TEST_OPIK=1` with the local Opik API on port 5173 for live checks. The [browser test](../tests/e2e/test_browser.py) requires `HARNESS_TEST_CHROME`. The [deployment test](../tests/contract/test_deployment.py) uses disposable PostgreSQL and Redis. See [traceability](traceability.md) for the actual run results.
