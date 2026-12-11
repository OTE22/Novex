"""Format committed tool events for live terminal output and read-only replay."""
import json

from voice_agent.application.tool_activity import completed_tool, result_metrics


def describe_call(name, arguments):
    detail = next((arguments[key] for key in ("command", "path", "query", "source")
                   if isinstance(arguments.get(key), str)), None)
    if detail is None and name in {"repo__ls", "repo__read", "worker__ls"}:
        detail = "."
    if detail is None:
        return name
    preview = detail if len(detail) <= 180 else detail[:177] + "..."
    return f"{name} {json.dumps(preview, ensure_ascii=False)}"


def activity_lines(kind, state):
    step = f"Step {state.get('steps', 0)}"
    call = state.get("pending") or {}
    if kind in {"tool_requested", "tool_started", "approved"} and call:
        label = describe_call(call["tool"], call["arguments"])
        if kind == "tool_requested" and state["status"] == "awaiting_approval":
            return [f"{step} · Awaiting approval  {label}",
                    json.dumps(call["arguments"], ensure_ascii=True), "Answer y to approve or n to reject."]
        phase = {"tool_requested": "Queued", "tool_started": "Running", "approved": "Approved"}[kind]
        return [f"{step} · {phase}  {label}"]
    if kind == "tool_rejected":
        fn, result = completed_tool(state)
        error = result.get("error", "") if isinstance(result, dict) else ""
        return [f"{step} · Rejected  {describe_call(fn.get('name', 'tool'), {})}  (asked the model to correct it)",
                "  | " + error[:160]]
    if kind == "tool_completed":
        fn, result = completed_tool(state)
        metrics = result_metrics(result)
        details = []
        if "exit_code" in metrics:
            details.append(f"exit {metrics['exit_code']}")
        if "entries" in metrics:
            details.append(f"{metrics['entries']} entries")
        if "characters_read" in metrics:
            details.append(f"{metrics['characters_read']} characters read")
        duration = state.get("last_step_ms")
        if isinstance(duration, (int, float)):
            details.append(f"{duration / 1000:.2f}s")
        label = describe_call(fn.get("name", "tool"), json.loads(fn.get("arguments", "{}")))
        phase = "Returned an error" if metrics.get("tool_error") or metrics.get("exit_code", 0) != 0 else "Completed"
        lines = [f"{step} · {phase}  {label}" + ("  (" + ", ".join(details) + ")" if details else "")]
        if isinstance(result, dict) and isinstance(result.get("output"), str):
            preview = result["output"][:480].splitlines()
            lines.extend("  | " + line[:160] for line in preview[:3])
        return lines
    if kind in {"failed", "uncertain", "cancelled"}:
        return [f"{kind.capitalize()} · {state['message']}"]
    if kind.startswith("subagent_"):
        return [f"{step} · Subagent {kind.removeprefix('subagent_')}"]
    return []


def replay_steps(request, path, output):
    last = request(path)["sequence"]
    cursor = 0
    found = False
    while cursor < last:
        events = request(f"{path}/events?after={cursor}")
        if not events or events[0]["sequence"] != cursor + 1:
            raise RuntimeError("Incomplete session event history.")
        for event in events:
            if event["sequence"] > last:
                break
            cursor = event["sequence"]
            lines = activity_lines(event["kind"], event["state"])
            if lines:
                output("\n".join(lines))
                found = True
    if not found:
        output("No tool activity recorded in this session.")
