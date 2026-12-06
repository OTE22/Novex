# Security boundaries

Run the service as a single trusted operator with a dedicated database and separate narrowly scoped credentials per connector. The operator installs skills, configures tool access and chooses hosted model and speech destinations. The optional viewer token permits reading the same operator's session data. TLS belongs at the public ingress. The default server binds to loopback.

An authenticated instruction creates a durable command. The harness validates a proposed tool's JSON arguments, checks the configured read or confirmation policy, and binds any approval to an action revision and tool identity. Unknown external write outcomes need provider reconciliation. Untrusted model and tool text cannot change the configured allowlist. Review operator-supplied read policies against the connector's actual semantics.

The sandbox MCP worker trusts its local host. Run it separately from the control service on infrastructure intended for isolated execution. For a network deployment, authenticate access at a gateway. The Docker guest has no network or host mounts, uses a non-root user, drops capabilities and has CPU, memory, process, output and time limits. The optional Modal worker uses a network-blocked remote sandbox. Keep Docker socket access restricted to the worker.

User messages, returned tool data and artifacts are stored in the session journal or artifact store. Restrict access to the database, backups and configuration. Apply retention at each provider independently. Opik receives execution metadata by default. Browser-native speech recognition may send microphone data to a browser-managed provider. Selecting hosted speech or inference sends the corresponding audio or text to that configured service.

Operational verification, including unresolved live-service and production availability checks, is recorded in [the operations guide](docs/runbooks/operations.md).
