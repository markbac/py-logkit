"""Middleware that gives every web request its own ``request_id`` in the log context.

Both classes read the request id from a header (``X-Request-ID`` by default)
or make a new one, run the application inside :func:`~ctxlogkit.log_context`
with ``request_id`` set, and send the id back in the same response header, so
a client, a proxy and the logs all agree on it.

:class:`RequestIdMiddleware` is for ASGI applications (FastAPI, Starlette,
Django ASGI, Quart, ...)::

    app = RequestIdMiddleware(app)

:class:`WSGIRequestIdMiddleware` is for WSGI applications (Flask, Django
WSGI, ...)::

    app.wsgi_app = WSGIRequestIdMiddleware(app.wsgi_app)

Neither needs any package beyond ctxlogkit's own.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, MutableMapping
from typing import Any

from ctxlogkit.log_setup import log_context

# Printable ASCII without spaces, so an incoming id cannot inject new lines or
# fake fields into text logs. Covers UUIDs, ULIDs and trace headers alike.
_VALID_ID = re.compile(r"[\x21-\x7e]{1,200}")

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

StartResponse = Callable[..., Any]
WSGIApp = Callable[[dict[str, Any], StartResponse], Iterable[bytes]]


def _new_request_id() -> str:
    """Return a random request id: 32 hex digits."""
    return uuid.uuid4().hex


class _RequestIds:
    """Settings and id selection shared by the ASGI and WSGI middleware."""

    def __init__(
        self,
        header: str,
        trust_incoming: bool,
        echo: bool,
        generate: Callable[[], str],
    ) -> None:
        self.header = header
        self.trust_incoming = trust_incoming
        self.echo = echo
        self.generate = generate

    def choose(self, incoming: str | None) -> str:
        """Return ``incoming`` if it may be used, otherwise a new id."""
        if self.trust_incoming and incoming and _VALID_ID.fullmatch(incoming):
            return incoming
        return self.generate()


class RequestIdMiddleware:
    """ASGI middleware that sets ``request_id`` in the log context for each request.

    HTTP and WebSocket connections get an id. Other ASGI events, such as
    lifespan, pass through untouched.

    Args:
        app: The ASGI application to wrap.
        header: Request and response header that carries the id.
        trust_incoming: Use the id the client sent, if it is 1 to 200
            printable ASCII characters without spaces. Set it to false when
            clients are untrusted and ids must always be generated here.
        echo: Add the id to the response headers.
        generate: Function that returns a new id. Defaults to a random UUID
            as 32 hex digits.
    """

    def __init__(
        self,
        app: ASGIApp,
        header: str = "X-Request-ID",
        trust_incoming: bool = True,
        echo: bool = True,
        generate: Callable[[], str] = _new_request_id,
    ) -> None:
        """Wrap ``app``."""
        self.app = app
        self._ids = _RequestIds(header, trust_incoming, echo, generate)
        self._header_bytes = header.lower().encode("latin-1")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI connection."""
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        incoming = None
        for name, value in scope.get("headers") or ():
            if name.lower() == self._header_bytes:
                incoming = value.decode("latin-1")
                break
        request_id = self._ids.choose(incoming)

        async def send_with_id(message: Message) -> None:
            if self._ids.echo and message.get("type") == "http.response.start":
                headers = list(message.get("headers") or ())
                headers.append((self._header_bytes, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        with log_context(request_id=request_id):
            await self.app(scope, receive, send_with_id)


class WSGIRequestIdMiddleware:
    """WSGI middleware that sets ``request_id`` in the log context for each request.

    The context also covers the iteration over the response body, so records
    logged while a streamed response is generated carry the id too.

    Args:
        app: The WSGI application to wrap.
        header: Request and response header that carries the id.
        trust_incoming: Use the id the client sent, if it is 1 to 200
            printable ASCII characters without spaces.
        echo: Add the id to the response headers.
        generate: Function that returns a new id. Defaults to a random UUID
            as 32 hex digits.
    """

    def __init__(
        self,
        app: WSGIApp,
        header: str = "X-Request-ID",
        trust_incoming: bool = True,
        echo: bool = True,
        generate: Callable[[], str] = _new_request_id,
    ) -> None:
        """Wrap ``app``."""
        self.app = app
        self._ids = _RequestIds(header, trust_incoming, echo, generate)
        self._environ_key = "HTTP_" + header.upper().replace("-", "_")

    def __call__(self, environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        """Handle one WSGI request."""
        request_id = self._ids.choose(environ.get(self._environ_key))

        def start_with_id(status: str, headers: list[tuple[str, str]], *exc_info: Any) -> Any:
            if self._ids.echo:
                headers = [*headers, (self._ids.header, request_id)]
            return start_response(status, headers, *exc_info)

        with log_context(request_id=request_id):
            result = self.app(environ, start_with_id)
        return _iterate_in_context(result, request_id)


def _iterate_in_context(result: Iterable[bytes], request_id: str) -> Iterator[bytes]:
    """Yield the chunks of a WSGI response, each produced inside the request's context."""
    try:
        chunks = iter(result)
        while True:
            with log_context(request_id=request_id):
                try:
                    chunk = next(chunks)
                except StopIteration:
                    return
            yield chunk
    finally:
        close = getattr(result, "close", None)
        if close is not None:
            with log_context(request_id=request_id):
                close()
