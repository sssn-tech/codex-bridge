#!/usr/bin/env python3
"""
Codex lifecycle Hook bridge (Stop, PermissionRequest, PostToolUse, SessionEnd, Interrupt).

Reads Codex hook JSON payload from stdin, persists the event into ~/.codex-bridge/ledger.sqlite
and ~/.codex-bridge/events.jsonl so any Leader agent can observe or be woken up by Codex, and
supports optional Leader-planted Stop continuation directives.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict

# Allow direct invocation as a standalone script without editable install
_SRC = str(Path(__file__).resolve().parent.parent)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from codex_bridge.config import get_bridge_home, get_events_jsonl_path
from codex_bridge.ledger import BridgeLedger


def _consume_stop_directive(session_id: str) -> Dict[str, Any]:
    """
    If a Leader agent placed a one-shot continuation file at
    ~/.codex-bridge/stop_directives/<session_id>.json, consume it and instruct
    Codex's Stop hook to continue with the provided reason.
    """
    if not session_id:
        return {}
    d_path = get_bridge_home() / "stop_directives" / f"{session_id}.json"
    if not d_path.is_file():
        return {}
    try:
        data = json.loads(d_path.read_text(encoding="utf-8"))
        d_path.unlink(missing_ok=True)
        reason = data.get("reason")
        if reason:
            return {"decision": "block", "reason": str(reason)}
    except Exception:
        pass
    return {}


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        sys.stdout.write("{}\n")
        return 0

    try:
        payload: Dict[str, Any] = json.loads(raw)
    except Exception:
        sys.stdout.write("{}\n")
        return 0

    event_name = payload.get("hook_event_name") or (sys.argv[1] if len(sys.argv) > 1 else "Unknown")
    session_id = payload.get("session_id")
    turn_id = payload.get("turn_id")

    run = None
    try:
        ledger = BridgeLedger()
        run = ledger.get_run(thread_id=session_id) if session_id else None
        run_id = run["run_id"] if run else None

        compact_payload = {
            "hook_event_name": event_name,
            "session_id": session_id,
            "turn_id": turn_id,
            "cwd": payload.get("cwd"),
            "model": payload.get("model"),
            "permission_mode": payload.get("permission_mode"),
            "tool_name": payload.get("tool_name"),
            "last_assistant_message": (payload.get("last_assistant_message") or "")[:1500]
            if payload.get("last_assistant_message")
            else None,
            "stop_hook_active": payload.get("stop_hook_active"),
        }
        ledger.record_event(
            source="codex_hook",
            event_type=event_name,
            payload=compact_payload,
            thread_id=session_id,
            turn_id=turn_id,
            run_id=run_id,
        )

        # Append to events.jsonl for lightweight external file watchers / webhooks
        ev_file = get_events_jsonl_path()
        record = {"ts": time.time(), "event_type": event_name, "run_id": run_id, **compact_payload}
        with open(ev_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        if event_name == "Stop" and run_id and payload.get("last_assistant_message"):
            ledger.update_run(run_id, last_message=payload["last_assistant_message"])
    except Exception:
        # Never block Codex due to hook storage issues
        pass

    if event_name == "PermissionRequest" and run and run.get("meta", {}).get("leader_approval"):
        cb_id = ledger.create_callback(
            run["run_id"], session_id, "PermissionRequest",
            {key: payload.get(key) for key in ("tool_name", "tool_input", "cwd", "permission_mode")},
            turn_id=turn_id,
        )
        ledger.update_run(run["run_id"], status="waiting_for_leader")
        deadline = time.monotonic() + float(os.environ.get("CODEX_BRIDGE_APPROVAL_TIMEOUT", "110"))
        while time.monotonic() < deadline:
            callback = ledger.get_callback(cb_id)
            if callback and callback["status"] == "resolved":
                denied = callback.get("decision") in ("decline", "cancel", "deny")
                decision = {"behavior": "deny" if denied else "allow"}
                if denied:
                    decision["message"] = callback.get("reply_text") or "Denied by Leader."
                ledger.update_run(run["run_id"], status="running")
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))
                return 0
            time.sleep(0.25)
        ledger.expire_callback(cb_id)
        ledger.update_run(run["run_id"], status="running")
        print("{}")
        return 0

    # Event-specific stdout contract
    if event_name == "Stop":
        if not payload.get("stop_hook_active"):
            directive = _consume_stop_directive(session_id or "")
            if directive:
                sys.stdout.write(json.dumps(directive, ensure_ascii=False) + "\n")
                return 0
        sys.stdout.write("{}\n")
        return 0

    if event_name in ("Interrupt", "SessionEnd", "PostToolUse", "PreToolUse", "PermissionRequest"):
        sys.stdout.write("{}\n")
        return 0

    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
