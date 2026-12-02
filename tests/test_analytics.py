"""DuckDB analytics ledger tests; transcript text is never accepted by schema."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from localpalace.analytics import AnalyticsStore


class AnalyticsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = AnalyticsStore(Path(self.temp.name) / "runs.duckdb")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def run_record(self, **changes):
        record = {
            "run_id": "run-1", "source": "loam", "backend": "ollama",
            "model": "small-model", "task_type": "agent_chat", "route_db": "sqlite",
            "started_at": datetime.now(timezone.utc), "completed_at": datetime.now(timezone.utc),
            "total_ms": 1250, "tool_call_count": 1, "tool_calls_valid": True,
            "exit_status": "ok",
        }
        record.update(changes)
        return record

    def test_idempotent_ingest_and_summary(self):
        self.assertEqual(self.store.record_runs([self.run_record()]), ["run-1"])
        self.store.record_runs([self.run_record(total_ms=1500)])
        rows = self.store.recent_runs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total_ms"], 1500)
        summary = self.store.summary(source="loam")[0]
        self.assertEqual(summary["runs"], 1)
        self.assertEqual(summary["successful_runs"], 1)

    def test_rejects_non_boolean_tool_validity(self):
        with self.assertRaises(ValueError):
            self.store.record_runs([self.run_record(tool_calls_valid="yes")])

    def test_local_model_paths_are_not_retained(self):
        self.store.record_runs([self.run_record(model=r"C:\Users\Sam\models\private")])
        self.assertEqual(self.store.recent_runs()[0]["model"], "local-model")


if __name__ == "__main__":
    unittest.main()
