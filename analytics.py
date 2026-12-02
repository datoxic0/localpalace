"""Low-memory DuckDB ledger for aggregate agent performance analytics.

Conversation state and memory stay in SQLite. This file stores only structured
run measurements; prompts, generated text, paths, and tool arguments are never
accepted by the ledger.
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import duckdb


RUN_COLUMNS = (
    "run_id", "source", "backend", "model", "quantization", "task_type",
    "route_db", "started_at", "completed_at", "retrieval_ms",
    "prompt_build_ms", "ttft_ms", "inference_ms", "tool_exec_ms",
    "total_ms", "prompt_tokens", "completion_tokens", "tool_call_count",
    "tool_calls_valid", "exit_status", "error_class",
)

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id VARCHAR PRIMARY KEY,
    source VARCHAR NOT NULL,
    backend VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    quantization VARCHAR,
    task_type VARCHAR NOT NULL,
    route_db VARCHAR NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL,
    retrieval_ms BIGINT,
    prompt_build_ms BIGINT,
    ttft_ms BIGINT,
    inference_ms BIGINT,
    tool_exec_ms BIGINT,
    total_ms BIGINT NOT NULL,
    prompt_tokens BIGINT,
    completion_tokens BIGINT,
    tool_call_count INTEGER NOT NULL,
    tool_calls_valid BOOLEAN,
    exit_status VARCHAR NOT NULL,
    error_class VARCHAR
)
"""


def default_analytics_path() -> Path:
    configured = os.environ.get("LOCALPALACE_ANALYTICS_DB", "~/.localpalace/analytics.duckdb")
    return Path(configured).expanduser()


def _timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("Run timestamps must be ISO-8601 strings or datetime values.")
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _bounded_int(value: Any, name: str, *, required: bool = False) -> Optional[int]:
    if value is None and not required:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer.")
    number = int(value)
    if number < 0 or number > 2**63 - 1:
        raise ValueError(f"{name} must be between 0 and 2^63-1.")
    return number


def _normalise_run(run: dict[str, Any]) -> tuple[Any, ...]:
    run_id = str(run.get("run_id", "")).strip()
    if not run_id or len(run_id) > 80:
        raise ValueError("run_id must contain 1 to 80 characters.")
    source = str(run.get("source", ""))
    backend = str(run.get("backend", ""))
    task_type = str(run.get("task_type", ""))
    exit_status = str(run.get("exit_status", ""))
    if source not in {"loam", "localpalace"}:
        raise ValueError("Unsupported analytics source.")
    if backend not in {"ollama", "localpalace", "airllm", "openrouter", "nvidia", "tokenrouter", "groq", "gemini", "unknown"}:
        raise ValueError("Unsupported analytics backend.")
    if task_type not in {"chat", "agent_chat", "harness"}:
        raise ValueError("Unsupported analytics task type.")
    if exit_status not in {"ok", "failed", "cancelled"}:
        raise ValueError("Unsupported analytics exit status.")

    model = str(run.get("model", "unknown"))[:256]
    if re.match(r"^[A-Za-z]:[\\/]", model) or model.startswith(("\\\\", "/")):
        model = "local-model"
    quantization = run.get("quantization")
    quantization = str(quantization)[:64] if quantization is not None else None
    route_db = str(run.get("route_db", "sqlite"))[:32]
    error_class = run.get("error_class")
    error_class = str(error_class)[:128] if error_class is not None else None
    tool_calls_valid = run.get("tool_calls_valid")
    if tool_calls_valid is not None and not isinstance(tool_calls_valid, bool):
        raise ValueError("tool_calls_valid must be a boolean or null.")
    return (
        run_id, source, backend, model, quantization, task_type, route_db,
        _timestamp(run.get("started_at")), _timestamp(run.get("completed_at")),
        _bounded_int(run.get("retrieval_ms"), "retrieval_ms"),
        _bounded_int(run.get("prompt_build_ms"), "prompt_build_ms"),
        _bounded_int(run.get("ttft_ms"), "ttft_ms"),
        _bounded_int(run.get("inference_ms"), "inference_ms"),
        _bounded_int(run.get("tool_exec_ms"), "tool_exec_ms"),
        _bounded_int(run.get("total_ms"), "total_ms", required=True),
        _bounded_int(run.get("prompt_tokens"), "prompt_tokens"),
        _bounded_int(run.get("completion_tokens"), "completion_tokens"),
        _bounded_int(run.get("tool_call_count", 0), "tool_call_count", required=True),
        tool_calls_valid, exit_status, error_class,
    )


class AnalyticsStore:
    """A single-process, serialized DuckDB writer with a small memory budget."""

    def __init__(self, path: Optional[str | Path] = None):
        self.path = Path(path).expanduser() if path is not None else default_analytics_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = duckdb.connect(
            str(self.path), config={"memory_limit": "128MB", "threads": "1"}
        )
        with self._lock:
            self._connection.execute(CREATE_TABLE)

    def record_runs(self, runs: Iterable[dict[str, Any]]) -> list[str]:
        rows = [_normalise_run(run) for run in runs]
        if not rows:
            return []
        columns = ", ".join(RUN_COLUMNS)
        placeholders = ", ".join("?" for _ in RUN_COLUMNS)
        delete = "DELETE FROM agent_runs WHERE run_id = ?"
        insert = f"INSERT INTO agent_runs ({columns}) VALUES ({placeholders})"
        with self._lock:
            self._connection.execute("BEGIN TRANSACTION")
            try:
                for row in rows:
                    self._connection.execute(delete, [row[0]])
                    self._connection.execute(insert, list(row))
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise
        return [row[0] for row in rows]

    def summary(self, days: int = 30, source: Optional[str] = None) -> list[dict[str, Any]]:
        days = max(1, min(int(days), 90))
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        where = "started_at >= ?"
        params: list[Any] = [cutoff]
        if source is not None:
            if source not in {"loam", "localpalace"}:
                raise ValueError("source must be 'loam' or 'localpalace'.")
            where += " AND source = ?"
            params.append(source)
        query = f"""
        SELECT source, backend, model, task_type,
               COUNT(*) AS runs,
               COUNT(*) FILTER (WHERE exit_status = 'ok') AS successful_runs,
               AVG(total_ms) AS avg_total_ms,
               quantile_cont(total_ms, 0.50) AS p50_total_ms,
               quantile_cont(total_ms, 0.95) AS p95_total_ms,
               AVG(ttft_ms) AS avg_ttft_ms,
               AVG(inference_ms) AS avg_inference_ms,
               AVG(tool_exec_ms) AS avg_tool_exec_ms,
               SUM(tool_call_count) AS tool_calls
        FROM agent_runs WHERE {where}
        GROUP BY source, backend, model, task_type
        ORDER BY runs DESC, source, model
        """
        with self._lock:
            rows = self._connection.execute(query, params).fetchall()
        keys = (
            "source", "backend", "model", "task_type", "runs", "successful_runs",
            "avg_total_ms", "p50_total_ms", "p95_total_ms", "avg_ttft_ms",
            "avg_inference_ms", "avg_tool_exec_ms", "tool_calls",
        )
        return [dict(zip(keys, row)) for row in rows]

    def recent_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        columns = ", ".join(RUN_COLUMNS)
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {columns} FROM agent_runs ORDER BY started_at DESC LIMIT ?", [limit]
            ).fetchall()
        output = []
        for row in rows:
            item = dict(zip(RUN_COLUMNS, row))
            for name in ("started_at", "completed_at"):
                item[name] = item[name].isoformat()
            output.append(item)
        return output

    def close(self) -> None:
        with self._lock:
            self._connection.close()
