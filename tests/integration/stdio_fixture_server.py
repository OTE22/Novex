"""A local stdio MCP server for tests: it remembers state between calls, returns images, fails and stalls on request."""
import base64
import os
import time

from mcp.server.fastmcp import FastMCP, Image

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
server = FastMCP("fixture")
memory = {}


@server.tool()
def remember(value: str) -> str:
    """Store a value in this process."""
    memory["value"] = value
    return "stored"


@server.tool()
def recall() -> str:
    """Return the stored value and the process ID."""
    return f"{memory.get('value', 'nothing')} pid={os.getpid()}"


@server.tool()
def screenshot() -> list:
    """Return a caption and a PNG image."""
    return ["captured", Image(data=PNG, format="png")]


@server.tool()
def secrets() -> str:
    """Report whether a credential-like variable reached this process."""
    return "leaked" if any("TOKEN" in name or "API_KEY" in name for name in os.environ) else "clean " + os.environ.get("FIXTURE_MODE", "")


@server.tool()
def stall(seconds: float) -> str:
    """Sleep, to exercise call timeouts."""
    time.sleep(seconds)
    return "woke"


if __name__ == "__main__":
    server.run("stdio")
