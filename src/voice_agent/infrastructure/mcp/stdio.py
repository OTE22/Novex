"""Long-lived MCP sessions with locally started servers, such as Playwright or Chrome DevTools."""
import asyncio
from concurrent.futures import Future
import logging
from pathlib import Path
from threading import Lock, Thread

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client


class StdioSessions:
    """Runs each command-configured MCP server as one child process and keeps its session open between calls.

    A browser server keeps its pages, so navigate, snapshot and click can follow each other. Each server
    has one task that owns its process and session, because the MCP client must enter and leave its
    transport in the same task; calls are queued to that task and run one at a time. A call that times out
    or fails closes the server, and the next call starts a fresh one. The child receives only the default
    system environment plus the operator's ``env``, never the service's credentials.
    """

    def __init__(self, workdir=None):
        self.loop = None
        self.lock = Lock()
        self.queues = {}
        # Each server runs in workdir/<name>, so files it saves never land in the service's own folder.
        self.workdir = workdir

    def _start_loop(self):
        with self.lock:
            if self.loop is None:
                self.loop = asyncio.new_event_loop()
                Thread(target=self.loop.run_forever, name="novex-mcp-stdio", daemon=True).start()
        return self.loop

    async def _serve(self, name, config, queue, ready):
        cwd = None
        if self.workdir:
            cwd = Path(self.workdir) / name
            cwd.mkdir(parents=True, exist_ok=True)
        params = StdioServerParameters(command=config.command[0], args=config.command[1:], cwd=cwd,
                                       env={**get_default_environment(), **config.env})
        try:
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
                await asyncio.wait_for(session.initialize(), 60)
                ready.set_result(None)
                while (item := await queue.get()) is not None:
                    operation, timeout, future = item
                    try:
                        future.set_result(await asyncio.wait_for(operation(session), timeout))
                    except BaseException as exc:
                        future.set_exception(exc if isinstance(exc, Exception) else RuntimeError("MCP call cancelled."))
                        # A failed or timed-out call may leave the server mid-action. Retire this queue at once,
                        # so the next call starts a fresh server instead of joining this one as it shuts down.
                        if self.queues.get(name) is queue:
                            del self.queues[name]
                        break
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            logging.getLogger(__name__).warning("Local MCP server %s stopped (%s)", name, type(exc).__name__)
        finally:
            if self.queues.get(name) is queue:
                del self.queues[name]
            while not queue.empty():
                item = queue.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(RuntimeError("Local MCP server stopped."))

    async def _submit(self, name, config, operation, timeout):
        queue = self.queues.get(name)
        if queue is None:
            queue = self.queues[name] = asyncio.Queue()
            ready = asyncio.get_running_loop().create_future()
            asyncio.get_running_loop().create_task(self._serve(name, config, queue, ready))
            await asyncio.wait_for(ready, 90)
        future = asyncio.get_running_loop().create_future()
        await queue.put((operation, timeout, future))
        return await future

    def call(self, name, config, operation, timeout):
        """Run ``await operation(session)`` on the named server from any thread and return its result."""
        loop = self._start_loop()
        pending: Future = asyncio.run_coroutine_threadsafe(self._submit(name, config, operation, timeout), loop)
        return pending.result(timeout + 120)

    def close(self):
        """Stop every server process; used at service shutdown."""
        if self.loop is None:
            return
        async def stop():
            for queue in list(self.queues.values()):
                await queue.put(None)
            await asyncio.sleep(0.5)
        try:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(10)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
