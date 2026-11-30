"""SQLite traceability ledger for Leader -> Codex runs, Hook events, and dynamicTool callbacks."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_ledger_db_path


class BridgeLedger:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or get_ledger_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL;")
        return con

    def _init_db(self) -> None:
        with self._lock, self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    leader_task_id TEXT,
                    mode TEXT NOT NULL,
                    cwd TEXT NOT NULL,
                    title TEXT,
                    model TEXT,
                    effort TEXT,
                    sandbox TEXT,
                    approval_policy TEXT,
                    approvals_reviewer TEXT,
                    goal_objective TEXT,
                    status TEXT NOT NULL,
                    rollout_path TEXT,
                    deep_link TEXT,
                    last_message TEXT,
                    error TEXT,
                    meta_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_thread_id ON runs(thread_id);
                CREATE INDEX IF NOT EXISTS idx_runs_leader_task_id ON runs(leader_task_id);
                CREATE INDEX IF NOT EXISTS idx_runs_updated_at ON runs(updated_at DESC);

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT,
                    turn_id TEXT,
                    run_id TEXT,
                    source TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    acked INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_thread ON events(thread_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_events_acked ON events(acked, id DESC);

                CREATE TABLE IF NOT EXISTS callbacks (
                    callback_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    turn_id TEXT,
                    tool_name TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reply_text TEXT,
                    created_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_callbacks_status ON callbacks(status, created_at DESC);
                """
            )

            # Serialize migration across processes, including simultaneous Hook startup.
            con.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in con.execute("PRAGMA table_info(callbacks)")}
            if "decision" not in columns:
                con.execute("ALTER TABLE callbacks ADD COLUMN decision TEXT")

    def create_run(
        self,
        thread_id: str,
        mode: str,
        cwd: str,
        status: str = "running",
        leader_task_id: Optional[str] = None,
        title: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        sandbox: Optional[str] = None,
        approval_policy: Optional[str] = None,
        approvals_reviewer: Optional[str] = None,
        goal_objective: Optional[str] = None,
        rollout_path: Optional[str] = None,
        deep_link: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        run_id: Optional[str] = None,
    ) -> str:
        rid = run_id or f"run_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO runs (
                    run_id, thread_id, leader_task_id, mode, cwd, title, model, effort,
                    sandbox, approval_policy, approvals_reviewer, goal_objective, status,
                    rollout_path, deep_link, meta_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    thread_id,
                    leader_task_id,
                    mode,
                    cwd,
                    title,
                    model,
                    effort,
                    sandbox,
                    approval_policy,
                    approvals_reviewer,
                    goal_objective,
                    status,
                    rollout_path,
                    deep_link,
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return rid

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "status",
            "title",
            "model",
            "effort",
            "goal_objective",
            "rollout_path",
            "last_message",
            "error",
            "meta_json",
        }
        updates = {}
        for k, v in fields.items():
            if k == "meta":
                updates["meta_json"] = json.dumps(v, ensure_ascii=False)
            elif k in allowed:
                updates[k] = v
        if not updates:
            return
        updates["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in updates.keys())
        vals = list(updates.values()) + [run_id]
        with self._lock, self._connect() as con:
            con.execute(f"UPDATE runs SET {cols} WHERE run_id=?", vals)

    def get_run(self, run_id: Optional[str] = None, thread_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as con:
            if run_id:
                row = con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            elif thread_id:
                row = con.execute(
                    "SELECT * FROM runs WHERE thread_id=? ORDER BY updated_at DESC LIMIT 1",
                    (thread_id,),
                ).fetchone()
            else:
                return None
            return self._row_to_run(row) if row else None

    def list_runs(
        self,
        leader_task_id: Optional[str] = None,
        cwd: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if leader_task_id:
            clauses.append("leader_task_id=?")
            params.append(leader_task_id)
        if cwd:
            clauses.append("cwd=?")
            params.append(cwd)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock, self._connect() as con:
            rows = con.execute(
                f"SELECT * FROM runs {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
        return d

    def record_event(
        self,
        source: str,
        event_type: str,
        payload: Dict[str, Any],
        thread_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> int:
        now = time.time()
        with self._lock, self._connect() as con:
            cur = con.execute(
                """
                INSERT INTO events (thread_id, turn_id, run_id, source, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    turn_id,
                    run_id,
                    source,
                    event_type,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_events(
        self,
        thread_id: Optional[str] = None,
        event_type: Optional[str] = None,
        since_id: Optional[int] = None,
        unacked_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if thread_id:
            clauses.append("thread_id=?")
            params.append(thread_id)
        if event_type:
            clauses.append("event_type=?")
            params.append(event_type)
        if since_id is not None:
            clauses.append("id>?")
            params.append(since_id)
        if unacked_only:
            clauses.append("acked=0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock, self._connect() as con:
            rows = con.execute(
                f"SELECT * FROM events {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            out = []
            for r in reversed(rows):
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except Exception:
                    d["payload"] = {}
                d["acked"] = bool(d["acked"])
                out.append(d)
            return out

    def ack_events(self, event_ids: List[int]) -> int:
        if not event_ids:
            return 0
        placeholders = ",".join("?" for _ in event_ids)
        with self._lock, self._connect() as con:
            cur = con.execute(f"UPDATE events SET acked=1 WHERE id IN ({placeholders})", event_ids)
            return cur.rowcount

    def create_callback(
        self,
        run_id: str,
        thread_id: str,
        tool_name: str,
        request_payload: Dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> str:
        cid = f"cb_{uuid.uuid4().hex[:12]}"
        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO callbacks (callback_id, run_id, thread_id, turn_id, tool_name, request_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    cid,
                    run_id,
                    thread_id,
                    turn_id,
                    tool_name,
                    json.dumps(request_payload, ensure_ascii=False),
                    time.time(),
                ),
            )
        return cid

    def resolve_callback(self, callback_id: str, reply_text: str, decision: Optional[str] = None) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock, self._connect() as con:
            con.execute(
                "UPDATE callbacks SET status='resolved', reply_text=?, decision=?, resolved_at=? WHERE callback_id=? AND status='pending'",
                (reply_text, decision, now, callback_id),
            )
            row = con.execute("SELECT * FROM callbacks WHERE callback_id=?", (callback_id,)).fetchone()
            return self._row_to_cb(row) if row else None

    def get_callback(self, callback_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as con:
            row = con.execute("SELECT * FROM callbacks WHERE callback_id=?", (callback_id,)).fetchone()
            return self._row_to_cb(row) if row else None

    def expire_callback(self, callback_id: str) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                "UPDATE callbacks SET status='expired', resolved_at=? WHERE callback_id=? AND status='pending'",
                (time.time(), callback_id),
            )

    def list_callbacks(self, status: Optional[str] = "pending", limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as con:
            if status:
                rows = con.execute(
                    "SELECT * FROM callbacks WHERE status=? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM callbacks ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_cb(r) for r in rows]

    @staticmethod
    def _row_to_cb(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["request"] = json.loads(d.pop("request_json") or "{}")
        except Exception:
            d["request"] = {}
        return d
