"""Thread-safe SQLite persistence ledger for dsh-bridge runs, sessions, and callbacks."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    cwd TEXT NOT NULL,
    title TEXT,
    leader_task_id TEXT,
    model_value TEXT,
    model_name TEXT,
    effort TEXT,
    sandbox TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT,
    cwd TEXT NOT NULL,
    title TEXT,
    leader_task_id TEXT,
    prompt TEXT NOT NULL,
    model_value TEXT,
    model_name TEXT,
    effort TEXT,
    sandbox TEXT NOT NULL,
    approval_policy TEXT NOT NULL,
    status TEXT NOT NULL,
    stop_reason TEXT,
    final_message TEXT,
    thought_text TEXT,
    error TEXT,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    usage_json TEXT NOT NULL DEFAULT '{}',
    trace_path TEXT,
    created_at REAL NOT NULL,
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    completed_at REAL
);

CREATE INDEX IF NOT EXISTS idx_runs_session_id ON runs(session_id);
CREATE INDEX IF NOT EXISTS idx_runs_leader_task_id ON runs(leader_task_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

CREATE TABLE IF NOT EXISTS callbacks (
    callback_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    session_id TEXT,
    method TEXT NOT NULL,
    title TEXT,
    params_json TEXT NOT NULL,
    options_json TEXT NOT NULL,
    status TEXT NOT NULL,
    decision TEXT,
    option_id TEXT,
    created_at REAL NOT NULL,
    resolved_at REAL
);

CREATE INDEX IF NOT EXISTS idx_callbacks_run_id ON callbacks(run_id);
CREATE INDEX IF NOT EXISTS idx_callbacks_status ON callbacks(status);
"""


class DshLedger:
    """Thread-safe SQLite ledger backing dsh-bridge state across restarts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def mark_stale_running_as_interrupted(self) -> int:
        """On fresh server boot, mark leftover in-flight runs from prior crashed process."""
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE runs
                SET status = 'interrupted',
                    error = COALESCE(error, 'MCP server restarted while run was in flight'),
                    updated_at = ?,
                    completed_at = COALESCE(completed_at, ?)
                WHERE status IN ('starting', 'running', 'waiting_for_leader')
                """,
                (now, now),
            )
            self._conn.execute(
                """
                UPDATE callbacks
                SET status = 'expired', resolved_at = COALESCE(resolved_at, ?)
                WHERE status = 'pending'
                """,
                (now,),
            )
            self._conn.commit()
            return cur.rowcount

    def upsert_session(
        self,
        session_id: str,
        cwd: str,
        title: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        model_value: Optional[str] = None,
        model_name: Optional[str] = None,
        effort: Optional[str] = None,
        sandbox: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    session_id, cwd, title, leader_task_id,
                    model_value, model_name, effort, sandbox,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    cwd = excluded.cwd,
                    title = COALESCE(excluded.title, sessions.title),
                    leader_task_id = COALESCE(excluded.leader_task_id, sessions.leader_task_id),
                    model_value = COALESCE(excluded.model_value, sessions.model_value),
                    model_name = COALESCE(excluded.model_name, sessions.model_name),
                    effort = COALESCE(excluded.effort, sessions.effort),
                    sandbox = COALESCE(excluded.sandbox, sessions.sandbox),
                    updated_at = excluded.updated_at
                """,
                (
                    session_id,
                    cwd,
                    title,
                    leader_task_id,
                    model_value,
                    model_name,
                    effort,
                    sandbox,
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_sessions(
        self,
        cwd: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if cwd:
            clauses.append("LOWER(cwd) = LOWER(?)")
            params.append(cwd)
        if leader_task_id:
            clauses.append("leader_task_id = ?")
            params.append(leader_task_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM sessions {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def create_run(
        self,
        run_id: str,
        cwd: str,
        prompt: str,
        model_value: str,
        model_name: str,
        effort: str,
        sandbox: str,
        approval_policy: str,
        session_id: Optional[str] = None,
        title: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        trace_path: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, session_id, cwd, title, leader_task_id, prompt,
                    model_value, model_name, effort, sandbox, approval_policy,
                    status, trace_path, created_at, started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'starting', ?, ?, ?, ?)
                """,
                (
                    run_id,
                    session_id,
                    cwd,
                    title,
                    leader_task_id,
                    prompt,
                    model_value,
                    model_name,
                    effort,
                    sandbox,
                    approval_policy,
                    trace_path,
                    now,
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields = dict(fields)
        if "tool_calls" in fields:
            fields["tool_calls_json"] = json.dumps(fields.pop("tool_calls"), ensure_ascii=False)
        if "usage" in fields:
            fields["usage_json"] = json.dumps(fields.pop("usage"), ensure_ascii=False)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values()) + [run_id]
        with self._lock:
            self._conn.execute(f"UPDATE runs SET {cols} WHERE run_id = ?", vals)
            self._conn.commit()

    def _hydrate_run(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["tool_calls"] = json.loads(d.pop("tool_calls_json") or "[]")
        except Exception:
            d["tool_calls"] = []
        try:
            d["usage"] = json.loads(d.pop("usage_json") or "{}")
        except Exception:
            d["usage"] = {}
        started = d.get("started_at") or d.get("created_at") or 0
        ended = d.get("completed_at") or time.time()
        d["duration_ms"] = int(max(0.0, ended - started) * 1000)
        return d

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return self._hydrate_run(row) if row else None

    def get_latest_run_for_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            return self._hydrate_run(row) if row else None

    def list_runs(
        self,
        session_id: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        active_only: bool = False,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if leader_task_id:
            clauses.append("leader_task_id = ?")
            params.append(leader_task_id)
        if active_only:
            clauses.append("status IN ('starting', 'running', 'waiting_for_leader')")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM runs {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._hydrate_run(r) for r in rows]

    def create_callback(
        self,
        callback_id: str,
        run_id: str,
        session_id: Optional[str],
        method: str,
        title: str,
        params: Dict[str, Any],
        options: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO callbacks (
                    callback_id, run_id, session_id, method, title,
                    params_json, options_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    callback_id,
                    run_id,
                    session_id,
                    method,
                    title,
                    json.dumps(params, ensure_ascii=False),
                    json.dumps(options, ensure_ascii=False),
                    now,
                ),
            )
            self._conn.commit()
        return {
            "callback_id": callback_id,
            "run_id": run_id,
            "session_id": session_id,
            "method": method,
            "title": title,
            "options": options,
            "status": "pending",
            "created_at": now,
        }

    def resolve_callback(
        self,
        callback_id: str,
        status: str,
        decision: Optional[str] = None,
        option_id: Optional[str] = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE callbacks
                SET status = ?, decision = ?, option_id = ?, resolved_at = ?
                WHERE callback_id = ?
                """,
                (status, decision, option_id, now, callback_id),
            )
            self._conn.commit()

    def _hydrate_callback(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["params"] = json.loads(d.pop("params_json") or "{}")
        except Exception:
            d["params"] = {}
        try:
            d["options"] = json.loads(d.pop("options_json") or "[]")
        except Exception:
            d["options"] = []
        return d

    def get_callback(self, callback_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM callbacks WHERE callback_id = ?",
                (callback_id,),
            ).fetchone()
            return self._hydrate_callback(row) if row else None

    def list_pending_callbacks(self, run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if run_id:
                rows = self._conn.execute(
                    "SELECT * FROM callbacks WHERE run_id = ? AND status = 'pending' ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM callbacks WHERE status = 'pending' ORDER BY created_at ASC",
                ).fetchall()
            return [self._hydrate_callback(r) for r in rows]
