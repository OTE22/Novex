"""Validate proposed and previously approved calls against current discovery results."""
from jsonschema import Draft202012Validator
from referencing import Registry


def validate_call(tool, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object.")
    validator = Draft202012Validator(tool.schema, registry=Registry())
    error = next(validator.iter_errors(arguments), None)
    if error:
        raise ValueError(f"Invalid tool arguments at {error.json_path} ({error.validator}).")


def resolve_tool(tools, call):
    tool = tools.get(call["tool"])
    if not tool or tool.identity != call["identity"]:
        raise ValueError("Tool configuration changed. Submit a fresh request.")
    validate_call(tool, call["arguments"])
    return tool
