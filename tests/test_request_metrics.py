import json
import unittest
from io import BytesIO
from unittest.mock import patch

from se_agent import request_metrics
from se_agent.agent_client import AgentError, ChatAgent
from se_agent.store import Store


class _BrokenStream(BytesIO):
    headers = {"x-request-id": "req-1"}

    def getcode(self):
        return 200

    def __iter__(self):
        yield b'data: {"choices":[{"delta":{"content":"{"},"finish_reason":null}]}\n\n'
        raise ConnectionResetError(10054, "reset by peer")


class _Response:
    headers = {"x-request-id": "req-1"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def getcode(self):
        return 200


class RequestMetricsTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        request_metrics.initialize(self.store.db)

    def tearDown(self):
        self.store.close()

    def row(self):
        return tuple(self.store.db.execute(
            "SELECT stage,http_status,finish_reason,completed FROM model_requests").fetchone())

    def test_completed_stream_records_finish_reason(self):
        with request_metrics.observe_requests(self.store, "job", "steward"), \
                request_metrics.model_stage("synthesize"):
            with request_metrics.open_observed(lambda request, timeout: _Response(), object(), timeout=5):
                request_metrics.request_outcome("stop", completed=True)
        self.assertEqual(self.row(), ("synthesize", 200, "stop", 1))

    def test_interrupted_stream_is_recorded_as_incomplete(self):
        agent = ChatAgent("https://api.deepseek.com", "deepseek-flash")
        with patch("se_agent.agent_client.sleep"), patch(
                "se_agent.agent_client.urlopen", side_effect=lambda *args, **kwargs: _BrokenStream()):
            with request_metrics.observe_requests(self.store, "job", "steward"):
                with self.assertRaises(AgentError):
                    agent("synthesize", {})
        rows = [tuple(row) for row in self.store.db.execute(
            "SELECT finish_reason,completed FROM model_requests ORDER BY rowid")]
        self.assertEqual(rows[0], (None, 0))
        self.assertEqual(len(rows), 2)  # stream attempt plus the plain fallback attempt
