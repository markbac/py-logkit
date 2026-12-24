# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Added

- `RequestIdMiddleware` (ASGI) and `WSGIRequestIdMiddleware` (WSGI) set `request_id` in the log
  context for each request, from the `X-Request-ID` header or a new random id, and echo it in
  the response.
- `bind_context()` and `ContextThreadPoolExecutor` carry the log context into other threads.
- `setup_logging(capture_exceptions=True)` logs uncaught exceptions of every thread, and
  `capture_warnings=True` logs `warnings`, through the configured handlers.
- `setup_logging(levels={...})` sets the levels of other loggers, such as noisy libraries.
- OpenTelemetry `trace_id` and `span_id` on records logged inside a span, with the new `otel`
  extra. `trace_ids=False` turns them off.
- `log_duration` also works as a `with` block and takes `name=`.
- `log_context` also decorates functions, `async` ones included, and supports `async with`.
- `tqdm_logging(desc=...)` labels the bar and the fallback messages.

### Fixed

- `log_duration` on an `async def` timed only the creation of the coroutine, so it always logged
  about zero seconds. It now times the coroutine until it finishes.

- Redaction no longer crashes the logging call when a field holds a named tuple, or another
  container it cannot rebuild. The filter now never raises: a field it cannot search is masked
  as a whole.
- `log_duration` and `log_exception` records carry the caller's file, function and line instead
  of those of the helper inside ctxlogkit.
- `setup_logging(context=...)` fields now reach every thread. They form a process-wide layer under
  the per-thread context of `set_log_context`, instead of being set in the calling thread only.
- Context field names that clash with `LogRecord` attributes (`name`, `module`, `message`, ...)
  are refused with a `ValueError` where the context is set. Through an adapter they used to make
  every logging call raise `KeyError`.
- `rotation="time"` now applies to the JSON file as well as the plain-text file. An unknown
  `rotation` value raises `ValueError` instead of silently rotating by size.
- Application fields named `context` or `emoji` are no longer dropped from JSON output. The
  formatter's own helper fields are now called `ctxlogkit_context` and `ctxlogkit_emoji`.
- Text layouts no longer show a double space before ` - ` when a record has no context.
- The test suite reads files as UTF-8, so it passes on Windows.

### Changed

- The verbose console layout leaves out `hostname`, `env` and `pid`. Pass
  `show_host_fields=True` to show them. The plain-text file, syslog and JSON keep them.
- Text layouts show every context field, such as `[tenant=acme]`, not only the six built-in ones.
- Redaction also searches message arguments, so `logger.info("login %s", {"password": "x"})` is
  masked.
- With tqdm installed, `tqdm_logging` prints console records from the logger above the progress
  bar instead of breaking it. Without tqdm it logs about ten progress lines rather than one per
  item; `every=` sets the interval.

- **Breaking:** the project is renamed from `pylogkit` to `ctxlogkit`, for both the distribution
  and the import package. The old name on PyPI belongs to an unrelated project. Replace
  `from pylogkit import ...` with `from ctxlogkit import ...` (#44).

### Added

- `setup_logging()` accepts `syslog_address` (a `(host, port)` tuple or a Unix
  socket path such as `/dev/log`) and `syslog_facility`. Syslog lines now
  include the context fields (#12).
- `setup_logging(console_stream=...)` selects the console stream, for example
  `sys.stderr`. The default is still `sys.stdout` (#13).
- A full README: rationale, installation, quick start with real output
  samples, context fields, a reference table of every `setup_logging()`
  argument, colour and JSON behaviour, helpers and development setup. Tests
  run its examples and check that every argument is documented (#15).
- Tests for size and time rotation, directory creation, `log_exception`,
  thread isolation of the context, the `context=` argument, the module demo
  and the behaviour without each optional dependency. Coverage is now 96%, and
  `pytest --cov` fails below 90% (#16).
- GitHub Actions workflow: ruff lint and format checks, mypy, tests on Python
  3.10 to 3.14, tests without the optional extras and with python-json-logger
  2.0.7, and a job that builds the sdist and wheel, runs `twine check` and
  imports the wheel from a clean environment. Ruff (pycodestyle, pyflakes,
  isort, pep8-naming, pyupgrade, bugbear and pydocstyle) and mypy are
  configured in `pyproject.toml` (#17).
- The package is fully type annotated, ships a PEP 561 `py.typed` marker and
  is checked with `mypy --strict` in CI. A CI step checks that the wheel
  contains the marker (#19).
- The version is single-sourced in `pylogkit/_version.py` and exposed as
  `pylogkit.__version__`. A release workflow builds and checks the
  distribution when a `v*` tag is pushed, verifies that the tag matches the
  version, and creates a GitHub release. The process is documented in
  `docs/releasing.md`. Publishing to PyPI is deliberately left out until the
  distribution name is settled (#20).
- `setup_logging(use_emoji=...)` turns the level emoji in the verbose console
  layout off (#25).
- `log_context(**fields)` is a context manager that adds fields to the log
  context for a `with` block and restores the previous context on exit,
  including on exceptions (#21).
- `setup_logging()` reads `LOG_LEVEL`, `LOG_FORMAT` (`pretty`, `compact`,
  `json` or `auto`) and `LOG_FILE` when the matching arguments are not passed.
  Explicit arguments always override the environment (#22).
- `setup_logging(use_queue=True)` hands records to a background thread through
  a queue, so slow handlers do not block the caller, with `shutdown_logging()`
  to flush and stop it. It also runs at interpreter exit (#23).
- `setup_logging(redact_keys=..., redact_patterns=...)` masks secrets in extra
  and context fields and in message text for every handler, and
  `RedactionFilter` and `DEFAULT_REDACT_KEYS` are exported. Redaction is off
  by default (#24).
- Architecture documentation in `docs/architecture.md`, with Mermaid diagrams
  of the package layout, the life of a log record, context layering and the
  queue path, plus the design decisions behind them. Tests keep it linked,
  valid and in step with the public API (#56).

### Changed

- `setup_logging()` gains a `propagate` argument that defaults to `False`, so
  records are no longer emitted a second time by handlers on ancestor loggers.
  Pass `propagate=True` for the previous behaviour (#5).
- Requesting JSON output (`use_json=True` or `to_json_file=True`) without
  python-json-logger installed now raises `ImportError` with an install hint
  instead of silently doing nothing (#6).
- `log_duration()` validates `level` when the decorator is created and raises
  `ValueError` for unknown level names, instead of failing with
  `AttributeError` on the first call (#9).
- Internal tidy-up with no behaviour change: the coloured console formatter is
  built by one helper, level colours are defined once, format strings and the
  date format are module constants, and the remaining public functions and
  classes have docstrings (#10).
- The host name is looked up once and cached instead of calling
  `socket.gethostname()` for every log record (#11).
- Console colour is now disabled automatically when the stream is not a
  terminal, when `NO_COLOR` is set or when `TERM=dumb`. `FORCE_COLOR` turns it
  back on, which CI systems that render ANSI colours can use. Piped output
  therefore no longer contains escape codes (#13).
- All packaging metadata now lives in `pyproject.toml` (PEP 621), with project
  URLs, a licence expression, classifiers and a readme. The minimum Python
  version is raised from 3.7 to 3.10 (#14).
- python-json-logger and tqdm are now optional extras: `pip install
  "pylogkit[json]"`, `"pylogkit[progress]"` or `"pylogkit[all]"`. Only
  colorlog is installed by default. Use `pip install -e ".[all,dev]"` for
  development (#14).
- The code is formatted with `ruff format` and annotations use `X | None`.
  `log_exception()`, `log_duration()` and `tqdm_logging()` are typed to accept
  a `ContextualLoggerAdapter` as well as a `Logger`. The `ImportError` raised
  when colorlog is missing now chains the original error (#17).
- The global log context is held in a `contextvars.ContextVar` instead of
  `threading.local`, so it follows `asyncio` tasks as well as threads. A new
  thread still starts with an empty context (#21).
- The defaults of `level`, `mode`, `use_json`, `to_file` and `file_path` are
  now `None`, meaning "use the environment, then the built-in default".
  Behaviour without environment variables is unchanged, except that passing
  `file_path=None` no longer disables file output: use `to_file=False` (#22).

### Deprecated

- `setup_syslog_logger()` is deprecated and now delegates to
  `setup_logging(to_syslog=True, ...)`. It emits a `DeprecationWarning` and
  will be removed in a future release (#12).

### Removed

- The unused `CompactContextFormatter` class and the unused `json` import
  (#10).
- `setup.py` and `requirements.txt`, which duplicated `pyproject.toml` (#14).

### Fixed

- Added the missing `pylogkit/__init__.py`, so installed distributions
  actually contain the package. The public API is re-exported from `pylogkit`
  (#1).
- Corrected the dependency name `colourlog` to `colorlog` in `setup.py`,
  `requirements.txt` and the module docstring. The misspelt name pointed at a
  package that does not provide the module the code imports (#2).
- `tqdm_logging()` no longer yields nothing when tqdm is installed, and the
  fallback no longer raises `TypeError` for iterables without a length (#3).
- `ContextualLoggerAdapter.with_context()` now returns a new adapter instead
  of permanently changing the global thread-local context. `ContextFilter` no
  longer overwrites fields already set on a record (#4).
- `setup_logging()` is now idempotent: it closes the handlers and removes the
  context filter from a previous call instead of stacking them (#5).
- `setup_logging()` options are no longer silently ignored: `overwrite`
  truncates the plain-text and JSON log files, `use_json` writes JSON to the
  console, and `mode="compact"` works whether or not python-json-logger is
  installed (#6).
- Records from child loggers (for example `myapp.db`) are no longer dropped
  with `ValueError: Formatting field not found in record: 'emoji'`.
  `ContextFilter` is now attached to each handler instead of the logger, so
  every record a handler emits gets the context fields and level emoji (#7).
- python-json-logger is now imported from `pythonjsonlogger.json` (3.1 and
  later), falling back to `pythonjsonlogger.jsonlogger` for 2.x. Importing
  `pylogkit` no longer triggers a `DeprecationWarning` with current releases
  (#8).
- `log_duration()` now logs the duration even when the decorated function
  raises (as `... failed after N seconds`) and measures with the monotonic
  `time.perf_counter()` instead of `time.time()` (#9).
- Plain-text log files no longer end every line with a stray ANSI reset
  sequence (`\x1b[0m`) appended by colorlog (#36).
- JSON log records now contain `timestamp` (ISO 8601 with UTC offset),
  `level`, `logger` and `message`, in that order, followed by the context
  fields. Before, they had only the message and the context. The internal
  `emoji` and `context` fields no longer leak into JSON, and the output is
  identical across python-json-logger 2.x and later releases (#42).
- The emoji map listed levels that are never registered (`SYSTEM`, `SECURITY`,
  `NETWORK`, `DATABASE`, `STARTUP`, `SHUTDOWN`) and could never match, so they
  were removed. The level name is no longer followed by a stray space when a
  level has no emoji (#25).
