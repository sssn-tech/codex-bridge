"""Read-only Codex rollout JSONL & SQLite state inspector and live turn tailer (zero lock conflict)."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import get_goals_db_path, get_queue_db_path, get_state_db_path, thread_deep_link


def _ro_sqlite(path: Path) -> Optional[sqlite3.Connection]:
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    con.row_factory = sqlite3.Row
    return con


def read_thread_db_metadata(thread_id: str) -> Optional[Dict[str, Any]]:
    con = _ro_sqlite(get_state_db_path())
    if con is None:
        return None
    try:
        row = con.execute(
            """
            SELECT id, name, title, cwd, rollout_path, source, originator, thread_source,
                   project_id, model, reasoning_effort, approval_mode, archived,
                   tokens_used, created_at, updated_at
            FROM threads WHERE id=?
            """,
            (thread_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["deep_link"] = thread_deep_link(thread_id)
        return d
    finally:
        con.close()


def read_thread_goal_db(thread_id: str) -> Optional[Dict[str, Any]]:
    con = _ro_sqlite(get_goals_db_path())
    if con is None:
        return None
    try:
        row = con.execute(
            """
            SELECT thread_id, goal_id, objective, status, token_budget,
                   tokens_used, time_used_seconds, created_at_ms, updated_at_ms
            FROM thread_goals WHERE thread_id=?
            """,
            (thread_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def has_pending_queue_items(thread_id: str) -> bool:
    con = _ro_sqlite(get_queue_db_path())
    if con is None:
        return False
    try:
        row = con.execute(
            "SELECT COUNT(*) AS cnt FROM queued_items WHERE thread_id=?",
            (thread_id,),
        ).fetchone()
        return bool(row and row["cnt"] > 0)
    finally:
        con.close()


def find_rollout_path(thread_id: str) -> Optional[str]:
    meta = read_thread_db_metadata(thread_id)
    if meta and meta.get("rollout_path") and os.path.exists(meta["rollout_path"]):
        return meta["rollout_path"]
    return None


def parse_rollout_summary(
    rollout_path: str,
    max_turns: int = 20,
    include_tool_outputs: bool = False,
    max_output_chars: int = 800,
) -> Dict[str, Any]:
    """Parse a Codex rollout JSONL file into a clean, Leader-friendly trajectory summary."""
    turns: List[Dict[str, Any]] = []
    turns_by_id: Dict[str, Dict[str, Any]] = {}
    latest_plan: Optional[str] = None
    last_agent_message: Optional[str] = None
    last_token_usage: Optional[Dict[str, Any]] = None
    last_settings: Optional[Dict[str, Any]] = None

    if not rollout_path or not os.path.exists(rollout_path):
        return {
            "exists": False,
            "plan": None,
            "turns": [],
            "final_message": None,
            "token_usage": None,
            "settings": None,
        }

    def get_or_create_turn(tid: str) -> Dict[str, Any]:
        if tid not in turns_by_id:
            t = {
                "turn_id": tid,
                "trigger": None,
                "status": "in_progress",
                "user_messages": [],
                "agent_messages": [],
                "tool_calls": [],
                "final_message": None,
                "duration_ms": None,
            }
            turns_by_id[tid] = t
            turns.append(t)
        return turns_by_id[tid]

    with open(rollout_path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue

            ev_type = obj.get("type")
            p = obj.get("payload")
            if not isinstance(p, dict):
                continue

            item = p.get("item") or p
            if isinstance(item, dict) and (
                item.get("type") in ("Plan", "plan", "turn_plan", "plan_update")
                or ev_type in ("turn_plan", "plan_update")
            ):
                value = item.get("text") or item.get("markdown") or item.get("plan") or item.get("content")
                if isinstance(value, list):
                    value = "\n".join(
                        v if isinstance(v, str) else str(v.get("text") or v.get("step") or "")
                        for v in value if isinstance(v, (str, dict))
                    )
                if isinstance(value, str) and value:
                    latest_plan = value

            if ev_type == "token_usage_record":
                last_token_usage = p.get("thread_token_usage") or p.get("usage")
                continue

            if ev_type != "event_msg":
                continue

            pt = p.get("type")
            if pt == "thread_settings_applied":
                last_settings = p.get("thread_settings")
            elif pt == "task_started":
                tid = p.get("turn_id") or (p.get("turn_attribution") or {}).get("turn_id") or "unknown"
                turn = get_or_create_turn(tid)
                attr = p.get("turn_attribution") or {}
                if attr.get("turn_trigger"):
                    turn["trigger"] = attr["turn_trigger"]
            elif pt == "item_completed":
                tid = p.get("turn_id") or "unknown"
                turn = get_or_create_turn(tid)
                item = p.get("item") or {}
                itype = item.get("type")
                if itype == "UserMessage":
                    texts = [c.get("text", "") for c in item.get("content", []) if isinstance(c, dict) and c.get("text")]
                    if texts:
                        turn["user_messages"].append("\n".join(texts))
                elif itype == "AgentMessage":
                    texts = [c.get("text", "") for c in item.get("content", []) if isinstance(c, dict) and c.get("text")]
                    text = "\n".join(texts).strip()
                    if text:
                        turn["agent_messages"].append({"phase": item.get("phase"), "text": text})
                        if item.get("phase") == "final_answer":
                            turn["final_message"] = text
                            last_agent_message = text
                elif itype in ("CommandExecution", "FileChange", "McpToolCall", "DynamicToolCall"):
                    rec: Dict[str, Any] = {"type": itype}
                    if itype == "CommandExecution":
                        rec["command"] = item.get("command")
                        rec["exit_code"] = item.get("exit_code")
                        if include_tool_outputs and item.get("aggregated_output"):
                            rec["output"] = str(item["aggregated_output"])[:max_output_chars]
                    elif itype == "FileChange":
                        rec["changes"] = item.get("changes")
                    elif itype == "McpToolCall":
                        rec["server"] = item.get("server")
                        rec["tool"] = item.get("tool")
                        rec["status"] = item.get("status")
                    elif itype == "DynamicToolCall":
                        rec["tool"] = item.get("tool")
                        rec["arguments"] = item.get("arguments")
                    turn["tool_calls"].append(rec)
            elif pt == "task_complete":
                tid = p.get("turn_id") or "unknown"
                turn = get_or_create_turn(tid)
                turn["status"] = "completed"
                turn["duration_ms"] = p.get("duration_ms")
                if p.get("last_agent_message"):
                    turn["final_message"] = p["last_agent_message"]
                    last_agent_message = p["last_agent_message"]
            elif pt == "turn_aborted":
                tid = p.get("turn_id") or "unknown"
                turn = get_or_create_turn(tid)
                turn["status"] = "aborted"
                turn["abort_reason"] = p.get("reason")
                turn["duration_ms"] = p.get("duration_ms")

    trimmed_turns = turns[-max_turns:] if max_turns > 0 else turns
    return {
        "exists": True,
        "plan": latest_plan,
        "turns_count": len(turns),
        "turns": trimmed_turns,
        "final_message": last_agent_message,
        "token_usage": last_token_usage,
        "settings": last_settings,
    }


def tail_rollout_for_completion(
    rollout_path: str,
    start_offset: int = 0,
    timeout: float = 300.0,
    poll_interval: float = 0.4,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    stop_flag: Optional[Callable[[], bool]] = None,
    ignore_aborted_before_started: bool = True,
    on_poll: Optional[Callable[[], None]] = None,
) -> Tuple[str, Dict[str, Any], int]:
    """
    Tail a rollout JSONL file from `start_offset` until `task_complete` or `turn_aborted`.
    Returns (status, terminal_payload, end_offset).
    """
    deadline = time.time() + timeout
    pos = start_offset
    saw_start = False

    while time.time() < deadline:
        if on_poll:
            on_poll()
        if stop_flag and stop_flag():
            return "cancelled", {"reason": "cancelled"}, pos

        if rollout_path and os.path.exists(rollout_path):
            with open(rollout_path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(pos)
                while True:
                    line = f.readline()
                    if not line:
                        break
                    pos = f.tell()
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue

                    if obj.get("type") != "event_msg":
                        continue
                    p = obj.get("payload")
                    if not isinstance(p, dict):
                        continue
                    pt = p.get("type")
                    if on_event:
                        on_event(p)

                    if pt == "task_started":
                        saw_start = True
                    elif pt == "task_complete":
                        return "completed", p, pos
                    elif pt == "turn_aborted":
                        if ignore_aborted_before_started and not saw_start:
                            # Ignore phantom abort left over from short-lived goal bootstrap
                            continue
                        return "aborted", p, pos

        time.sleep(poll_interval)

    return "timeout", {"reason": f"Timed out after {timeout}s waiting for Codex completion"}, pos
