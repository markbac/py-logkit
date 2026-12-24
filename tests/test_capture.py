"""Tests for ``capture_exceptions``, ``capture_warnings`` and ``levels``."""

import logging
import sys
import threading
import warnings

import pytest

from ctxlogkit import log_setup, setup_logging


@pytest.fixture(autouse=True)
def _release_hooks():
    yield
    for name in {owner for owner, _, _ in log_setup._hooks.values()}:
        log_setup._release_hooks(name)


def test_uncaught_exception_is_logged_with_traceback(caplog):
    logger = setup_logging("cap-exc", to_console=False, capture_exceptions=True)
    logger.propagate = True  # so caplog on the root logger sees it

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())

    (record,) = [r for r in caplog.records if r.name == "cap-exc"]
    assert record.levelno == logging.CRITICAL
    assert record.exc_info[0] is RuntimeError


def test_keyboard_interrupt_is_left_to_python(monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: calls.append(args[0]))
    setup_logging("cap-kbd", to_console=False, capture_exceptions=True)

    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)

    assert calls == [KeyboardInterrupt]
    assert not caplog.records


def test_uncaught_exception_in_a_thread_is_logged(caplog):
    logger = setup_logging("cap-thread", to_console=False, capture_exceptions=True)
    logger.propagate = True

    thread = threading.Thread(target=lambda: 1 / 0, name="worker-1")
    thread.start()
    thread.join()

    (record,) = [r for r in caplog.records if r.name == "cap-thread"]
    assert record.getMessage() == "Uncaught exception in thread worker-1"
    assert record.exc_info[0] is ZeroDivisionError


def test_reconfiguring_without_capture_restores_the_hooks():
    before = (sys.excepthook, threading.excepthook)

    setup_logging("cap-restore", to_console=False, capture_exceptions=True)
    assert sys.excepthook is not before[0]
    setup_logging("cap-restore", to_console=False)

    assert (sys.excepthook, threading.excepthook) == before


def test_a_hook_replaced_by_someone_else_is_not_overwritten(monkeypatch):
    setup_logging("cap-other", to_console=False, capture_exceptions=True)

    def theirs(*args):
        return None

    monkeypatch.setattr(sys, "excepthook", theirs)
    setup_logging("cap-other", to_console=False)

    assert sys.excepthook is theirs


def test_warnings_are_logged(caplog):
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        logger = setup_logging("cap-warn", to_console=False, capture_warnings=True)
        logger.propagate = True

        warnings.warn("old API", DeprecationWarning, stacklevel=1)

    (record,) = [r for r in caplog.records if r.name == "cap-warn"]
    assert record.levelno == logging.WARNING
    assert record.getMessage().endswith("DeprecationWarning: old API")


def test_levels_quiet_other_loggers():
    setup_logging("cap-levels", to_console=False, levels={"noisy.lib": "warning", "chatty": 30})

    assert logging.getLogger("noisy.lib").level == logging.WARNING
    assert logging.getLogger("chatty").level == logging.WARNING
