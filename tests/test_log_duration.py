"""Tests for :func:`ctxlogkit.log_setup.log_duration`."""

import itertools
import logging

import pytest

from ctxlogkit import log_duration, log_setup

LOGGER = logging.getLogger("duration-test")


def _fake_clock(monkeypatch, start=10.0, end=12.5):
    ticks = itertools.chain([start, end], itertools.repeat(end))
    monkeypatch.setattr(log_setup.time, "perf_counter", lambda: next(ticks))


def test_logs_duration_and_returns_result(monkeypatch, caplog):
    """A successful call logs ``took`` and passes the result through."""
    _fake_clock(monkeypatch)

    @log_duration(LOGGER)
    def work(a, b=1):
        return a + b

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        assert work(1, b=2) == 3

    assert [r.getMessage() for r in caplog.records] == ["work took 2.5000 seconds"]


def test_logs_duration_when_the_function_raises(monkeypatch, caplog):
    """Failures used to be untimed because logging came after the call."""
    _fake_clock(monkeypatch)

    @log_duration(LOGGER)
    def boom():
        raise RuntimeError("bad")

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        with pytest.raises(RuntimeError, match="bad"):
            boom()

    assert [r.getMessage() for r in caplog.records] == ["boom failed after 2.5000 seconds"]


def test_uses_the_requested_level(caplog):
    """The ``level`` argument selects the record level, case-insensitively."""

    @log_duration(LOGGER, level="DEBUG")
    def work():
        return None

    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        work()

    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


def test_unknown_level_fails_when_decorating():
    """A typo must fail immediately, not on the first call of the function."""
    with pytest.raises(ValueError, match="nonsense"):
        log_duration(LOGGER, level="nonsense")


def test_preserves_function_metadata():
    """``functools.wraps`` keeps the name and docstring of the original."""

    @log_duration(LOGGER)
    def documented():
        """Docstring."""

    assert documented.__name__ == "documented"
    assert documented.__doc__ == "Docstring."


def test_record_points_at_the_caller_not_the_wrapper(caplog):
    @log_duration(LOGGER)
    def work():
        return None

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        work()

    (record,) = caplog.records
    assert record.filename == "test_log_duration.py"
    assert record.funcName == "test_record_points_at_the_caller_not_the_wrapper"


def test_record_points_at_the_caller_through_an_adapter(caplog):
    from ctxlogkit import ContextualLoggerAdapter

    @log_duration(ContextualLoggerAdapter(LOGGER))
    def work():
        return None

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        work()

    (record,) = caplog.records
    assert record.funcName == "test_record_points_at_the_caller_through_an_adapter"


def test_async_functions_are_timed_until_they_finish(caplog):
    import asyncio

    @log_duration(LOGGER)
    async def work():
        await asyncio.sleep(0.05)
        return 7

    async def caller():
        return await work()

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        assert asyncio.run(caller()) == 7

    (record,) = caplog.records
    assert record.args[0] == "work"
    assert record.args[2] >= 0.04
    assert record.funcName == "caller"


def test_async_failure_is_logged(caplog):
    import asyncio

    @log_duration(LOGGER)
    async def work():
        raise ValueError("bad")

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        with pytest.raises(ValueError):
            asyncio.run(work())

    assert "failed after" in caplog.records[0].getMessage()


def test_with_block_is_timed_and_attributed_to_the_with_statement(monkeypatch, caplog):
    _fake_clock(monkeypatch, start=1.0, end=3.0)

    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        with log_duration(LOGGER, name="import"):
            pass

    (record,) = caplog.records
    assert record.getMessage() == "import took 2.0000 seconds"
    assert record.funcName == "test_with_block_is_timed_and_attributed_to_the_with_statement"


def test_with_block_failure_is_logged(caplog):
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        with pytest.raises(KeyError):
            with log_duration(LOGGER):
                raise KeyError("x")

    assert caplog.records[0].getMessage().startswith("block failed after")
