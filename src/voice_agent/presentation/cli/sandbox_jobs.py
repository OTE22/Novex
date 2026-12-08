"""Translate explicit controls for known background MCP jobs into ordinary harness turns."""
import json


def recorded_jobs(state):
    starts = {}
    jobs = {}
    for message in state["history"][state.get("inherited_messages", 0):]:
        for call in message.get("tool_calls", []):
            server, _, name = call["function"]["name"].rpartition("__")
            if server and name == "start_python":
                starts[call["id"]] = server
        server = starts.get(message.get("tool_call_id"))
        if message["role"] != "tool" or not server:
            continue
        try:
            result = json.loads(message["content"])
            if isinstance(result, list) and len(result) == 1:
                result = json.loads(result[0])
        except (ValueError, TypeError):
            continue
        if isinstance(result, dict) and isinstance(result.get("job_id"), str):
            jobs[result["job_id"]] = server
    return jobs


def job_turn(jobs, handle, *, cancel, tools):
    server = jobs.get(handle)
    if not server:
        raise ValueError("Choose a job ID recorded in this session with /ps.")
    name = server + ("__cancel_job" if cancel else "__job_status")
    grants = {tool["name"]: tool["policy"] for tool in tools}
    if name not in grants or (cancel and grants[name] != "confirm"):
        raise ValueError(f"Configure {name} with the appropriate grant first.")
    return f"/tool {name} " + json.dumps({"job_id": handle})
