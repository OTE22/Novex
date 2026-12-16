"""The Novex protocol over WebSocket at /protocol, served by the in-process harness.

Authentication happens before the socket is accepted, as in Codex's app-server: a bearer token in the
Authorization header (operator, actor or read-only viewer token), or the browser sign-in cookie from a page of
the same origin. A cookie connection is closed when its sign-in expires, since it can approve and change
sessions. Everything after that is the transport-independent ``ProtocolConnection``."""
import asyncio
import hmac
from time import time
from importlib.metadata import PackageNotFoundError, version

from fastapi import WebSocket, WebSocketDisconnect

from voice_agent.presentation.api.browser_auth import COOKIE, same_origin
from voice_agent.presentation.protocol.handler import MAX_MESSAGE, LocalBackend, ProtocolConnection


def release():
    try:
        return version("voice-agent")
    except PackageNotFoundError:
        return "dev"


def install_protocol(app, harness, credentials, viewer, browser):
    """Add the /protocol WebSocket endpoint to app."""

    def identify(websocket):
        """(actor, read-only, expiry or None) for the connecting client, or None."""
        scheme, _, supplied = (websocket.headers.get("authorization") or "").partition(" ")
        if scheme.lower() == "bearer" and supplied.isascii() and supplied:
            if viewer and hmac.compare_digest(supplied, viewer):
                return "local", True, None
            for actor, token in credentials.items():
                if hmac.compare_digest(supplied, token):
                    return actor, False, None
            return None
        if COOKIE in websocket.cookies:
            # A browser always sends Origin on WebSocket upgrades; another site's page must not use the cookie.
            # The socket's own address is ws(s)://host; the page's origin is http(s)://host.
            page = str(websocket.base_url).replace("ws", "http", 1)
            if not websocket.headers.get("origin") or not same_origin(websocket.headers, page):
                return None
            checked = browser.verify(websocket.cookies.get(COOKIE))
            return (checked[0], checked[1], checked[2]["e"]) if checked else None
        return None

    @app.websocket("/protocol")
    async def protocol(websocket: WebSocket):
        who = identify(websocket)
        if who is None:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        remote = bool(websocket.scope.get("state", {}).get("remote"))
        connection = ProtocolConnection(LocalBackend(harness), who[0], readonly=who[1], remote=remote, server_version=release())

        async def pump():
            while True:
                message = await connection.outgoing.get()
                if message is None:
                    return
                await websocket.send_json(message)

        async def expire(at):
            await asyncio.sleep(max(0.0, at - time()))
            connection.close()
            await websocket.close(code=1008)

        sender = asyncio.create_task(pump())
        expiry = asyncio.create_task(expire(who[2])) if who[2] is not None else None
        tasks = set()
        try:
            while not connection.closed:
                text = await websocket.receive_text()
                if len(text) > MAX_MESSAGE:
                    await connection.receive(text)
                    continue
                task = asyncio.create_task(connection.receive(text))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            connection.close()
            sender.cancel()
            if expiry:
                expiry.cancel()
            try:
                await websocket.close()
            except RuntimeError:
                pass
