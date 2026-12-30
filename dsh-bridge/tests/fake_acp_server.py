#!/usr/bin/env python3
"""Deterministic fake `dsh --profile acp` server for unit testing dsh-bridge."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid

CONFIG_OPTIONS = [
    {
        "id": "model",
        "name": "Model",
        "category": "model",
        "type": "select",
        "currentValue": '["deepseek-official","deepseek-v4-flash"]',
        "options": [
            {
                "group": "deepseek-official",
                "name": "DeepSeek API",
                "options": [
                    {"value": '["deepseek-official","deepseek-v4-flash"]', "name": "deepseek-v4-flash"}
                ],
            },
            {
                "group": "deepseek-account",
                "name": "DeepSeek Account",
                "options": [
                    {"value": '["deepseek-account","deepseek-flash"]', "name": "DeepSeek-V4.1-Flash"},
                    {"value": '["deepseek-account","deepseek-v4-pro"]', "name": "DeepSeek-V4-Pro"},
                ],
            },
        ],
    },
    {
        "id": "reasoning_effort",
        "name": "Reasoning effort",
        "category": "thought_level",
        "type": "select",
        "currentValue": "high",
        "options": [
            {"value": "off", "name": "Off"},
            {"value": "low", "name": "Low"},
            {"value": "high", "name": "High"},
            {"value": "max", "name": "Max"},
        ],
    },
]


def main() -> int:
    if "--version" in sys.argv:
        print("0.3.0-fake")
        return 0

    write_lock = threading.Lock()
    state = {
        "model": '["deepseek-official","deepseek-v4-flash"]',
        "effort": "high",
        "sessions": [],
        "cancelled": threading.Event(),
        "perm_event": threading.Event(),
        "perm_response": None,
        "perm_req_id": 9000,
    }

    def send(obj):
        with write_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def handle_prompt(req_id, params):
        session_id = params.get("sessionId", "unknown")
        text = "".join(p.get("text", "") for p in params.get("prompt") or [])
        sandbox = os.environ.get("DSH_PERMISSION_MODE", "workspace-write")

        # Simulate tool call notification
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc_1",
                        "title": "pwsh",
                        "status": "in_progress",
                    },
                },
            }
        )

        # Optional delay for concurrency / cancel testing: "SLEEP:0.5"
        if "SLEEP:" in text:
            try:
                sec = float(text.split("SLEEP:", 1)[1].split()[0])
            except Exception:
                sec = 0.2
            end = time.time() + sec
            while time.time() < end:
                if state["cancelled"].is_set():
                    send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "cancelled"}})
                    return
                time.sleep(0.02)

        # Optional permission request: "ASK_PERM"
        perm_choice = None
        if "ASK_PERM" in text:
            state["perm_event"].clear()
            state["perm_response"] = None
            state["perm_req_id"] += 1
            pid = state["perm_req_id"]
            send(
                {
                    "jsonrpc": "2.0",
                    "id": pid,
                    "method": "session/request_permission",
                    "params": {
                        "sessionId": session_id,
                        "toolCall": {"toolCallId": "tc_perm", "title": "Write external file"},
                        "options": [
                            {"optionId": "opt_allow_once", "kind": "allow_once", "name": "Allow once"},
                            {"optionId": "opt_allow_always", "kind": "allow_always", "name": "Allow always"},
                            {"optionId": "opt_reject_once", "kind": "reject_once", "name": "Reject"},
                        ],
                    },
                }
            )
            state["perm_event"].wait(timeout=15.0)
            perm_choice = state["perm_response"]

        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "tc_1",
                        "status": "completed",
                    },
                },
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": "thinking..."},
                    },
                },
            }
        )
        reply = f"ECHO[{session_id}|model={state['model']}|effort={state['effort']}|sandbox={sandbox}|perm={perm_choice}]: {text}"
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": reply},
                    },
                },
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "usage_update",
                        "used": 1234,
                        "size": 1048576,
                    },
                },
            }
        )
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)

        # Client response to our server-to-client permission request
        if "id" in msg and "method" not in msg:
            state["perm_response"] = msg.get("result")
            state["perm_event"].set()
            continue

        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": 1,
                        "agentInfo": {"name": "fake-dsh-acp", "version": "0.0.1"},
                        "agentCapabilities": {"sessionCapabilities": {"close": {}, "list": {}, "resume": {}}},
                        "authMethods": [],
                    },
                }
            )
        elif method == "session/new":
            sid = f"fake-sess-{uuid.uuid4().hex[:8]}"
            state["sessions"].append({"sessionId": sid, "cwd": params.get("cwd", os.getcwd())})
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid, "configOptions": CONFIG_OPTIONS}})
        elif method == "session/resume":
            sid = params.get("sessionId")
            send({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": CONFIG_OPTIONS}})
        elif method == "session/list":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessions": state["sessions"]}})
        elif method == "session/set_config_option":
            cid = params.get("configId")
            val = params.get("value")
            if cid == "model":
                state["model"] = val
            elif cid == "reasoning_effort":
                state["effort"] = val
            send({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": CONFIG_OPTIONS}})
        elif method == "session/prompt":
            state["cancelled"].clear()
            t = threading.Thread(target=handle_prompt, args=(req_id, params), daemon=True)
            t.start()
        elif method == "session/cancel":
            state["cancelled"].set()
        elif method == "session/close":
            send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        else:
            if req_id is not None:
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown: {method}"}})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
