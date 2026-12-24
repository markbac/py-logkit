"""Reusable logging setup with colourised, structured and rotating outputs.

:func:`setup_logging` configures console, file, JSON-lines and syslog output
for a logger. Context fields (user, session, request, host, environment and
process id) are attached to every record, globally through
:func:`set_log_context` and :func:`log_context`, or per logger through
:class:`ContextualLoggerAdapter`.

Dependencies:

- ``colorlog`` (required)
- ``python-json-logger`` (optional, needed for JSON output)
- ``tqdm`` (optional, used by :func:`tqdm_logging`)

Example::

    from ctxlogkit import ContextualLoggerAdapter, setup_logging

    logger = setup_logging(name=__name__, to_file=True, file_path="app.log", level="DEBUG")
    logger = ContextualLoggerAdapter(logger)
    logger.info("Hello, logging!")
    logger.with_context(user_id="bob").info("Info with dynamic context")
"""

from __future__ import annotations

import atexit
import contextvars
import copy
import inspect
import logging
import os
import queue
import re
import socket
import sys
import threading
import time
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sized
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, Token
from functools import cache, wraps
from logging.handlers import (
    QueueHandler,
    QueueListener,
    RotatingFileHandler,
    SysLogHandler,
    TimedRotatingFileHandler,
)
from typing import IO, TYPE_CHECKING, Any, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import MutableMapping
    from typing import TypeAlias

    # The helpers work with a plain logger and with a ContextualLoggerAdapter.
    LoggerLike: TypeAlias = "logging.Logger | logging.LoggerAdapter[logging.Logger]"

    _AdapterBase: TypeAlias = "logging.LoggerAdapter[logging.Logger]"
else:
    # ``LoggerAdapter`` is only subscriptable at runtime from Python 3.11.
    _AdapterBase = logging.LoggerAdapter

P = ParamSpec("P")
R = TypeVar("R")
T = TypeVar("T")

# 🎨 Colour config
COLOUR_TIMESTAMP = "bold_purple"
COLOUR_CONTEXT_LABEL = "yellow"
COLOUR_MODULE_NAME = "cyan"
COLOUR_FILENAME = "green"
COLOUR_FUNCTION = "purple"
COLOUR_LINENO = "blue"

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
FILE_FORMAT = (
    "%(asctime)s [%(levelname)s] [%(name)s] "
    "[%(filename)s:%(lineno)d %(funcName)s()]%(ctxlogkit_context)s - %(message)s"
)
COMPACT_FORMAT = "[%(levelname)s] %(message)s"
JSON_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
JSON_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
_JSON_FIELD_NAMES = {"asctime": "timestamp", "levelname": "level", "name": "logger"}
_JSON_LEADING_FIELDS = ("timestamp", "level", "logger", "message")
# Presentation details of the text formats, and ``taskName`` (new in
# Python 3.12), which python-json-logger 2.x does not know to skip.
_JSON_INTERNAL_FIELDS = ("ctxlogkit_emoji", "ctxlogkit_context", "taskName")
SYSLOG_FORMAT = "%(name)s[%(process)d]: %(levelname)s%(ctxlogkit_context)s - %(message)s"

# One colour per level, used for the level name and for the message text.
_LEVEL_EMOJI = {
    "DEBUG": "🐛",
    "INFO": "ℹ️",
    "WARNING": "⚠️",
    "ERROR": "❌",
    "CRITICAL": "💥",
}

_LEVEL_COLOURS = {
    "DEBUG": "cyan",
    "INFO": "blue",
    "WARNING": "yellow",
    "ERROR": "red",
    "CRITICAL": "bold_red",
}

try:
    import colorlog
except ImportError as err:
    raise ImportError("Please install 'colorlog' using pip: pip install colorlog") from err

try:  # python-json-logger 3.1 and later
    from pythonjsonlogger.json import JsonFormatter
except ImportError:
    try:  # python-json-logger 2.x, where the class lives in ``jsonlogger``
        from pythonjsonlogger.jsonlogger import (  # type: ignore[attr-defined,unused-ignore]
            JsonFormatter,
        )
    except ImportError:
        JsonFormatter = None  # type: ignore[assignment,misc,unused-ignore]

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None

try:
    from opentelemetry import trace as otel_trace
except ImportError:
    otel_trace = None  # type: ignore[assignment,unused-ignore]

_log_context: ContextVar[dict[str, Any] | None] = ContextVar("ctxlogkit_log_context", default=None)

# Process-wide fields, set by ``setup_logging(context=...)``. Every thread and
# task sees them, underneath its own context.
_base_context: dict[str, Any] = {}

_STANDARD_RECORD_ATTRIBUTES = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}

# Record attributes that ctxlogkit's own filters and formatters use.
_INTERNAL_FIELDS = ("ctxlogkit_context", "ctxlogkit_emoji")

_RESERVED_CONTEXT_KEYS = _STANDARD_RECORD_ATTRIBUTES | set(_INTERNAL_FIELDS)


def _check_context_keys(fields: Mapping[str, Any]) -> None:
    """Raise if a context field would overwrite a standard log record attribute.

    ``logging`` refuses such names in ``extra=`` with a ``KeyError`` on every
    call, so they are rejected once, where the context is set.

    Raises:
        ValueError: If a key of ``fields`` is reserved.
    """
    clashes = sorted(set(fields) & _RESERVED_CONTEXT_KEYS)
    if clashes:
        raise ValueError(
            f"Context field names clash with LogRecord attributes: {', '.join(clashes)}. "
            "Choose other names, for example with a prefix."
        )


def set_log_context(**kwargs: Any) -> None:
    """Replace the log context of the current thread or task with ``kwargs``.

    The context is stored in a :class:`contextvars.ContextVar`, so each thread
    and each :mod:`asyncio` task sees its own value. A new thread starts with
    an empty context, and a task starts with a copy of its parent's. Fields
    that every thread should share belong in ``setup_logging(context=...)``.

    Raises:
        ValueError: If a field name clashes with a :class:`logging.LogRecord`
            attribute, such as ``name`` or ``module``.
    """
    _check_context_keys(kwargs)
    _log_context.set(dict(kwargs))


def clear_log_context() -> None:
    """Remove all fields from the global log context of the current thread or task."""
    _log_context.set({})


class log_context:  # noqa: N801 - used like a function, as before
    """Add fields to the log context for a ``with`` block or a function call.

    Fields are merged over the active context. On exit, including when the
    block raises, the previous context is restored exactly, so blocks nest and
    concurrent :mod:`asyncio` tasks do not affect each other::

        with log_context(request_id="abc"):
            logger.info("handled")  # carries request_id="abc"

        @log_context(job="nightly-import")
        async def run_import():
            logger.info("started")  # carries job="nightly-import"

    It works as ``with`` and ``async with``, and decorates both plain and
    ``async`` functions. A decorated coroutine function keeps the fields for
    as long as it runs, not only until it returns its coroutine.

    Args:
        **kwargs: Fields to add to, or override in, the active context.

    Raises:
        ValueError: If a field name clashes with a :class:`logging.LogRecord`
            attribute.
    """

    def __init__(self, **kwargs: Any) -> None:
        """Check the fields; they are applied when the block is entered."""
        _check_context_keys(kwargs)
        self._fields = kwargs
        self._tokens: list[Token[dict[str, Any] | None]] = []

    def __enter__(self) -> None:
        """Apply the fields."""
        self._tokens.append(_log_context.set({**(_log_context.get() or {}), **self._fields}))

    def __exit__(self, *exc_info: object) -> None:
        """Restore the context that was active before the block."""
        _log_context.reset(self._tokens.pop())

    async def __aenter__(self) -> None:
        """Apply the fields, for ``async with``."""
        self.__enter__()

    async def __aexit__(self, *exc_info: object) -> None:
        """Restore the previous context, for ``async with``."""
        self.__exit__()

    def __call__(self, func: Callable[P, R]) -> Callable[P, R]:
        """Decorate ``func`` so that every call runs with the fields applied."""
        fields = self._fields
        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                # A fresh instance per call: concurrent calls must not share tokens.
                with log_context(**fields):
                    return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            with log_context(**fields):
                return func(*args, **kwargs)

        return wrapper


def bind_context(func: Callable[P, R]) -> Callable[P, R]:
    """Return ``func`` wrapped to run with the context active now, wherever it is called.

    A new thread starts with an empty log context. Wrap the function you hand
    to it, so that its records carry the fields of the code that started it::

        with log_context(request_id="abc"):
            threading.Thread(target=bind_context(work)).start()

    The context, every :class:`contextvars.ContextVar` included, is captured
    when ``bind_context`` is called. Each call runs in its own copy of it, so
    the wrapped function can be called from several threads at once.
    """
    captured = contextvars.copy_context()

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        return captured.copy().run(func, *args, **kwargs)

    return wrapper


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """Thread pool whose tasks run with the log context of the code that submitted them.

    A drop-in replacement for :class:`concurrent.futures.ThreadPoolExecutor`::

        with log_context(request_id="abc"), ContextThreadPoolExecutor() as pool:
            pool.map(fetch, urls)  # records from fetch carry request_id="abc"
    """

    def submit(self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> Future[T]:
        """Schedule ``fn`` to run with a copy of the caller's context."""
        return super().submit(bind_context(fn), *args, **kwargs)


@cache
def _hostname() -> str:
    """Return the host name, looked up once.

    ``socket.gethostname()`` can be slow on some systems and the value does
    not change while the process runs, so it must not be queried per record.
    """
    return socket.gethostname()


def get_log_context() -> dict[str, Any]:
    """Return a copy of the active context, with defaults filled in.

    The context of the current thread or task is laid over the process-wide
    fields from ``setup_logging(context=...)``. Defaults are ``"-"`` for
    ``user_id``, ``session_id`` and ``request_id``, plus the cached host
    name, the ``APP_ENV`` environment variable (``"dev"`` if unset) and the
    process id. ``APP_ENV`` and the process id are read on
    every call because they are cheap and may change (for example after a
    ``fork``).
    """
    context = {**_base_context, **(_log_context.get() or {})}
    context.setdefault("user_id", "-")
    context.setdefault("session_id", "-")
    context.setdefault("request_id", "-")
    context.setdefault("hostname", _hostname())
    context.setdefault("env", os.getenv("APP_ENV", "dev"))
    context.setdefault("pid", os.getpid())
    return context


_REQUEST_FIELDS = ("user_id", "session_id", "request_id")
_HOST_FIELDS = ("hostname", "env", "pid")
_TRACE_FIELDS = ("trace_id", "span_id")


def _is_unset(value: Any) -> bool:
    """Return whether a context value is a placeholder rather than real data."""
    return value is None or (isinstance(value, str) and value in ("", "-"))


class SmartFieldFormatter(colorlog.ColoredFormatter):  # type: ignore[misc,unused-ignore]
    """Colour formatter that builds a compact ``%(ctxlogkit_context)s`` field.

    The field lists the request fields (``user_id``, ``session_id``,
    ``request_id``), then, if ``show_host_fields`` is true, ``hostname``,
    ``env`` and ``pid``, then, if ``show_trace_fields`` is true, the
    OpenTelemetry ``trace_id`` and ``span_id``, then every other field from
    the context or ``extra=``, each as ``[key=value]``. Values that are unset (``None``,
    empty or ``"-"``) are left out, so records without context carry no
    placeholder text. A non-empty field starts with a space, so layouts put
    it straight after the preceding text and get no double space without it.

    Args:
        *args: Passed to :class:`colorlog.ColoredFormatter`.
        show_host_fields: Include ``hostname``, ``env`` and ``pid``.
        show_trace_fields: Include ``trace_id`` and ``span_id``.
        **kwargs: Passed to :class:`colorlog.ColoredFormatter`.
    """

    def __init__(
        self,
        *args: Any,
        show_host_fields: bool = True,
        show_trace_fields: bool = True,
        **kwargs: Any,
    ) -> None:
        """Create the formatter."""
        super().__init__(*args, **kwargs)
        self._show_host_fields = show_host_fields
        self._show_trace_fields = show_trace_fields

    def _context_text(self, record: logging.LogRecord) -> str:
        """Return the ``[key=value]`` text for the context fields of ``record``."""
        known = _REQUEST_FIELDS + _HOST_FIELDS + _TRACE_FIELDS
        names = list(_REQUEST_FIELDS)
        if self._show_host_fields:
            names.extend(_HOST_FIELDS)
        if self._show_trace_fields:
            names.extend(_TRACE_FIELDS)
        names.extend(
            name
            for name in record.__dict__
            if name not in _STANDARD_RECORD_ATTRIBUTES
            and name not in _INTERNAL_FIELDS
            and name not in known
        )
        parts = []
        for name in names:
            value = getattr(record, name, None)
            if not _is_unset(value):
                parts.append(f"[{name}={value}]")
        return "".join(f" {part}" for part in parts)

    def format(self, record: logging.LogRecord) -> str:
        """Format ``record`` after adding the ``%(ctxlogkit_context)s`` field to it."""
        record.ctxlogkit_context = self._context_text(record)
        if not hasattr(record, "ctxlogkit_emoji"):
            record.ctxlogkit_emoji = ""
        try:
            return str(super().format(record))
        finally:
            # The record is shared with the other handlers. Leaving the text
            # layout's helper field behind would leak it into JSON output.
            delattr(record, "ctxlogkit_context")


def _build_console_formatter(
    stream: IO[str] | None = None, show_host_fields: bool = False
) -> SmartFieldFormatter:
    """Return the coloured, verbose formatter used for console output.

    Colour is switched off automatically when ``stream`` is not a terminal,
    when the ``NO_COLOR`` environment variable is set, or when ``TERM`` is
    ``dumb``. Setting ``FORCE_COLOR`` turns it back on, for example for CI
    systems that render ANSI colours although their output is piped.

    Args:
        stream: The stream the formatted text is written to, used to detect
            whether it is a terminal. ``None`` skips that check.
        show_host_fields: Show ``hostname``, ``env`` and ``pid``. They are
            off by default on the console, where they rarely change.

    Trace ids are never shown on the console: they are long, and they are
    for finding a record in a log store, which reads the file or JSON.
    """
    return SmartFieldFormatter(
        fmt=f"%({COLOUR_TIMESTAMP})s%(asctime)s%(reset)s "
        "[%(log_color)s%(levelname)s%(ctxlogkit_emoji)s%(reset)s] "
        f"[%({COLOUR_MODULE_NAME})s%(name)s%(reset)s] "
        f"%({COLOUR_FILENAME})s%(filename)s%(reset)s::"
        f"%({COLOUR_FUNCTION})s%(funcName)s%(reset)s():"
        f"%({COLOUR_LINENO})s%(lineno)d%(reset)s"
        f"%({COLOUR_CONTEXT_LABEL})s%(ctxlogkit_context)s%(reset)s - "
        "%(log_color)s%(message)s%(reset)s",
        datefmt=DATE_FORMAT,
        log_colors=_LEVEL_COLOURS,
        secondary_log_colors={"message": _LEVEL_COLOURS},
        style="%",
        reset=True,
        stream=stream,
        no_color=os.environ.get("TERM") == "dumb",
        show_host_fields=show_host_fields,
        show_trace_fields=False,
    )


class ContextFilter(logging.Filter):
    """Copy the active log context and a level emoji onto every record.

    Values already present on the record (for example those supplied through
    ``extra=`` or by :class:`ContextualLoggerAdapter`) take precedence over
    the global context.

    When ``opentelemetry-api`` is installed and a span is active, the record
    also gets ``trace_id`` (32 hex digits) and ``span_id`` (16 hex digits),
    so log lines can be matched to traces.

    Args:
        use_emoji: Set ``record.ctxlogkit_emoji`` to the level's emoji (preceded by a
            space, so that it lines up after the level name). When false the
            field is empty.
        trace_ids: Add the OpenTelemetry trace and span ids.
    """

    def __init__(self, use_emoji: bool = True, trace_ids: bool = True) -> None:
        """Create the filter, optionally without level emoji or trace ids."""
        super().__init__()
        self._use_emoji = use_emoji
        self._trace_ids = trace_ids and otel_trace is not None

    def filter(self, record: logging.LogRecord) -> bool:
        """Add the context fields and emoji to ``record`` and accept it."""
        context = get_log_context()
        for k, v in context.items():
            if not hasattr(record, k):
                setattr(record, k, v)
        if self._trace_ids:
            span_context = otel_trace.get_current_span().get_span_context()
            if span_context.is_valid:
                if not hasattr(record, "trace_id"):
                    record.trace_id = f"{span_context.trace_id:032x}"
                if not hasattr(record, "span_id"):
                    record.span_id = f"{span_context.span_id:016x}"
        record.ctxlogkit_emoji = (
            f" {_LEVEL_EMOJI[record.levelname]}"
            if self._use_emoji and record.levelname in _LEVEL_EMOJI
            else ""
        )
        return True


DEFAULT_REDACT_KEYS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "cookie",
)
"""Field names worth masking in most applications, for ``redact_keys=``."""


class RedactionFilter(logging.Filter):
    """Mask secrets in a record's extra fields and, optionally, in its message.

    Fields are the attributes added through ``extra=``, a
    :class:`ContextualLoggerAdapter` or the global context. A field is masked
    when its name contains any of ``keys``, compared case-insensitively, so
    ``"token"`` also masks ``access_token``. Dictionaries, lists and tuples
    inside a field are searched too, on a copy, so the caller's objects are
    never modified. Masking is idempotent, which makes it safe for a record to
    pass through the filter once per handler.

    Message arguments are searched the same way, so the password in
    ``logger.info("login %s", {"password": "x"})`` is masked. A secret passed
    as a plain string argument has no name to match, so only ``patterns``
    can catch it. Message text is only touched when ``patterns`` are given.
    Tracebacks are not searched.

    Args:
        keys: Field names to mask, for example :data:`DEFAULT_REDACT_KEYS`.
        patterns: Regular expressions, as strings or compiled patterns, whose
            matches are replaced by ``mask`` in the message.
        mask: Replacement text.
    """

    def __init__(
        self,
        keys: Iterable[str] = (),
        patterns: Iterable[str | re.Pattern[str]] = (),
        mask: str = "***",
    ) -> None:
        """Create the filter."""
        super().__init__()
        self._keys = tuple(key.lower() for key in keys)
        self._patterns = tuple(re.compile(p) if isinstance(p, str) else p for p in patterns)
        self._mask = mask

    def _is_secret(self, name: object) -> bool:
        """Return whether a field called ``name`` must be masked."""
        lowered = str(name).lower()
        return any(key in lowered for key in self._keys)

    def _clean(self, value: Any) -> Any:
        """Return ``value`` with secret entries of nested containers masked."""
        if isinstance(value, dict):
            return {
                k: self._mask if self._is_secret(k) else self._clean(v) for k, v in value.items()
            }
        if isinstance(value, tuple) and hasattr(value, "_fields"):  # a namedtuple
            return type(value)(
                *(
                    self._mask if self._is_secret(field) else self._clean(item)
                    for field, item in zip(value._fields, value, strict=True)
                )
            )
        if isinstance(value, (list, tuple)):
            items = [self._clean(v) for v in value]
            try:
                return type(value)(items)
            except TypeError:  # a subclass with its own constructor signature
                return tuple(items) if isinstance(value, tuple) else items
        return value

    def filter(self, record: logging.LogRecord) -> bool:
        """Mask ``record`` in place and accept it.

        The filter never raises: a field that cannot be searched is masked as
        a whole, and message arguments that cannot be searched are dropped
        from the message, because logging must not crash the application.
        """
        if self._keys and record.args:
            try:
                record.args = self._clean(record.args)
            except Exception:
                record.msg = f"{record.msg} [arguments hidden: redaction failed]"
                record.args = None
        if self._patterns:
            try:
                message = record.getMessage()
            except Exception:
                message = None  # formatting fails later anyway, and logging reports it
            if message is not None:
                redacted = message
                for pattern in self._patterns:
                    redacted = pattern.sub(self._mask, redacted)
                if redacted != message:
                    record.msg = redacted
                    record.args = None
        for name, value in list(record.__dict__.items()):
            if name in _STANDARD_RECORD_ATTRIBUTES or name in _INTERNAL_FIELDS:
                continue
            if self._is_secret(name):
                record.__dict__[name] = self._mask
                continue
            try:
                record.__dict__[name] = self._clean(value)
            except Exception:
                record.__dict__[name] = self._mask
        return True


class ContextualLoggerAdapter(_AdapterBase):
    """Logger adapter that attaches context fields to every record.

    Fields come from three layers, lowest precedence first: the global
    context (:func:`set_log_context`), the adapter's own fields (added with
    :meth:`with_context`) and any ``extra=`` passed to the logging call.

    Args:
        logger: The logger to wrap.
        extra: Optional fields private to this adapter.
    """

    def __init__(self, logger: logging.Logger, extra: Mapping[str, Any] | None = None) -> None:
        """Wrap ``logger``, optionally with fields private to this adapter.

        Raises:
            ValueError: If a field name clashes with a :class:`logging.LogRecord`
                attribute.
        """
        fields = dict(extra or {})
        _check_context_keys(fields)
        super().__init__(logger, fields)

    def process(
        self, msg: Any, kwargs: MutableMapping[str, Any]
    ) -> tuple[Any, MutableMapping[str, Any]]:
        """Merge the context layers into ``kwargs["extra"]``."""
        extra = get_log_context()
        extra.update(self.extra or {})
        extra.update(kwargs.get("extra") or {})
        kwargs["extra"] = extra
        return msg, kwargs

    def with_context(self, **context: Any) -> ContextualLoggerAdapter:
        """Return a new adapter with extra fields, leaving this one untouched.

        The global context is not modified, so the fields apply only to
        records logged through the returned adapter::

            log.with_context(user_id="bob").info("only this line is bob's")
            log.info("this line is not")

        Args:
            **context: Fields to add to, or override on, this adapter's fields.

        Returns:
            A new :class:`ContextualLoggerAdapter` on the same logger.
        """
        return ContextualLoggerAdapter(self.logger, {**(self.extra or {}), **context})


class _QueueHandler(QueueHandler):
    """Queue handler that hands records over without losing information.

    :class:`logging.handlers.QueueHandler` formats the record and drops
    ``exc_info``, which would move tracebacks into the message and out of the
    JSON ``exc_info`` field. This subclass only resolves the message
    arguments, so the listener's handlers format the record as usual.
    """

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        """Return a copy of ``record`` with ``msg`` and ``args`` already merged."""
        record = copy.copy(record)
        record.msg = record.getMessage()
        record.args = None
        return record


# Listeners that own the real handlers of loggers configured with ``use_queue``.
_listeners: dict[str, QueueListener] = {}
_atexit_registered = False


def _stop_listener(logger: logging.Logger) -> None:
    """Stop the listener of ``logger``, if any, after it has handled queued records."""
    listener = _listeners.pop(logger.name, None)
    if listener is not None:
        listener.stop()
        for handler in listener.handlers:
            handler.close()


def _reset_logger(logger: logging.Logger) -> None:
    """Remove and close the handlers ``logger`` has.

    Closing matters for file handlers: dropping them without closing leaks
    open file descriptors every time logging is reconfigured. A queue
    listener is stopped, and so flushed, after the logger stops feeding it.
    """
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    _stop_listener(logger)
    _release_hooks(logger.name)


# Hooks installed by ``capture_exceptions`` and ``capture_warnings``: for each
# kind, the logger that owns it, our hook, and what was there before.
_hooks: dict[str, tuple[str, Any, Any]] = {}

_HOOK_ATTRIBUTES: dict[str, tuple[Any, str]] = {
    "excepthook": (sys, "excepthook"),
    "threading": (threading, "excepthook"),
    "warnings": (warnings, "showwarning"),
}


def _install_hook(kind: str, logger: logging.Logger, hook: Any) -> Any:
    """Install ``hook`` for ``kind`` on behalf of ``logger`` and return the original."""
    owner, attribute = _HOOK_ATTRIBUTES[kind]
    original = _hooks[kind][2] if kind in _hooks else getattr(owner, attribute)
    setattr(owner, attribute, hook)
    _hooks[kind] = (logger.name, hook, original)
    return original


def _release_hooks(logger_name: str) -> None:
    """Put back the hooks that ``logger_name`` installed, unless someone replaced them."""
    for kind, (name, hook, original) in list(_hooks.items()):
        if name != logger_name:
            continue
        owner, attribute = _HOOK_ATTRIBUTES[kind]
        if getattr(owner, attribute) is hook:
            setattr(owner, attribute, original)
        del _hooks[kind]


def _capture_exceptions(logger: logging.Logger) -> None:
    """Log uncaught exceptions of the main thread and of other threads through ``logger``."""
    original_excepthook: Callable[..., Any] = sys.excepthook

    def excepthook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            original_excepthook(exc_type, exc, tb)
            return
        logger.critical("Uncaught exception", exc_info=(exc_type, exc, tb))

    original_excepthook = _install_hook("excepthook", logger, excepthook)

    def thread_excepthook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "unknown"
        logger.critical(
            "Uncaught exception in thread %s",
            name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),  # type: ignore[arg-type]
        )

    _install_hook("threading", logger, thread_excepthook)


def _capture_warnings(logger: logging.Logger) -> None:
    """Log :mod:`warnings` through ``logger`` instead of printing them."""
    original_showwarning: Callable[..., Any] = warnings.showwarning

    def showwarning(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: IO[str] | None = None,
        line: str | None = None,
    ) -> None:
        if file is not None:  # an explicit destination, as logging.captureWarnings does
            original_showwarning(message, category, filename, lineno, file, line)
            return
        logger.warning("%s:%s: %s: %s", filename, lineno, category.__name__, message)

    original_showwarning = _install_hook("warnings", logger, showwarning)


def shutdown_logging() -> None:
    """Flush and stop the background logging of every ``use_queue`` logger.

    Records still waiting in a queue are written, then the listener threads
    stop and their handlers are closed. The affected loggers are left without
    handlers. It is safe to call more than once, and it runs automatically
    when the interpreter exits, so call it explicitly only when you need the
    output to be complete at a particular point, for example before
    ``os._exit()`` or before reading a log file.
    """
    for name in list(_listeners):
        _reset_logger(logging.getLogger(name))


if JsonFormatter is not None:

    class _CtxlogkitJsonFormatter(JsonFormatter):  # type: ignore[misc,unused-ignore]
        """JSON formatter with a stable field set and order.

        python-json-logger 2.x and later versions differ in the order of the
        fields and in which ones they skip, so both are normalised here.
        """

        def process_log_record(self, log_record: dict[str, Any]) -> dict[str, Any]:
            for key in _JSON_INTERNAL_FIELDS:
                log_record.pop(key, None)
            ordered = {k: log_record[k] for k in _JSON_LEADING_FIELDS if k in log_record}
            ordered.update(log_record)
            processed: dict[str, Any] = super().process_log_record(ordered)
            return processed


def _build_json_formatter() -> logging.Formatter:
    """Return the JSON formatter for JSON file and console output.

    Each record has ``timestamp`` (ISO 8601 with UTC offset), ``level``,
    ``logger`` and ``message``, followed by the context fields and, for
    exceptions, ``exc_info``.

    Raises:
        ImportError: If ``python-json-logger`` is not installed.
    """
    if JsonFormatter is None:
        raise ImportError("JSON output needs 'python-json-logger': pip install python-json-logger")
    return _CtxlogkitJsonFormatter(
        JSON_FORMAT,
        datefmt=JSON_DATE_FORMAT,
        rename_fields=_JSON_FIELD_NAMES,
        json_ensure_ascii=False,
    )


def _prepare_log_file(path: str, overwrite: bool) -> None:
    """Create the parent directory of ``path`` and optionally truncate the file."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    if overwrite:
        open(path, "w", encoding="utf-8").close()


_LOG_FORMATS = ("pretty", "compact", "json", "auto")
_ROTATIONS = ("size", "time")


def _rotating_file_handler(
    path: str, rotation: str, max_bytes: int, backup_count: int
) -> RotatingFileHandler | TimedRotatingFileHandler:
    """Return a UTF-8 file handler that rotates by size or at midnight."""
    if rotation == "time":
        return TimedRotatingFileHandler(
            path, when="midnight", backupCount=backup_count, encoding="utf-8"
        )
    return RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")


def _resolve_environment(
    to_file: bool | None,
    file_path: str | None,
    level: str | None,
    mode: str | None,
    use_json: bool | None,
    console_stream: IO[str],
) -> tuple[bool, str | None, str, str, bool]:
    """Fill the arguments that were not given from the environment.

    An argument that was passed explicitly (anything but ``None``) always wins
    over ``LOG_LEVEL``, ``LOG_FORMAT`` and ``LOG_FILE``. ``LOG_FORMAT`` is
    ignored as soon as ``mode`` or ``use_json`` is given.

    Returns:
        ``(to_file, file_path, level, mode, use_json)`` with no ``None`` left,
        except ``file_path``, which stays ``None`` only if it was never set.

    Raises:
        ValueError: If ``LOG_FORMAT`` is not one of ``pretty``, ``compact``,
            ``json`` or ``auto``.
    """
    env_file = os.environ.get("LOG_FILE") or None
    if to_file is None:
        to_file = env_file is not None
    if file_path is None:
        file_path = env_file or "app.log"
    if level is None:
        level = os.environ.get("LOG_LEVEL") or "INFO"

    if mode is None and use_json is None:
        log_format = (os.environ.get("LOG_FORMAT") or "pretty").strip().lower()
        if log_format not in _LOG_FORMATS:
            raise ValueError(
                f"LOG_FORMAT must be one of {', '.join(_LOG_FORMATS)}, got {log_format!r}"
            )
        if log_format == "auto":
            log_format = "pretty" if _is_tty(console_stream) else "json"
        mode = "compact" if log_format == "compact" else "verbose"
        use_json = log_format == "json"
    return to_file, file_path, level, mode or "verbose", bool(use_json)


def _is_tty(stream: IO[str]) -> bool:
    """Return whether ``stream`` is an interactive terminal."""
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def setup_logging(
    name: str | None = None,
    overwrite: bool = False,
    to_console: bool = True,
    to_file: bool | None = None,
    file_path: str | None = None,
    to_json_file: bool = False,
    json_file_path: str | None = "app.json.log",
    to_syslog: bool = False,
    level: str | None = None,
    console_level: str | None = None,
    file_level: str | None = None,
    json_level: str | None = None,
    syslog_level: str | None = None,
    mode: str | None = None,
    use_json: bool | None = None,
    rotation: str = "size",
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 2,
    context: dict[str, Any] | None = None,
    propagate: bool = False,
    syslog_address: tuple[str, int] | str = ("localhost", 514),
    syslog_facility: int = SysLogHandler.LOG_USER,
    console_stream: IO[str] | None = None,
    use_emoji: bool = True,
    use_queue: bool = False,
    redact_keys: Iterable[str] | None = None,
    redact_patterns: Iterable[str | re.Pattern[str]] | None = None,
    show_host_fields: bool = False,
    trace_ids: bool = True,
    levels: Mapping[str, str | int] | None = None,
    capture_exceptions: bool = False,
    capture_warnings: bool = False,
) -> logging.Logger:
    """Configure and return a logger with console, file, JSON and syslog output.

    The function is idempotent: calling it again for the same logger replaces
    the handlers installed by the previous call (closing the old handlers)
    instead of adding to them.

    The :class:`ContextFilter` is attached to each handler rather than to the
    logger. Logger-level filters are skipped for records that propagate up
    from child loggers (``logging.getLogger("name.child")``), whereas handler
    filters see every record the handler emits.

    Arguments left as ``None`` fall back to the environment variables
    ``LOG_LEVEL``, ``LOG_FORMAT`` and ``LOG_FILE`` (see ``level``, ``mode``,
    ``use_json``, ``to_file`` and ``file_path``). An explicit argument always
    overrides the environment.

    Args:
        name: Logger name. ``None`` configures the root logger.
        overwrite: Truncate the plain-text and JSON log files when logging is
            set up instead of appending to them.
        to_console: Log to the console (see ``console_stream``).
        to_file: Log to ``file_path``. Defaults to true when the ``LOG_FILE``
            environment variable is set, otherwise false.
        file_path: Path of the plain-text log file. Defaults to ``LOG_FILE``,
            then to ``"app.log"``.
        to_json_file: Log JSON lines to ``json_file_path``.
        json_file_path: Path of the JSON log file.
        to_syslog: Log to syslog (see ``syslog_address``).
        level: Default level name for every handler. Defaults to ``LOG_LEVEL``,
            then to ``"INFO"``.
        console_level: Console level, defaulting to ``level``.
        file_level: File level, defaulting to ``level``.
        json_level: JSON file level, defaulting to ``level``.
        syslog_level: Syslog level, defaulting to ``level``.
        mode: ``"verbose"`` (coloured, with source location and context) or
            ``"compact"`` (``[LEVEL] message``) console layout. Ignored when
            ``use_json`` is true.
        use_json: Write JSON lines to the console instead of the text layout.
            When neither ``mode`` nor ``use_json`` is given, ``LOG_FORMAT``
            chooses the layout: ``pretty`` (the default), ``compact``,
            ``json``, or ``auto`` for pretty output on a terminal and JSON
            otherwise.
        rotation: ``"size"`` or ``"time"`` (at midnight) rotation of the
            plain-text and JSON log files.
        max_bytes: Rotation size for size-based rotation.
        backup_count: Number of rotated files to keep.
        context: Process-wide context fields, seen by every thread and task
            underneath their own context (see :func:`set_log_context`).
            Passing it replaces the fields of an earlier call; ``{}`` clears
            them. ``None`` leaves them as they are.
        propagate: Whether records also reach the handlers of parent loggers.
            Defaults to ``False`` because this function installs its own
            handlers, and propagating would duplicate every record when an
            ancestor (often the root logger) has handlers too.
        syslog_address: Syslog server as a ``(host, port)`` tuple (UDP) or the
            path of a Unix domain socket such as ``"/dev/log"``.
        syslog_facility: Syslog facility, for example
            ``logging.handlers.SysLogHandler.LOG_LOCAL0``.
        console_stream: Stream for console output, for example ``sys.stderr``.
            Defaults to ``sys.stdout`` as it is when this function is called.
            Console colour is disabled when the stream is not a terminal, when
            ``NO_COLOR`` is set or ``TERM`` is ``dumb``, unless ``FORCE_COLOR``
            is set.
        use_emoji: Show a level emoji after the level name in the verbose
            console layout. Set it to false for terminals and log viewers
            that render emoji badly.
        use_queue: Hand records to a background thread through a queue, so
            that slow handlers (files, syslog) do not block the code that logs.
            The queue is unbounded. Records are written when the thread gets
            to them, so call :func:`shutdown_logging` to wait for the queue to
            drain. That happens automatically at interpreter exit.
        redact_keys: Field names to mask in every handler's output, for
            example :data:`DEFAULT_REDACT_KEYS`. See :class:`RedactionFilter`.
        redact_patterns: Regular expressions whose matches are masked in the
            message text.
        show_host_fields: Show ``hostname``, ``env`` and ``pid`` in the
            verbose console layout. The plain-text file and syslog always show
            them, and JSON always includes them.
        trace_ids: Add ``trace_id`` and ``span_id`` from the active
            OpenTelemetry span, when ``opentelemetry-api`` is installed. They
            appear in the file, syslog and JSON outputs, not on the console.
        levels: Levels for other loggers, usually noisy libraries, for
            example ``{"urllib3": "WARNING"}``. Each named logger gets that
            level wherever its records go.
        capture_exceptions: Log uncaught exceptions, in the main thread and in
            other threads, at CRITICAL level with their traceback through this
            logger, in place of Python's printout. ``KeyboardInterrupt`` is left
            to Python. Calling ``setup_logging()`` again for this logger
            without it restores the previous hooks.
        capture_warnings: Log :mod:`warnings` at WARNING level through this
            logger, in place of printing them to ``stderr``.

    Returns:
        The configured :class:`logging.Logger`.

    Raises:
        ImportError: If JSON output is requested but ``python-json-logger`` is
            not installed.
        ValueError: If ``LOG_FORMAT`` or ``rotation`` holds an unknown value,
            or a ``context`` field name clashes with a
            :class:`logging.LogRecord` attribute.
    """
    if rotation not in _ROTATIONS:
        raise ValueError(f"rotation must be one of {', '.join(_ROTATIONS)}, got {rotation!r}")
    if context is not None:
        _check_context_keys(context)
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)  # set to DEBUG globally; control per handler
    _reset_logger(logger)
    logger.propagate = propagate

    if context is not None:
        _base_context.clear()
        _base_context.update(context)

    stream = console_stream if console_stream is not None else sys.stdout
    to_file, file_path, level, mode, use_json = _resolve_environment(
        to_file, file_path, level, mode, use_json, stream
    )
    if use_json:
        formatter = _build_json_formatter()
    elif mode == "compact":
        formatter = logging.Formatter(COMPACT_FORMAT, datefmt=DATE_FORMAT)
    else:
        formatter = _build_console_formatter(stream, show_host_fields)

    handlers: list[logging.Handler] = []

    if to_console:
        console_handler = logging.StreamHandler(stream)
        console_handler.setLevel((console_level or level).upper())
        console_handler.setFormatter(formatter)
        handlers.append(console_handler)

    if to_file and file_path:
        _prepare_log_file(file_path, overwrite)
        file_handler = _rotating_file_handler(file_path, rotation, max_bytes, backup_count)
        file_handler.setLevel((file_level or level).upper())
        file_formatter = SmartFieldFormatter(FILE_FORMAT, datefmt=DATE_FORMAT, no_color=True)
        file_handler.setFormatter(file_formatter)
        handlers.append(file_handler)

    if to_json_file and json_file_path:
        json_formatter = _build_json_formatter()
        _prepare_log_file(json_file_path, overwrite)
        json_handler = _rotating_file_handler(json_file_path, rotation, max_bytes, backup_count)
        json_handler.setLevel((json_level or level).upper())
        json_handler.setFormatter(json_formatter)
        handlers.append(json_handler)

    if to_syslog:
        syslog_handler = SysLogHandler(address=syslog_address, facility=syslog_facility)
        syslog_handler.setLevel((syslog_level or level).upper())
        syslog_formatter = SmartFieldFormatter(SYSLOG_FORMAT, no_color=True)
        syslog_handler.setFormatter(syslog_formatter)
        handlers.append(syslog_handler)

    filters: list[logging.Filter] = [ContextFilter(use_emoji=use_emoji, trace_ids=trace_ids)]
    if redact_keys or redact_patterns:
        filters.append(RedactionFilter(redact_keys or (), redact_patterns or ()))
    if use_queue:
        _start_queue(logger, handlers, filters)
    else:
        for handler in handlers:
            for log_filter in filters:
                handler.addFilter(log_filter)
            logger.addHandler(handler)

    for other_name, other_level in (levels or {}).items():
        logging.getLogger(other_name).setLevel(
            other_level.upper() if isinstance(other_level, str) else other_level
        )
    if capture_exceptions:
        _capture_exceptions(logger)
    if capture_warnings:
        _capture_warnings(logger)

    return logger


def _start_queue(
    logger: logging.Logger, handlers: list[logging.Handler], filters: list[logging.Filter]
) -> None:
    """Route ``logger`` through a queue drained by a listener thread owning ``handlers``.

    The filters run on the queue handler, that is in the thread that logs.
    The listener thread has no access to that thread's context, and secrets
    are masked before a record is queued.
    """
    global _atexit_registered
    log_queue: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()
    queue_handler = _QueueHandler(log_queue)
    for log_filter in filters:
        queue_handler.addFilter(log_filter)
    listener = QueueListener(log_queue, *handlers, respect_handler_level=True)
    listener.start()
    _listeners[logger.name] = listener
    logger.addHandler(queue_handler)
    if not _atexit_registered:
        atexit.register(shutdown_logging)
        _atexit_registered = True


def log_exception(logger: LoggerLike, msg: str) -> None:
    """Log ``msg`` at ERROR level with the current exception's traceback.

    Call it from inside an ``except`` block. It is a thin wrapper around
    :meth:`logging.Logger.exception`. The record carries the caller's file,
    function and line, not this function's.
    """
    logger.exception(msg, stacklevel=2)


def setup_syslog_logger(
    name: str = "myapp", level: str = "INFO", address: tuple[str, int] = ("localhost", 514)
) -> logging.Logger:
    """Return a logger that only writes to syslog at ``address``.

    .. deprecated::
        Use ``setup_logging(name, to_console=False, to_syslog=True,
        syslog_address=address)`` instead. This function is a thin wrapper
        around it and will be removed in a future release.

    Args:
        name: Logger name.
        level: Level name for the logger.
        address: ``(host, port)`` of the syslog server.
    """
    warnings.warn(
        "setup_syslog_logger() is deprecated, use "
        "setup_logging(to_console=False, to_syslog=True, syslog_address=...)",
        DeprecationWarning,
        stacklevel=2,
    )
    return setup_logging(
        name=name, to_console=False, to_syslog=True, level=level, syslog_address=address
    )


class _Duration:
    """Timer returned by :func:`log_duration`: a decorator and a context manager."""

    def __init__(self, logger: LoggerLike, level: int, name: str | None) -> None:
        self._logger = logger
        self._level = level
        self._name = name
        self._starts: list[float] = []

    def _emit(self, label: str, failed: bool, start: float, stacklevel: int) -> None:
        duration = time.perf_counter() - start
        outcome = "failed after" if failed else "took"
        self._logger.log(
            self._level,
            "%s %s %.4f seconds",
            label,
            outcome,
            duration,
            stacklevel=stacklevel + 1,
        )

    def __call__(self, func: Callable[P, R]) -> Callable[P, R]:
        """Decorate ``func``, a plain or an ``async`` function."""
        label = self._name or func.__name__
        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                start = time.perf_counter()
                failed = False
                try:
                    return await func(*args, **kwargs)
                except BaseException:
                    failed = True
                    raise
                finally:
                    # stacklevel=2 attributes the record to the code that called
                    # the decorated function rather than to this wrapper.
                    self._emit(label, failed, start, stacklevel=2)

            return async_wrapper  # type: ignore[return-value]

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            start = time.perf_counter()
            failed = False
            try:
                return func(*args, **kwargs)
            except BaseException:
                failed = True
                raise
            finally:
                self._emit(label, failed, start, stacklevel=2)

        return wrapper

    def __enter__(self) -> None:
        """Start timing a ``with`` block."""
        self._starts.append(time.perf_counter())

    def __exit__(self, exc_type: type[BaseException] | None, *rest: object) -> None:
        """Log how long the block took, attributed to the ``with`` statement."""
        self._emit(self._name or "block", exc_type is not None, self._starts.pop(), stacklevel=2)


def log_duration(logger: LoggerLike, level: str = "info", name: str | None = None) -> _Duration:
    """Log how long a function, or a ``with`` block, takes.

    Use it as a decorator, on plain and ``async`` functions, or as a context
    manager::

        @log_duration(logger)
        async def fetch(): ...        # "fetch took 0.2500 seconds"

        with log_duration(logger, name="import"):
            run_import()              # "import took 1.2000 seconds"

    The duration is measured with :func:`time.perf_counter`, a monotonic clock,
    and is logged even when the code raises, as ``failed after`` (the
    exception is re-raised unchanged). For a coroutine function the time runs
    until the coroutine finishes, not until it is created. The record carries
    the location of the call, or of the ``with`` statement.

    Args:
        logger: Logger, or adapter, used for the message.
        level: Level name for the message, for example ``"debug"``. It is
            checked when ``log_duration`` is called, not on the first use.
        name: Label for the message. Defaults to the function's name, or to
            ``"block"`` for a ``with`` block.

    Returns:
        An object that is both a decorator and a context manager.

    Raises:
        ValueError: If ``level`` is not a known logging level name.
    """
    numeric_level = logging.getLevelName(level.upper())
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unknown logging level: {level!r}")
    return _Duration(logger, numeric_level, name)


class _TqdmStream:
    """Stream that prints through ``tqdm.write`` so log lines do not break a bar."""

    def __init__(self, stream: IO[str]) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        tqdm.write(text, file=self._stream, end="")
        return len(text)

    def flush(self) -> None:
        self._stream.flush()


@contextmanager
def _console_through_tqdm(logger: LoggerLike) -> Iterator[None]:
    """Route the console handlers of ``logger`` through ``tqdm.write`` for a while.

    Only the stream of each handler is swapped, so its level, filters
    (context, redaction) and formatter keep working.
    """
    base = logger.logger if isinstance(logger, logging.LoggerAdapter) else logger
    swapped: list[tuple[logging.StreamHandler[IO[str]], IO[str]]] = []
    for handler in base.handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(
            handler, logging.FileHandler
        ):
            original = handler.setStream(_TqdmStream(handler.stream))
            if original is not None:
                swapped.append((handler, original))
    try:
        yield
    finally:
        for handler, original in swapped:
            handler.setStream(original)


def tqdm_logging(
    iterable: Iterable[T],
    logger: LoggerLike,
    level: str = "info",
    every: int | None = None,
    desc: str | None = None,
) -> Iterator[T]:
    """Yield the items of ``iterable`` while reporting progress.

    When tqdm is installed a progress bar is shown, and records logged to
    the console through ``logger`` while it runs are printed above the bar
    instead of breaking it. Otherwise ``Progress: n/total`` is logged every
    ``every`` items and for the last one (``Progress: n`` if the iterable has
    no length, for example a generator, with a final ``Progress: n (done)``).

    Args:
        iterable: Any iterable to loop over.
        logger: Logger, or adapter, for the fallback progress messages and
            whose console output is kept clear of the bar.
        level: Name of the logger method used for those messages.
        every: Items between fallback messages. Defaults to a tenth of the
            length, so about ten messages, or to 100 without a length.
        desc: Label for the progress bar, and in place of ``Progress`` in the
            fallback messages.

    Yields:
        The items of ``iterable``, unchanged and in order.

    Raises:
        ValueError: If ``every`` is less than 1.
    """
    if every is not None and every < 1:
        raise ValueError(f"every must be at least 1, got {every}")
    if tqdm:
        with _console_through_tqdm(logger):
            yield from tqdm(iterable, **({"desc": desc} if desc else {}))
        return

    log = getattr(logger, level)
    label = desc or "Progress"
    total = len(iterable) if isinstance(iterable, Sized) else None
    step = every or (max(1, -(-total // 10)) if total is not None else 100)
    index = 0
    for index, item in enumerate(iterable, 1):
        if total is None:
            if index % step == 0:
                log("%s: %d", label, index)
        elif index % step == 0 or index == total:
            log("%s: %d/%d", label, index, total)
        yield item
    if total is None and index % step != 0:
        log("%s: %d (done)", label, index)


# Example usage
if __name__ == "__main__":
    base_logger = setup_logging(
        name=__name__,
        to_console=True,
        to_file=True,
        file_path="logs/example.log",
        to_json_file=True,
        json_file_path="logs/example.json",
        overwrite=True,
        level="DEBUG",
        mode="verbose",
        rotation="time",
        context={"user_id": "test_user"},
    )
    log = ContextualLoggerAdapter(base_logger)

    # Global context set for all following log entries
    set_log_context(user_id="test_user", session_id="abc123", request_id="req-001")

    log.debug("Debugging the log setup.")
    log.info("Info message.")

    # Per-message context override
    log.with_context(user_id="bob", session_id="xyz456").debug("This is Bob's debug")
    log.with_context(user_id="alice", session_id="xyz789").info("This is Alice's info")

    log.warning("Warning issued.")

    try:
        _ = 1 / 0
    except ZeroDivisionError:
        log_exception(log, "Division by zero error")

    @log_duration(log)
    def simulate_work() -> None:
        """Sleep for a second, so there is a duration to log."""
        time.sleep(1)

    simulate_work()

    for _ in tqdm_logging(range(5), logger=log):
        time.sleep(0.2)

    log.critical("Critical failure.")
