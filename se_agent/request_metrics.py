"""Count actual HTTP requests at the model transport boundary, including failed retries."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from uuid import uuid4


_observer = ContextVar("model_request_observer", default=None)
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
        response_id TEXT, http_status INTEGER, elapsed_ms INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS model_requests_scope ON model_requests(scope,stage)")


@contextmanager
def observe_requests(store, scope, default_stage, attempt=None):
    def record(response_id, status, elapsed):
        with store.tx() as db:
            db.execute("INSERT INTO model_requests VALUES (?,?,?,?,?,?,?)",
                       (uuid4().hex, scope, attempt, _stage.get() or default_stage,
                        response_id, status, elapsed))
    token = _observer.set(record)
    try:
        yield
    finally:
        _observer.reset(token)


def open_observed(open_request, request, timeout):
    record = _observer.get()
    if record is None:
        return open_request(request, timeout=timeout)
    start = monotonic()
    try:
        response = open_request(request, timeout=timeout)
    except OSError as exc:
        record(None, getattr(exc, "code", None), round((monotonic() - start) * 1000))
        raise
    request_id = response.headers.get("x-request-id")
    record(request_id[:160] if isinstance(request_id, str) else None, response.getcode(),
           round((monotonic() - start) * 1000))
    return response
