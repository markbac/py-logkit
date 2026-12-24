# ctxlogkit

[![CI](https://github.com/markbac/py-logkit/actions/workflows/ci.yml/badge.svg)](https://github.com/markbac/py-logkit/actions/workflows/ci.yml)

A small logging toolkit for Python applications. One call to `setup_logging()` gives you
colourised console output, rotating plain-text and JSON-lines files, and syslog, all
carrying the same request context (user, session, request, host, environment and process id).

It builds on the standard `logging` module and [`colorlog`](https://pypi.org/project/colorlog/),
so everything it returns is an ordinary `logging.Logger`.

## Why ctxlogkit

- **One call, sensible defaults.** Console, file, JSON and syslog handlers with their own
  levels, formats and rotation, configured by keyword arguments.
- **Context on every line.** Set a user, session or request id once and every record carries it,
  in text and in JSON, including records from child loggers such as `myapp.db`.
- **Safe to call again.** Reconfiguring a logger replaces its handlers (and closes the old ones)
  instead of duplicating output.
- **Behaves in pipelines.** Colour switches off for pipes, `NO_COLOR` and dumb terminals, and
  plain-text files never contain escape codes.

## Installation

Requires Python 3.10 or later. The only mandatory dependency is `colorlog`.

> **Note:** This project was previously called `pylogkit`. That name on PyPI belongs to a
> different, unrelated project, so the distribution and the import package are now `ctxlogkit`
> (see [#44](https://github.com/markbac/py-logkit/issues/44)). It is not on PyPI yet, so install it
> from this repository:

```bash
pip install "ctxlogkit[all] @ git+https://github.com/markbac/py-logkit"
```

or from a clone:

```bash
pip install .              # console and file logging
pip install ".[json]"      # adds JSON output (python-json-logger)
pip install ".[progress]"  # adds tqdm progress bars to tqdm_logging()
pip install ".[otel]"      # adds OpenTelemetry trace and span ids to records
pip install ".[all]"       # everything optional
```

## Quick start

```python
from ctxlogkit import ContextualLoggerAdapter, set_log_context, setup_logging

logger = setup_logging(
    name="shop.checkout",
    level="DEBUG",
    to_file=True,
    file_path="logs/app.log",
    to_json_file=True,
    json_file_path="logs/app.json.log",
)
log = ContextualLoggerAdapter(logger)

set_log_context(user_id="alice", request_id="req-42")
log.info("Order accepted")
log.with_context(user_id="bob").warning("Payment retry")
```

The console shows (colours omitted here):

```text
2026-10-03 11:42:25 [INFO ℹ️] [shop.checkout] checkout.py::<module>():9 [user_id=alice] [request_id=req-42] - Order accepted
2026-10-03 11:42:25 [WARNING ⚠️] [shop.checkout] checkout.py::<module>():10 [user_id=bob] [request_id=req-42] - Payment retry
```

and `logs/app.json.log` receives one JSON object per line:

```json
{"timestamp": "2026-10-03T11:42:25+0100", "level": "INFO", "logger": "shop.checkout", "message": "Order accepted", "user_id": "alice", "request_id": "req-42", "session_id": "-", "hostname": "vm", "env": "dev", "pid": 2705}
{"timestamp": "2026-10-03T11:42:25+0100", "level": "WARNING", "logger": "shop.checkout", "message": "Payment retry", "user_id": "bob", "request_id": "req-42", "session_id": "-", "hostname": "vm", "env": "dev", "pid": 2705}
```

## Context fields

Every record carries these fields. Values that are not set are shown as `-` in JSON and are
left out of the text layouts. The console leaves out `hostname`, `env` and `pid` unless you pass
`show_host_fields=True`; the plain-text file and syslog always show them.

| Field        | Default                              |
| ------------ | ------------------------------------ |
| `user_id`    | `-`                                  |
| `session_id` | `-`                                  |
| `request_id` | `-`                                  |
| `hostname`   | the machine's host name (looked up once) |
| `env`        | the `APP_ENV` environment variable, or `dev` |
| `pid`        | the process id                       |

Any other field you set, such as `tenant`, is carried too: it appears in JSON and, as
`[tenant=acme]`, in the text layouts. Field names that `logging.LogRecord` already uses (`name`,
`module`, `message` and so on) are refused with a `ValueError` when the context is set.

Context is applied in four layers. Later layers win:

1. Process-wide fields from `setup_logging(context={...})`, seen by every thread and task. Use
   them for values that hold for the whole process, such as a service name.
2. The context of the current thread or `asyncio` task: `set_log_context(**fields)`,
   `clear_log_context()`, `get_log_context()` and the `log_context(**fields)` context manager.
   A new thread starts without it.
3. The fields of a `ContextualLoggerAdapter`, added with `log.with_context(**fields)`.
   This returns a new adapter and never changes the global context.
4. `extra={...}` passed to an individual logging call.

```python
set_log_context(user_id="alice")
log.with_context(user_id="bob").info("this line is bob's")
log.info("this line is alice's again")
log.info("this one is carol's", extra={"user_id": "carol"})
```

`log_context` adds fields for the length of a `with` block and restores the previous context on
exit, even when the block raises. The context is held in a `contextvars.ContextVar`, so concurrent
`asyncio` tasks and threads do not see each other's values:

```python
from ctxlogkit import log_context

with log_context(request_id="abc"):
    log.info("handled")          # carries request_id=abc
    with log_context(user_id="bob"):
        log.info("nested")       # carries both
log.info("outside")              # carries neither
```

It also decorates functions, `async` ones included, and works with `async with`:

```python
@log_context(job="nightly-import")
async def run_import():
    log.info("started")          # carries job=nightly-import for the whole run
```

### Web requests

`RequestIdMiddleware` (ASGI) and `WSGIRequestIdMiddleware` (WSGI) give every request a `request_id`.
They take it from the `X-Request-ID` header, or make a random one, set it in the log context for
the whole request and send it back in the response header. They need no extra packages.

```python
from ctxlogkit import RequestIdMiddleware, WSGIRequestIdMiddleware

app = RequestIdMiddleware(app)                          # FastAPI, Starlette, Django ASGI, ...
flask_app.wsgi_app = WSGIRequestIdMiddleware(flask_app.wsgi_app)   # Flask, Django WSGI, ...
```

Both take `header=` (another header name), `trust_incoming=False` (always generate the id here),
`echo=False` (no response header) and `generate=` (your own id function). An incoming id is only used
if it is 1 to 200 printable characters without spaces, so a client cannot forge log fields with it.

### Threads

A new thread starts with an empty context. `bind_context` and `ContextThreadPoolExecutor` carry the
current one across:

```python
from ctxlogkit import ContextThreadPoolExecutor, bind_context

with log_context(request_id="abc"):
    threading.Thread(target=bind_context(work)).start()     # work's records carry request_id
    with ContextThreadPoolExecutor() as pool:
        pool.map(fetch, urls)                               # so do fetch's
```

### Trace ids

With the `otel` extra installed, every record logged inside an OpenTelemetry span gets `trace_id`
and `span_id`, so a log store can link log lines to traces. They appear in JSON, the plain-text file
and syslog, not on the console. Pass `trace_ids=False` to leave them out.

## Configuring `setup_logging()`

`setup_logging()` returns a standard `logging.Logger`. Every argument is optional.

| Argument | Default | Purpose |
| --- | --- | --- |
| `name` | `None` | Logger name. `None` configures the root logger. |
| `level` | `None` | Level for every handler unless overridden below. Falls back to `LOG_LEVEL`, then `"INFO"`. |
| `to_console` | `True` | Log to the console. |
| `console_level` | `None` | Console level, defaulting to `level`. |
| `console_stream` | `None` | Console stream, for example `sys.stderr`. Defaults to `sys.stdout`. |
| `use_queue` | `False` | Write records on a background thread, so slow handlers do not block your code. See below. |
| `redact_keys` | `None` | Field names to mask in every output, for example `DEFAULT_REDACT_KEYS`. See below. |
| `redact_patterns` | `None` | Regular expressions whose matches are masked in the message text. |
| `use_emoji` | `True` | Show a level emoji in the verbose console layout. Set `False` for terminals that render emoji badly. |
| `mode` | `None` | Console layout: `"verbose"` (coloured, with source location and context) or `"compact"` (`[LEVEL] message`). Falls back to `LOG_FORMAT`, then `"verbose"`. |
| `use_json` | `None` | Write JSON lines to the console instead. Needs the `json` extra. Falls back to `LOG_FORMAT`. |
| `to_file` | `None` | Log to `file_path`. Defaults to on when `LOG_FILE` is set, otherwise off. |
| `file_path` | `None` | Plain-text log file. Falls back to `LOG_FILE`, then `"app.log"`. Parent directories are created. |
| `file_level` | `None` | File level, defaulting to `level`. |
| `to_json_file` | `False` | Log JSON lines to `json_file_path`. Needs the `json` extra. |
| `json_file_path` | `"app.json.log"` | JSON log file. |
| `json_level` | `None` | JSON file level, defaulting to `level`. |
| `to_syslog` | `False` | Log to syslog. |
| `syslog_address` | `("localhost", 514)` | A `(host, port)` tuple (UDP) or a Unix socket path such as `"/dev/log"`. |
| `syslog_facility` | `SysLogHandler.LOG_USER` | Syslog facility. |
| `syslog_level` | `None` | Syslog level, defaulting to `level`. |
| `rotation` | `"size"` | `"size"` rotates the plain-text and JSON files at `max_bytes`, `"time"` rotates them at midnight. Any other value raises `ValueError`. |
| `max_bytes` | `5 * 1024 * 1024` | Size at which size-based rotation happens. |
| `backup_count` | `2` | Number of rotated files to keep. |
| `overwrite` | `False` | Truncate the plain-text and JSON files at start-up instead of appending. |
| `context` | `None` | Process-wide context fields, seen by every thread. Replaces those of an earlier call; `{}` clears them. |
| `show_host_fields` | `False` | Show `hostname`, `env` and `pid` in the verbose console layout. |
| `trace_ids` | `True` | Add OpenTelemetry `trace_id` and `span_id` when the `otel` extra is installed. |
| `levels` | `None` | Levels for other loggers, for example `{"urllib3": "WARNING"}` to quiet a noisy library. |
| `capture_exceptions` | `False` | Log uncaught exceptions, in any thread, at CRITICAL with the traceback. |
| `capture_warnings` | `False` | Log `warnings.warn(...)` messages at WARNING instead of printing them. |
| `propagate` | `False` | Let records also reach the handlers of parent loggers. |

Things worth knowing:

- Calling `setup_logging()` again for the same logger replaces its handlers and closes the old
  ones, so it is safe to call from several places.
- `propagate` defaults to `False` because the logger gets its own handlers. Turn it on if the root
  logger also has handlers and you want records there too.
- Asking for JSON output without `python-json-logger` installed raises an `ImportError` with an
  install hint.
- `capture_exceptions` replaces `sys.excepthook` and `threading.excepthook`, and
  `capture_warnings` replaces `warnings.showwarning`. Calling `setup_logging()` again for the same
  logger without them puts the previous hooks back. `KeyboardInterrupt` is left to Python.

### Redacting secrets

Pass `redact_keys` to mask the value of any field whose name contains one of the given words, and
`redact_patterns` to mask text inside the message. Both apply to every handler, including JSON and
syslog, and are off unless you ask for them.

```python
from ctxlogkit import DEFAULT_REDACT_KEYS, setup_logging

logger = setup_logging(
    "app",
    redact_keys=DEFAULT_REDACT_KEYS,          # password, token, authorization, ...
    redact_patterns=[r"Bearer \S+"],          # secrets that appear inside message text
)
logger.info("calling the API with Bearer abc123", extra={"api_token": "abc123"})
# message: calling the API with ***    api_token field: ***
```

- Field names match case-insensitively by substring, so `token` also masks `access_token`.
- Fields from `extra=`, `ContextualLoggerAdapter` and the global context are covered, including
  nested dictionaries, lists, tuples and named tuples. The objects you pass in are not modified.
- Message arguments are searched the same way, so `logger.info("login %s", {"password": "x"})`
  is masked. A secret passed as a plain string argument has no field name to match, so only
  `redact_patterns` can catch it.
- The filter never raises into your code: a field it cannot search is masked as a whole.
- Tracebacks are not searched, so keep secrets out of exception messages.
- The same filter is available as `RedactionFilter` for handlers you attach yourself.

### Non-blocking logging

File, syslog and network handlers can stall the thread that logs. With `use_queue=True` the logger
only puts the record on an in-memory queue, and a background thread owns the real handlers and
writes it. The context fields are captured on the calling thread, so they are still correct.

```python
from ctxlogkit import setup_logging, shutdown_logging

logger = setup_logging("app", to_file=True, use_queue=True)
logger.info("returns without waiting for the file")
shutdown_logging()   # waits for queued records to be written
```

The queue is unbounded, and records are written a moment after the call, so
`shutdown_logging()` is how you wait for them. It also runs automatically when the interpreter
exits, and it is safe to call more than once. After it, the affected loggers have no handlers until
you call `setup_logging()` again.

### Environment variables

Deployments can change logging without code changes. An argument passed to `setup_logging()` always
wins over the environment.

| Variable | Effect |
| --- | --- |
| `LOG_LEVEL` | Default level, for example `DEBUG`. Used when `level` is not passed. |
| `LOG_FORMAT` | Console layout: `pretty` (the default), `compact`, `json`, or `auto` (pretty on a terminal, JSON otherwise). Ignored when `mode` or `use_json` is passed. Any other value raises `ValueError`. |
| `LOG_FILE` | Path of a plain-text log file. Turns file logging on unless `to_file` is passed, and sets `file_path` unless that is passed. |

```bash
LOG_LEVEL=DEBUG LOG_FORMAT=auto LOG_FILE=/var/log/app.log python app.py
```

### Console colour

Colour is used only when the console stream is a terminal. It is switched off when output is
piped or redirected, when the `NO_COLOR` environment variable is set, or when `TERM=dumb`. Set
`FORCE_COLOR` to keep colour on regardless, which suits CI systems that render ANSI codes.
Log files never contain colour codes.

### JSON records

Each JSON record starts with `timestamp` (ISO 8601 with UTC offset), `level`, `logger` and
`message`, followed by the context fields. Exceptions add an `exc_info` field with the traceback.

## Helpers

```python
from ctxlogkit import log_duration, log_exception, tqdm_logging

@log_duration(logger, level="debug")
def import_orders():
    ...                    # logs "import_orders took 0.1234 seconds", even if it raises

@log_duration(logger)
async def fetch():
    ...                    # timed until the coroutine finishes

with log_duration(logger, name="reindex"):
    reindex()              # logs "reindex took 2.5000 seconds"

try:
    risky()
except ValueError:
    log_exception(logger, "risky() failed")      # ERROR with traceback

for order in tqdm_logging(orders, logger, desc="Orders"):   # progress bar if tqdm is installed,
    process(order)                                          # otherwise about ten "Orders: n/total" lines
```

Both `log_duration` and `log_exception` record your code's file, function and line, not the
helper's. While the progress bar runs, console records from `logger` are printed above it instead
of breaking it. Without tqdm, pass `every=` to choose how often progress is logged.

## Development

```bash
git clone https://github.com/markbac/py-logkit
cd py-logkit
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all,dev]"
pytest                   # run the tests
pytest --cov             # with coverage (the build fails below 90%)
ruff check . && ruff format --check .   # lint and formatting
mypy                     # strict type checking (the package ships py.typed)
```

The same checks run in GitHub Actions on every push and pull request, across Python 3.10 to 3.14,
with and without the optional extras, and with python-json-logger 2.x as well as the latest release.

How the package is put together is described in [docs/architecture.md](docs/architecture.md).
See [CHANGELOG.md](CHANGELOG.md) for what has changed, [docs/releasing.md](docs/releasing.md) for the
release process, and the
[issue tracker](https://github.com/markbac/py-logkit/issues) for planned work.

## Licence

MIT. See [LICENSE](LICENSE).
