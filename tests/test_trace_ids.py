"""Tests for OpenTelemetry trace and span ids on records."""

import io
import json

import pytest

from ctxlogkit import setup_logging

pytestmark = pytest.mark.otel


def _in_span(func):
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

    span = NonRecordingSpan(
        SpanContext(trace_id=0x1234, span_id=0xABCD, is_remote=False, trace_flags=TraceFlags(1))
    )
    with trace.use_span(span):
        func()


@pytest.mark.json_logger
def test_json_records_carry_trace_and_span_ids():
    stream = io.StringIO()
    logger = setup_logging("otel-json", console_stream=stream, use_json=True)

    _in_span(lambda: logger.info("traced"))
    logger.info("untraced")

    traced, untraced = (json.loads(line) for line in stream.getvalue().splitlines())
    assert traced["trace_id"] == f"{0x1234:032x}"
    assert traced["span_id"] == f"{0xABCD:016x}"
    assert "trace_id" not in untraced


def test_file_shows_trace_ids_but_console_does_not(tmp_path):
    path = tmp_path / "app.log"
    stream = io.StringIO()
    logger = setup_logging("otel-text", console_stream=stream, to_file=True, file_path=str(path))

    _in_span(lambda: logger.info("traced"))
    for handler in logger.handlers:
        handler.flush()

    assert "trace_id=" not in stream.getvalue()
    assert f"[trace_id={0x1234:032x}]" in path.read_text(encoding="utf-8")


@pytest.mark.json_logger
def test_trace_ids_can_be_turned_off():
    stream = io.StringIO()
    logger = setup_logging("otel-off", console_stream=stream, use_json=True, trace_ids=False)

    _in_span(lambda: logger.info("traced"))

    assert "trace_id" not in json.loads(stream.getvalue())
