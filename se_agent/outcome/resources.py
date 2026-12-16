"""Sum concurrent execution time, including unfinished calls, within one run."""

from contextvars import ContextVar
from threading import RLock
from time import monotonic

_current = ContextVar("outcome_live_budget", default=None)


def active_window():
    return _current.get()


class ExecutionTime:
    """Shared by the Store's workers. The watchdog never has to wait on SQLite."""

    def __init__(self):
        self._lock = RLock()
        self._opened = {}
        self._available = {}

    def _elapsed(self, key, now):
        return sum(max(0, now - start) for start in self._opened.get(key, {}).values())

    def elapsed(self, key):
        with self._lock:
            return self._elapsed(key, monotonic())

    def adjust(self, key, change):
        with self._lock:
            if key in self._opened:
                self._available[key] += change

    def begin(self, key, available):
        """Call while holding the store lock. 'available' excludes settled charges only."""
        ticket = object()
        with self._lock:
            self._opened.setdefault(key, {})[ticket] = monotonic()
            self._available[key] = available

        def until_limit():
            with self._lock:
                open_calls = self._opened.get(key)
                if not open_calls or ticket not in open_calls:
                    return 0
                return max(0, self._available[key] - self._elapsed(key, monotonic())) / len(open_calls)

        return key, ticket, _current.set(until_limit)

    def finish(self, span):
        key, ticket, token = span
        _current.reset(token)
        with self._lock:
            running = self._opened[key]
            seconds = max(0, monotonic() - running.pop(ticket))
            if running:
                self._available[key] -= seconds
            else:
                del self._opened[key]
                del self._available[key]
            return seconds
