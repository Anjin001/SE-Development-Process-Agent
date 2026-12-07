"""Count actual HTTP requests at the model transport boundary, including failed retries."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from uuid import uuid4


_observer = ContextVar("model_request_observer", default=None)
_finisher = ContextVar("model_request_finisher", default=None)
_last_request = ContextVar("model_request_last", default=None)
_stage = ContextVar("model_request_stage", default=None)


@contextmanager
def model_stage(stage):
    token = _stage.set(stage)
    try:
        yield
    finally:
        _stage.reset(token)


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS model_requests (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, attempt_id TEXT, stage TEXT NOT NULL,
        response_id TEXT, http_status INTEGER, elapsed_ms INTEGER NOT NULL,
        finish_reason TEXT, completed INTEGER)""")
    # Older databases only have the transport columns; add the response outcome lazily.
    columns = {row[1] for row in db.execute("PRAGMA table_info(model_requests)")}
    for name, kind in (("finish_reason", "TEXT"), ("completed", "INTEGER")):
        if name not in columns:
            db.execute(f"ALTER TABLE model_requests ADD COLUMN {name} {kind}")
    db.execute("CREATE INDEX IF NOT EXISTS model_requests_scope ON model_requests(scope,stage)")


@contextmanager
def observe_requests(store, scope, default_stage, attempt=None):
    def record(response_id, status, elapsed):
        request_id = uuid4().hex
        with store.tx() as db:
            db.execute("INSERT INTO model_requests "
                       "(id,scope,attempt_id,stage,response_id,http_status,elapsed_ms) VALUES (?,?,?,?,?,?,?)",
                       (request_id, scope, attempt, _stage.get() or default_stage,
                        response_id, status, elapsed))
        return request_id

    def finish(request_id, finish_reason, completed):
        with store.tx() as db:
            db.execute("UPDATE model_requests SET finish_reason=?, completed=? WHERE id=?",
                       (finish_reason, 1 if completed else 0, request_id))

    observer_token = _observer.set(record)
    finisher_token = _finisher.set(finish)
    try:
        yield
    finally:
        _observer.reset(observer_token)
        _finisher.reset(finisher_token)


def request_outcome(finish_reason=None, completed=True):
    """Record how the response ended; a no-op outside an observed request."""
    request_id = _last_request.get()
    finish = _finisher.get()
    if not request_id or finish is None:
        return
    finish(request_id, finish_reason, completed)


def open_observed(open_request, request, timeout):
    record = _observer.get()
    _last_request.set(None)
    if record is None:
        return open_request(request, timeout=timeout)
    start = monotonic()
    try:
        response = open_request(request, timeout=timeout)
    except OSError as exc:
        record(None, getattr(exc, "code", None), round((monotonic() - start) * 1000))
        raise
    request_id = response.headers.get("x-request-id")
    row_id = record(request_id[:160] if isinstance(request_id, str) else None, response.getcode(),
                    round((monotonic() - start) * 1000))
    _last_request.set(row_id)
    return response
