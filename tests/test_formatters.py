"""Tests for the console, file and context formatters."""

import logging

from ctxlogkit import set_log_context, setup_logging
from ctxlogkit.log_setup import (
    FILE_FORMAT,
    SmartFieldFormatter,
    _build_console_formatter,
)


def _record(**fields):
    record = logging.LogRecord("t", logging.INFO, __file__, 7, "hello", None, None)
    for key, value in fields.items():
        setattr(record, key, value)
    return record


def test_context_field_omits_placeholders():
    """Unset values (``""`` and ``"-"``) must not appear in ``%(context)s``."""
    formatter = SmartFieldFormatter("%(ctxlogkit_context)s|%(message)s", reset=False)

    line = formatter.format(_record(user_id="bob", session_id="-", request_id=""))

    assert line == " [user_id=bob]|hello"


def test_console_formatter_shows_level_location_context_and_message():
    """The verbose console layout carries the documented fields."""
    formatter = _build_console_formatter()

    line = formatter.format(_record(user_id="bob"))

    for expected in ("INFO", "t", "[user_id=bob]", "hello", "test_formatters.py"):
        assert expected in line


def test_file_log_contains_context_and_message(tmp_path):
    """The plain-text file layout includes the context field and the message."""
    path = tmp_path / "app.log"
    set_log_context(user_id="bob")
    logger = setup_logging("fmt-file", to_console=False, to_file=True, file_path=str(path))

    logger.info("hello")
    for handler in logger.handlers:
        handler.flush()

    text = path.read_text(encoding="utf-8")
    assert "[user_id=bob]" in text
    assert "hello" in text


def test_file_format_constant_includes_source_location():
    """The file layout records where each message was logged."""
    assert "%(filename)s:%(lineno)d" in FILE_FORMAT


def test_file_log_has_no_ansi_escape_codes(tmp_path):
    """colorlog appends a reset code unless colour is disabled for files."""
    path = tmp_path / "app.log"
    logger = setup_logging("fmt-no-ansi", to_console=False, to_file=True, file_path=str(path))

    logger.info("hello")
    logger.error("boom")
    for handler in logger.handlers:
        handler.flush()

    assert "\x1b" not in path.read_text(encoding="utf-8")


def test_custom_context_fields_appear_in_the_text_layout():
    formatter = SmartFieldFormatter("%(ctxlogkit_context)s", reset=False)

    line = formatter.format(_record(user_id="bob", tenant="acme", attempt=0))

    assert line == " [user_id=bob] [tenant=acme] [attempt=0]"


def test_host_fields_can_be_hidden():
    record = _record(hostname="vm", env="dev", pid=42, user_id="bob")

    shown = SmartFieldFormatter("%(ctxlogkit_context)s", reset=False).format(record)
    hidden = SmartFieldFormatter(
        "%(ctxlogkit_context)s", reset=False, show_host_fields=False
    ).format(record)

    assert shown == " [user_id=bob] [hostname=vm] [env=dev] [pid=42]"
    assert hidden == " [user_id=bob]"


def test_console_hides_host_fields_unless_asked(capsys):
    setup_logging("fmt-host", use_emoji=False).info("a")
    setup_logging("fmt-host", use_emoji=False, show_host_fields=True).info("b")

    first, second = capsys.readouterr().out.splitlines()
    assert "hostname=" not in first
    assert "hostname=" in second


def test_user_fields_named_context_and_emoji_survive_in_json(capsys):
    import json

    import pytest

    pytest.importorskip("pythonjsonlogger")
    logger = setup_logging("fmt-json-names", use_json=True)

    logger.info("hi", extra={"context": "mine", "emoji": "yes"})

    record = json.loads(capsys.readouterr().out)
    assert record["context"] == "mine"
    assert record["emoji"] == "yes"


def test_empty_context_leaves_no_double_space():
    line = SmartFieldFormatter(FILE_FORMAT, reset=False).format(_record())

    assert "()] - hello" in line
