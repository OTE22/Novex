# Repository conventions

Keep domain-specific services behind external tools. Add provider-neutral contracts only when a runtime path uses them. Document each class's responsibility in its docstring and in the class contracts.

A normal interaction enters through the same harness from every presentation adapter. Preserve command idempotency, session ownership checks, revision-bound approvals, and the separation of playback interruption from external effects.

Run `uv run --frozen pytest -q` and the offline evaluation runner after changing agent behavior. Use the full verification script for changes to the browser, storage or sandbox implementation. Update the traceability matrix with verified behavior and explicitly identify tests needing real services.
