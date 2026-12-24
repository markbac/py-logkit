"""Tests for :func:`ctxlogkit.log_setup.tqdm_logging`."""

import logging

import pytest

from ctxlogkit import log_setup
from ctxlogkit.log_setup import tqdm_logging

LOGGER = logging.getLogger("tqdm-test")


def test_yields_every_item_with_tqdm_branch(monkeypatch):
    """The tqdm branch must hand the items through, not end the generator."""
    monkeypatch.setattr(log_setup, "tqdm", lambda iterable: iter(list(iterable)))
    assert list(tqdm_logging(range(3), LOGGER)) == [0, 1, 2]


def test_yields_every_item_with_real_tqdm():
    """Same check against the real library when it is installed."""
    pytest.importorskip("tqdm")
    assert list(tqdm_logging(range(3), LOGGER)) == [0, 1, 2]


def test_fallback_logs_progress_for_sized_iterable(monkeypatch, caplog):
    """Without tqdm a short iterable reports each item as ``Progress: n/total``."""
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        assert list(tqdm_logging(["a", "b"], LOGGER)) == ["a", "b"]
    assert [r.getMessage() for r in caplog.records] == ["Progress: 1/2", "Progress: 2/2"]


def test_fallback_supports_unsized_iterables(monkeypatch, caplog):
    """Generators have no ``len()``: the count is logged when they are exhausted."""
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        assert list(tqdm_logging((n for n in range(2)), LOGGER)) == [0, 1]
    assert [r.getMessage() for r in caplog.records] == ["Progress: 2 (done)"]


def test_fallback_honours_level(monkeypatch, caplog):
    """The configured level name selects the logger method used."""
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        list(tqdm_logging([1], LOGGER, level="debug"))
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


def test_fallback_logs_about_ten_times_for_long_iterables(monkeypatch, caplog):
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        assert len(list(tqdm_logging(range(1000), LOGGER))) == 1000
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 10
    assert messages[0] == "Progress: 100/1000"
    assert messages[-1] == "Progress: 1000/1000"


def test_fallback_always_reports_the_last_item(monkeypatch, caplog):
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        list(tqdm_logging(range(25), LOGGER))
    assert [r.getMessage() for r in caplog.records][-1] == "Progress: 25/25"


def test_fallback_honours_every_for_unsized_iterables(monkeypatch, caplog):
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        list(tqdm_logging((n for n in range(5)), LOGGER, every=2))
    assert [r.getMessage() for r in caplog.records] == [
        "Progress: 2",
        "Progress: 4",
        "Progress: 5 (done)",
    ]


def test_every_must_be_positive():
    with pytest.raises(ValueError, match="every"):
        list(tqdm_logging([1], LOGGER, every=0))


def test_console_records_go_through_tqdm_write_and_keep_filters():
    """Log lines are printed above the bar, still redacted, and the stream is restored."""
    import io

    from ctxlogkit import setup_logging

    pytest.importorskip("tqdm")
    stream = io.StringIO()
    logger = setup_logging("tqdm-redirect", console_stream=stream, redact_patterns=["s3cret"])
    (handler,) = logger.handlers

    for _ in tqdm_logging([1], logger):
        assert handler.stream is not stream
        logger.info("password is s3cret")

    assert handler.stream is stream
    assert "password is ***" in stream.getvalue()


def test_fallback_uses_desc_as_the_label(monkeypatch, caplog):
    monkeypatch.setattr(log_setup, "tqdm", None)
    with caplog.at_level(logging.INFO, logger=LOGGER.name):
        list(tqdm_logging([1], LOGGER, desc="Orders"))
    assert [r.getMessage() for r in caplog.records] == ["Orders: 1/1"]


def test_desc_is_passed_to_tqdm(monkeypatch):
    calls = []

    def fake_tqdm(iterable, **kwargs):
        calls.append(kwargs)
        return iter(iterable)

    monkeypatch.setattr(log_setup, "tqdm", fake_tqdm)
    list(tqdm_logging([1], LOGGER, desc="Orders"))
    assert calls == [{"desc": "Orders"}]
