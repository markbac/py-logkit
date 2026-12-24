"""Shared pytest fixtures."""

from importlib.util import find_spec

import pytest

from ctxlogkit import clear_log_context, log_setup

_HAS_JSON_LOGGER = find_spec("pythonjsonlogger") is not None
_HAS_TQDM = find_spec("tqdm") is not None
_HAS_OTEL = find_spec("opentelemetry") is not None


def pytest_collection_modifyitems(items):
    """Skip tests that need optional extras which are not installed."""
    unavailable = {
        "json_logger": not _HAS_JSON_LOGGER,
        "extras": not (_HAS_JSON_LOGGER and _HAS_TQDM and _HAS_OTEL),
        "otel": not _HAS_OTEL,
    }
    for item in items:
        for marker, missing in unavailable.items():
            if missing and marker in item.keywords:
                item.add_marker(pytest.mark.skip(reason=f"{marker}: optional packages missing"))


@pytest.fixture(autouse=True)
def _isolated_log_context():
    """Start and finish every test with an empty log context, in both layers."""
    clear_log_context()
    log_setup._base_context.clear()
    yield
    clear_log_context()
    log_setup._base_context.clear()
