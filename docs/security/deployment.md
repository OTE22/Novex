# Deployment boundaries

Run the network-facing API behind TLS. A bearer credential identifies an owner. The optional viewer token permits read access to the local owner's session history and downloads. Treat a viewer credential as access to that owner's conversation data. A public deployment needs an ingress request-size limit (at least 12 MiB for chat messages, which may carry images) and service-specific rate limits for audio and webhooks.

Keep each MCP endpoint and its authorization environment variable under operator control. Grant read access only to operations the operator has verified as read-only. A tool's destructive hint elevates its approval requirement. Signed messaging and telephony callbacks must also match an explicitly configured sender or call. A model reply or a spoken turn cannot approve a write. The only spoken approval is the phone approval screen's, where the page matches fixed words, reads the action back and sends the person's decision only after a spoken "yes", bound to the shown revision. Approval notifications go only to the browser vendors' push services and carry no content; keep the VAPID key (`push/vapid.pem` in the data folder) with the session database.

Deploy the sandbox MCP service under a separate OS identity on a worker host. Bind its loopback service behind an authenticated TLS proxy before allowing remote access. Docker or Podman access belongs on the worker. Modal credentials belong to the worker process. The guest receives no host mount, service credentials or network grant from these adapters.

The session database, evaluation datasets, backups and returned artifacts can contain personal data. Restrict filesystem and database access, configure retention and exercise restoration in staging. Opik receives operational metadata and evaluation scores. These payloads can still identify sessions and tool names.

[Security reporting](../../SECURITY.md) · [Operational configuration](../runbooks/operations.md)
