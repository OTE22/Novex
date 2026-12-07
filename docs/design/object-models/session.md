# A session during an external calendar request

The session journal stores the owner, session ID, ordered history, status and revision. The operator configures the external calendar MCP server and grants individual tools. The connector resolves calendar identities and owns the events.

| When | Session and task | External boundary |
|---|---|---|
| The CLI submits a request | A command receipt makes retries idempotent. The queued turn records the user's words and a new revision. | The worker discovers the operator-approved tools. |
| The model requests an availability lookup | The proposal binds the discovered tool identity, arguments, policy and a unique call ID. | A read can dispatch immediately. |
| The model proposes a meeting | The session waits for approval of that revision. A steering message replaces the proposal. | The connector receives the confirmed arguments once the worker records dispatch. |
| A result arrives | The journal records a matched assistant function call and tool response. All clients can read the same sequence. | An ambiguous write outcome requires reconciliation with the provider. |

Audio frames live only in the media pipeline. A completed utterance becomes a regular turn. The archive keeps the original messages when model context is compacted.
