"""Tests for the request-id middleware in :mod:`ctxlogkit.web`."""

import asyncio

from ctxlogkit import RequestIdMiddleware, WSGIRequestIdMiddleware, get_log_context


def _run_asgi(middleware, headers=(), scope_type="http"):
    """Drive one ASGI request and return (request_id seen by the app, sent messages)."""
    seen = {}
    sent = []

    async def app(scope, receive, send):
        seen["request_id"] = get_log_context()["request_id"]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        sent.append(message)

    scope = {"type": scope_type, "headers": list(headers)}
    asyncio.run(middleware(app)(scope, receive, send) if callable(middleware) else None)
    return seen.get("request_id"), sent


def _asgi(**options):
    return lambda app: RequestIdMiddleware(app, **options)


def test_asgi_uses_the_incoming_id_and_echoes_it():
    request_id, sent = _run_asgi(_asgi(), headers=[(b"x-request-id", b"abc-123")])

    assert request_id == "abc-123"
    assert (b"x-request-id", b"abc-123") in sent[0]["headers"]


def test_asgi_generates_an_id_when_none_is_sent():
    request_id, sent = _run_asgi(_asgi(generate=lambda: "fresh"))

    assert request_id == "fresh"
    assert (b"x-request-id", b"fresh") in sent[0]["headers"]


def test_asgi_replaces_unsafe_incoming_ids():
    """Spaces or new lines could forge log fields, so such ids are not used."""
    request_id, _ = _run_asgi(
        _asgi(generate=lambda: "fresh"), headers=[(b"x-request-id", b"a\nfake=1")]
    )

    assert request_id == "fresh"


def test_asgi_can_ignore_incoming_ids_and_skip_the_response_header():
    request_id, sent = _run_asgi(
        _asgi(trust_incoming=False, echo=False, generate=lambda: "mine"),
        headers=[(b"x-request-id", b"theirs")],
    )

    assert request_id == "mine"
    assert sent[0]["headers"] == []


def test_asgi_custom_header_name():
    request_id, sent = _run_asgi(
        _asgi(header="X-Correlation-ID"), headers=[(b"X-Correlation-ID", b"c-1")]
    )

    assert request_id == "c-1"
    assert (b"x-correlation-id", b"c-1") in sent[0]["headers"]


def test_asgi_lifespan_passes_through_without_context():
    request_id, _ = _run_asgi(_asgi(generate=lambda: "x"), scope_type="lifespan")

    assert request_id == "-"


def test_asgi_context_ends_with_the_request():
    _run_asgi(_asgi(generate=lambda: "x"))

    assert get_log_context()["request_id"] == "-"


def _wsgi_app(seen):
    def app(environ, start_response):
        seen["call"] = get_log_context()["request_id"]
        start_response("200 OK", [("Content-Type", "text/plain")])

        def body():
            seen["body"] = get_log_context()["request_id"]
            yield b"ok"

        return body()

    return app


def test_wsgi_uses_the_incoming_id_in_the_call_and_the_body():
    seen = {}
    responses = []
    app = WSGIRequestIdMiddleware(_wsgi_app(seen))

    body = app({"HTTP_X_REQUEST_ID": "w-1"}, lambda status, headers: responses.append(headers))
    assert b"".join(body) == b"ok"

    assert seen == {"call": "w-1", "body": "w-1"}
    assert ("X-Request-ID", "w-1") in responses[0]
    assert get_log_context()["request_id"] == "-"


def test_wsgi_generates_an_id_and_closes_the_result():
    closed = []

    class Result(list):
        def close(self):
            closed.append(get_log_context()["request_id"])

    def app(environ, start_response):
        start_response("200 OK", [])
        return Result([b"a"])

    responses = []
    wrapped = WSGIRequestIdMiddleware(app, generate=lambda: "gen")
    body = wrapped({}, lambda status, headers: responses.append(headers))
    assert list(body) == [b"a"]

    assert closed == ["gen"]
    assert ("X-Request-ID", "gen") in responses[0]
