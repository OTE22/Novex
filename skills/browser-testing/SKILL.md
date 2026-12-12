---
name: browser-testing
description: Test, check or verify a web page or app end to end in the browser (Playwright MCP), including /verify URL; report PASS or FAIL per step with a screenshot.
always: true
---
# Browser testing

Use this when asked to test, check or verify a web page or app in the browser, or for `/verify URL`.

Use one browser for the whole test. Drive pages with the `browser__` tools (Playwright). Use `devtools__` tools only when the user asks for performance, Lighthouse or deep network analysis; they run a separate Chrome that does not share pages with `browser__`.

Steps for an end-to-end test:

1. `browser__browser_navigate` to the URL.
2. `browser__browser_snapshot` to read the page. Each element has a reference shown as `[ref=e5]`.
3. Act with that reference as `target`, written as the bare id: `"target": "e5"`. Never write `"ref=e5"`. After a navigation or a big page change, take a new snapshot, because references change.
   - Several fields: `browser__browser_fill_form` with `fields` items `{"name", "type", "target", "value"}`. `type` is `textbox`, `checkbox` (value `true`/`false`), `radio`, `combobox` (value is the option's visible text) or `slider`.
   - One field: `browser__browser_type`. A dropdown: `browser__browser_select_option` with `values`. Buttons and links: `browser__browser_click`.
4. Check the outcome with `browser__browser_wait_for` with the expected `text`, then a new snapshot.
5. Collect evidence: `browser__browser_console_messages` and `browser__browser_network_requests` (look for failed or 4xx/5xx requests). Always finish with `browser__browser_take_screenshot`, so the user sees the final page in the chat.
6. If a step fails, read the error, take a new snapshot and retry once with the corrected reference before reporting.

Do not use `browser__browser_evaluate` to inspect or change the page; it runs your own JavaScript and always needs the user's approval. Prefer snapshots.

Report a table with each step, PASS or FAIL and the evidence (text seen, console errors, failed requests), then an overall PASS or FAIL. A missing `favicon.ico` request is not a failure.
