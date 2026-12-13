"""Expose the worker workspace as model-callable MCP tools with explicit effect policies."""
import asyncio
from typing import Any

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations


def install_workspace(service, workspace, *, meta=None):
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
    change = ToolAnnotations(readOnlyHint=False, destructiveHint=True)

    def scope(ctx):
        metadata = ctx.request_context.meta
        return (metadata.model_extra or {}).get("novex/workspace") if metadata else None

    def apply_change(operation, *args, **kwargs):
        try:
            return {**operation(*args, **kwargs), "committed": True}
        except ValueError as exc:
            return {"error": str(exc), "committed": False}

    @service.tool(annotations=read_only)
    def pwd(ctx: Context) -> dict[str, Any]:
        """Show the session's current sandbox directory. New workspaces start at /work."""
        return workspace.pwd(scope(ctx))

    @service.tool(annotations=read_only)
    def ls(ctx: Context, path: str = ".") -> dict[str, Any]:
        """List files and subdirectories at a sandbox path, relative to the session cwd or under /work."""
        return workspace.ls(scope(ctx), path)

    @service.tool(annotations=change)
    def cd(ctx: Context, path: str) -> dict[str, Any]:
        """Change the sandbox working directory for future tool calls in this session."""
        return apply_change(workspace.cd, scope(ctx), path)

    @service.tool(annotations=read_only)
    def read(ctx: Context, path: str, offset: int = 0, limit: int = 4000) -> dict[str, Any]:
        """Read a UTF-8 workspace file by character offset. Continue at next_offset for more."""
        return workspace.read(scope(ctx), path, offset, limit)

    @service.tool(annotations=read_only)
    async def diagnostics(ctx: Context, path: str) -> dict[str, Any]:
        """Check the syntax of one session file without executing it. Locations use one-based lines and columns."""
        return await asyncio.to_thread(workspace.diagnostics, scope(ctx), path)

    @service.tool(annotations=change)
    async def write(ctx: Context, path: str, text: str, overwrite: bool = False) -> dict[str, Any]:
        """Write UTF-8 text and return syntax diagnostics. Replacing a file requires overwrite=true."""
        return await asyncio.to_thread(apply_change, workspace.write, scope(ctx), path, text, overwrite=overwrite)

    @service.tool(annotations=change)
    async def edit(ctx: Context, path: str, old_text: str, new_text: str) -> dict[str, Any]:
        """Replace one exact, unique piece of text and report syntax diagnostics for the resulting file."""
        return await asyncio.to_thread(apply_change, workspace.write, scope(ctx), path, new_text, find=old_text)

    @service.tool(annotations=change, meta=meta)
    async def bash(ctx: Context, command: str) -> dict[str, Any]:
        """Run a Bash script with installed Linux commands in the session workspace. Files persist. Use cd as a separate tool to persist cwd."""
        try:
            return await workspace.bash(scope(ctx), command)
        except ValueError as exc:
            return {"error": str(exc), "committed": False}
