"""Which app of the family is calling: the hub names it in the body of the shared call route."""

from __future__ import annotations

import json
from contextvars import ContextVar

caller: ContextVar[str] = ContextVar("mopple_caller", default="")
CALL_PATH = "/api/agent/call"


class CallerMiddleware:
    """Remembers the ``caller`` field of a shared tool call for the tool that runs, and hands the body on untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST" or scope.get("path") != CALL_PATH:
            return await self.app(scope, receive, send)
        chunks, more = [], True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return await self.app(scope, _once(message, receive), send)
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        try:
            named = json.loads(body).get("caller")
        except (ValueError, AttributeError):
            named = ""
        token = caller.set(named.strip().lower() if isinstance(named, str) else "")
        try:
            await self.app(scope, _once({"type": "http.request", "body": body, "more_body": False}, receive), send)
        finally:
            caller.reset(token)


def _once(first, receive):
    pending = [first]

    async def replay():
        return pending.pop() if pending else await receive()

    return replay
