"""Calls missing a required field that the server's own schema defaults are completed, and nothing else."""
import pytest

from voice_agent.application.harness.tool_executor import repair_arguments, validate_call
from voice_agent.application.harness.tool_registry import Tool

# Verbatim shape of @playwright/mcp@0.0.87 browser_take_screenshot (descriptions trimmed).
SCREENSHOT = {"type": "object", "additionalProperties": False, "required": ["scale"], "properties": {
    "element": {"type": "string"}, "target": {"type": "string"},
    "type": {"type": "string", "enum": ["png", "jpeg", "webp"]}, "fullPage": {"type": "boolean"},
    "scale": {"default": "css", "type": "string", "enum": ["css", "device"]},
    "omitBackground": {"type": "boolean"}}}


def tool(schema):
    return Tool("browser__browser_take_screenshot", "", schema, "read", "id")


def test_a_required_field_with_a_declared_default_is_filled():
    fixed = repair_arguments(tool(SCREENSHOT), {"fullPage": True})
    assert fixed == {"fullPage": True, "scale": "css"}
    validate_call(tool(SCREENSHOT), fixed)
    assert repair_arguments(tool(SCREENSHOT), {"scale": "device"}) == {"scale": "device"}


def test_a_required_field_without_a_default_still_fails():
    schema = {**SCREENSHOT, "required": ["scale", "target"]}
    fixed = repair_arguments(tool(schema), {})
    assert fixed == {"scale": "css"}
    with pytest.raises(ValueError, match="required"):
        validate_call(tool(schema), fixed)
