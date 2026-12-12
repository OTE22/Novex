"""Read-only utilities and the ordinary MCP routes granted to the same agent."""
import ast
from datetime import datetime, timezone
from decimal import DecimalException, localcontext
from hashlib import sha256
import json
import logging
import operator
import re
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, TypeAdapter

from voice_agent.application.ports import Tool
from voice_agent.infrastructure.mcp.registry import DiscoveryUnavailable, MCPRegistry


def calculate(*, expression: Annotated[str, Field(min_length=1, max_length=200)]):
    """Calculate decimal arithmetic with +, -, *, /, %, parentheses and up to 34 significant digits."""
    operations = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                  ast.Div: operator.truediv, ast.Mod: operator.mod}
    expression = expression.strip()
    if not re.fullmatch(r"[0-9.eE+*/%() -]{1,200}", expression):
        raise ValueError("Use a decimal arithmetic expression.")
    with localcontext(prec=34, Emin=-999, Emax=999) as context:
        def value(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                return context.create_decimal(ast.get_source_segment(expression, node))
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                operand = value(node.operand)
                return -operand if isinstance(node.op, ast.USub) else operand
            if isinstance(node, ast.BinOp) and type(node.op) in operations:
                return operations[type(node.op)](value(node.left), value(node.right))
            raise ValueError("Unsupported arithmetic operation.")

        try:
            result = value(ast.parse(expression, mode="eval").body)
        except (DecimalException, SyntaxError, RecursionError) as exc:
            raise ValueError("Invalid or out-of-range arithmetic expression.") from exc
    return {"result": str(result)}


def date_time(*, timezone_name: Annotated[str, Field(min_length=1, max_length=80)] = "UTC",
              instant: Annotated[str, Field(max_length=48)] | None = None):
    """Get the current time in an IANA timezone, or convert an ISO 8601 instant with an explicit UTC offset."""
    when = datetime.now(timezone.utc) if instant is None else datetime.fromisoformat(instant)
    if when.utcoffset() is None:
        raise ValueError("Supply an instant with a UTC offset or Z.")
    return {"timezone": timezone_name, "time": when.astimezone(ZoneInfo(timezone_name)).isoformat()}


def json_lookup(*, document: Annotated[str, Field(max_length=8192)],
                pointer: Annotated[str, Field(max_length=512)]):
    """Look up a value in JSON text using a JSON Pointer such as /items/0/name. An empty pointer selects the root."""
    def invalid_constant(_):
        raise ValueError("Invalid JSON number.")

    try:
        current = json.loads(document, parse_constant=invalid_constant)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep.") from exc
    if pointer:
        if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
            raise ValueError("Invalid JSON Pointer.")
        for token in pointer[1:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(current, dict) and key in current:
                current = current[key]
            elif isinstance(current, list) and re.fullmatch(r"0|[1-9][0-9]*", key) and int(key) < len(current):
                current = current[int(key)]
            else:
                raise ValueError("The JSON Pointer does not identify a value.")
    return {"value": current}


class EverydayRegistry(MCPRegistry):
    """Adds bounded local utilities to the granted MCP catalog and preserves session-scoped remote routing."""

    def __init__(self, servers):
        super().__init__(servers)
        self.handlers = {"utility__" + fn.__name__: fn for fn in (calculate, date_time, json_lookup)}
        if self.routes.keys() & self.handlers.keys():
            raise ValueError("An MCP tool conflicts with an enabled utility tool name.")
        self.utilities = {}
        for name, fn in self.handlers.items():
            schema = TypeAdapter(fn).json_schema()
            binding = json.dumps(["novex-utility-v1", name, schema], sort_keys=True)
            self.utilities[name] = Tool(name, fn.__doc__, schema, "read", sha256(binding.encode()).hexdigest())

    def discover(self):
        try:
            external = super().discover()
        except DiscoveryUnavailable as exc:
            logging.getLogger(__name__).warning("%s", exc)
            external = {}
        return {**self.utilities, **external}

    def discover_call(self, name):
        if name in self.utilities:
            return dict(self.utilities)
        return super().discover_call(name)

    def invoke(self, tool, arguments):
        if tool.name in self.handlers:
            try:
                return self.handlers[tool.name](**arguments)
            except ValueError as exc:
                # A read with bad input changed nothing: the model gets the reason and can correct its call.
                return {"error": str(exc)[:500]}
        return super().invoke(tool, arguments)
