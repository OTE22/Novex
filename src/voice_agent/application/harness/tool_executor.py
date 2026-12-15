"""Validate proposed and previously approved calls against current discovery results."""
import json
from jsonschema import Draft202012Validator
from referencing import Registry


def correction(tools, name, exc):
    """Explain a rejected model proposal with the tool's accepted arguments."""
    note = " No call from that response ran. Send corrected calls."
    tool = tools.get(name)
    if tool is None:
        return f"Unknown tool {name}. Available tools: {', '.join(sorted(tools))[:1500]}.{note}"
    schema = tool.schema if isinstance(tool.schema, dict) else {}
    allowed = ", ".join(schema.get("properties") or {}) or "none"
    required = ", ".join(schema.get("required") or []) or "none"
    reason = str(exc) if "arguments" in str(exc) else "Tool arguments must be a JSON object."
    return f"{reason} Allowed arguments: {allowed}. Required: {required}.{note}"


def validate_call(tool, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    validator = Draft202012Validator(tool.schema, registry=Registry())
    error = next(validator.iter_errors(arguments), None)
    if error:
        detail = f"{error.validator}: expected {error.validator_value}" if error.validator == "type" else error.validator
        raise ValueError(f"Invalid tool arguments at {error.json_path} ({detail}).")


def repair_arguments(tool, arguments):
    """Decode top-level arrays or objects that a model sent as JSON text, when that is what the schema expects.

    The repaired arguments are what the operator reviews and what runs; anything else is left for validation to refuse.
    """
    properties = (tool.schema or {}).get("properties") if isinstance(tool.schema, dict) else None
    if not isinstance(arguments, dict) or not isinstance(properties, dict):
        return arguments
    repaired = dict(arguments)
    # Some servers' schema generators mark a defaulted field as required (Playwright MCP's screenshot `scale`).
    # Supply only the default the server itself declares, never a guessed value.
    required = tool.schema.get("required") if isinstance(tool.schema.get("required"), list) else []
    for key in required:
        spec = properties.get(key)
        if key not in repaired and isinstance(spec, dict) and "default" in spec:
            repaired[key] = spec["default"]
    for key, value in arguments.items():
        expected = (properties.get(key) or {}).get("type") if isinstance(properties.get(key), dict) else None
        if expected not in {"array", "object"} or not isinstance(value, str):
            continue
        try:
            decoded = json.loads(value)
        except ValueError:
            continue
        if isinstance(decoded, list if expected == "array" else dict):
            repaired[key] = decoded
    if tool.name == "delegate_research" and isinstance(repaired.get("objectives"), list):
        items = properties.get("objectives", {}).get("items", {})
        if items.get("type") == "object":
            # Older clients send plain questions. Never infer a path grant from their text.
            repaired["objectives"] = [{"objective": item} if isinstance(item, str) else item
                                      for item in repaired["objectives"]]
    return repaired


def resolve_tool(tools, call):
    tool = tools.get(call["tool"])
    if not tool or tool.identity != call["identity"] or tool.policy != call["policy"]:
        raise ValueError("Tool configuration changed. Submit a fresh request.")
    if call.get("boundary", tool.boundary) != tool.boundary:
        raise ValueError("Tool execution boundary changed. Submit a fresh request.")
    validate_call(tool, call["arguments"])
    return tool
