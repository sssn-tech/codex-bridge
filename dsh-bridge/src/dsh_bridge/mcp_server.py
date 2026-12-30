#!/usr/bin/env python3
"""
Zero-dependency Model Context Protocol (MCP) stdio server for dsh-bridge.

Exposes DeepSeek Harness (via `dsh --profile acp`) as an observable, parallelizable
executor with persistent sessions, matching codex-bridge conventions.

Works directly with Python 3.9+ standard library — no venv or pip install required.
"""
from __future__ import annotations

import atexit
import json
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

# Allow running directly via `python /path/to/src/dsh_bridge/mcp_server.py`
_SRC = str(Path(__file__).resolve().parent.parent)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from dsh_bridge import __version__
from dsh_bridge.engine import DshBridgeEngine

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")


TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "dsh_capabilities",
        "description": (
            "Discover local DeepSeek Harness CLI/ACP capabilities: dsh binary, version, "
            "logged-in DeepSeek Account models (e.g. DeepSeek-V4.1-Flash, DeepSeek-V4-Pro), "
            "supported reasoning efforts (off/low/high/max), and sandbox modes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Optional working directory for the ACP probe."},
                "refresh": {"type": "boolean", "default": False, "description": "Force fresh ACP probe instead of cached capabilities."},
            },
        },
    },
    {
        "name": "dsh_run",
        "description": (
            "Launch a new isolated DeepSeek Harness (`dsh --profile acp`) worker process in `cwd` and execute a task. "
            "Supports true N-way parallelism across disjoint directories/files: call multiple `dsh_run(..., wait=false)` "
            "with a shared `leader_task_id`, then wait with `dsh_wait`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Absolute path to the working directory for this worker."},
                "prompt": {"type": "string", "description": "Task instructions for DeepSeek Harness."},
                "model": {
                    "type": "string",
                    "description": (
                        "Model alias or ACP value. Recommended: 'flash' / 'deepseek-flash' (DeepSeek-V4.1-Flash, default) "
                        "or 'pro' / 'deepseek-v4-pro' (DeepSeek-V4-Pro). Also accepts 'provider/slug' or raw ACP JSON."
                    ),
                },
                "effort": {
                    "type": "string",
                    "enum": ["off", "low", "high", "max"],
                    "default": "high",
                    "description": "Reasoning effort level.",
                },
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                    "default": "workspace-write",
                    "description": "Sandbox mode passed via DSH_PERMISSION_MODE.",
                },
                "approval_policy": {
                    "type": "string",
                    "enum": ["auto", "leader", "reject"],
                    "description": (
                        "How to handle mid-turn ACP permission requests. Defaults to 'auto' for workspace-write/danger-full-access "
                        "and 'reject' for read-only. Use 'leader' to pause in waiting_for_leader and approve via dsh_reply_callback."
                    ),
                },
                "title": {"type": "string", "description": "Human-readable task label stored in the ledger."},
                "leader_task_id": {
                    "type": "string",
                    "description": "Correlation ID to group parallel workers belonging to one Leader task.",
                },
                "wait": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, wait until completion (or waiting_for_leader); if false, return run_id & session_id immediately for parallel fan-out.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "default": 120,
                    "description": "Wait timeout in seconds when wait=true (does NOT kill background execution). Keep <=150s.",
                },
                "execution_timeout_seconds": {
                    "type": "number",
                    "default": 3600,
                    "description": "Hard lifetime limit for the background worker process in seconds.",
                },
            },
            "required": ["cwd", "prompt"],
        },
    },
    {
        "name": "dsh_resume",
        "description": (
            "Send a follow-up prompt to an existing DeepSeek Harness session (`session_id`) via ACP `session/resume`, "
            "preserving full conversation context (even across MCP server restarts). Enforces single-writer safety per session."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Existing DeepSeek Harness session ID to resume."},
                "prompt": {"type": "string", "description": "Follow-up task instructions (e.g. fixes from Codex review)."},
                "cwd": {"type": "string", "description": "Working directory (optional if session is already recorded in ledger)."},
                "model": {"type": "string", "description": "Optional per-turn model override ('flash', 'pro', etc.)."},
                "effort": {"type": "string", "enum": ["off", "low", "high", "max"]},
                "sandbox": {"type": "string", "enum": ["read-only", "workspace-write", "danger-full-access"]},
                "approval_policy": {"type": "string", "enum": ["auto", "leader", "reject"]},
                "leader_task_id": {"type": "string"},
                "wait": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "number", "default": 120},
                "execution_timeout_seconds": {"type": "number", "default": 3600},
            },
            "required": ["session_id", "prompt"],
        },
    },
    {
        "name": "dsh_status",
        "description": (
            "Inspect live status, elapsed time, recent tool calls, token usage, message preview, and pending callbacks "
            "for a single run, a session, a leader_task_id group, or all active/recent parallel workers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Inspect one specific run."},
                "session_id": {"type": "string", "description": "Filter runs by session_id."},
                "leader_task_id": {"type": "string", "description": "Filter runs by leader_task_id."},
                "active_only": {"type": "boolean", "default": False, "description": "Only return in-flight runs."},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "dsh_wait",
        "description": (
            "Wait for one or more parallel dsh runs/sessions (or all runs under a leader_task_id) to finish, "
            "or wake immediately if any target run enters `waiting_for_leader` for a permission decision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_ids": {"type": "array", "items": {"type": "string"}},
                "session_ids": {"type": "array", "items": {"type": "string"}},
                "leader_task_id": {"type": "string", "description": "Wait on all runs sharing this leader_task_id."},
                "return_when": {
                    "type": "string",
                    "enum": ["all", "any"],
                    "default": "all",
                    "description": "'all' waits for every target run to reach a terminal state; 'any' returns on the first completion.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "default": 120,
                    "description": "Bounded wait timeout in seconds (keep <=150s).",
                },
            },
        },
    },
    {
        "name": "dsh_get_result",
        "description": (
            "Retrieve the full output of a run (`final_message`, all `tool_calls`, `usage`, `error`, and `trace_path`) "
            "by `run_id` or the latest run of `session_id`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "session_id": {"type": "string"},
                "include_thoughts": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "dsh_cancel",
        "description": (
            "Cancel an active DeepSeek Harness worker (`run_id` or `session_id`): sends ACP `session/cancel` "
            "and cleanly terminates the worker subprocess tree."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "dsh_list_sessions",
        "description": (
            "List persisted DeepSeek Harness sessions recorded by dsh-bridge (and optionally query native `dsh` sessions via ACP)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Optional working directory filter."},
                "leader_task_id": {"type": "string"},
                "include_dsh_native": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "dsh_reply_callback",
        "description": (
            "Respond to a pending `session/request_permission` callback when a worker is paused in `waiting_for_leader` "
            "(when `approval_policy='leader'`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "callback_id": {"type": "string", "description": "Pending callback_id from dsh_status / dsh_wait."},
                "decision": {
                    "type": "string",
                    "enum": ["allow_once", "allow_always", "reject_once", "reject_always", "cancel"],
                    "default": "allow_once",
                },
                "option_id": {"type": "string", "description": "Optional exact ACP optionId override."},
                "wait": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "number", "default": 120},
            },
            "required": ["callback_id"],
        },
    },
]


class MCPServer:
    """Minimal, spec-compliant stdio JSON-RPC 2.0 MCP server for dsh-bridge."""

    def __init__(self, engine: Optional[DshBridgeEngine] = None) -> None:
        self.engine = engine or DshBridgeEngine()
        atexit.register(self._cleanup)
        self._cleaned = False

    def _cleanup(self) -> None:
        if not self._cleaned:
            self._cleaned = True
            try:
                self.engine.shutdown()
            except Exception:
                pass

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Any:
        e = self.engine
        if name == "dsh_capabilities":
            return e.capabilities(
                cwd=args.get("cwd"),
                refresh=bool(args.get("refresh", False)),
            )
        if name == "dsh_run":
            return e.run(
                cwd=args["cwd"],
                prompt=args["prompt"],
                model=args.get("model"),
                effort=args.get("effort", "high"),
                sandbox=args.get("sandbox", "workspace-write"),
                approval_policy=args.get("approval_policy"),
                title=args.get("title"),
                leader_task_id=args.get("leader_task_id"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 120)),
                execution_timeout_seconds=float(args.get("execution_timeout_seconds", 3600)),
            )
        if name == "dsh_resume":
            return e.resume(
                session_id=args["session_id"],
                prompt=args["prompt"],
                cwd=args.get("cwd"),
                model=args.get("model"),
                effort=args.get("effort"),
                sandbox=args.get("sandbox"),
                approval_policy=args.get("approval_policy"),
                leader_task_id=args.get("leader_task_id"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 120)),
                execution_timeout_seconds=float(args.get("execution_timeout_seconds", 3600)),
            )
        if name == "dsh_status":
            return e.status(
                run_id=args.get("run_id"),
                session_id=args.get("session_id"),
                leader_task_id=args.get("leader_task_id"),
                active_only=bool(args.get("active_only", False)),
                limit=int(args.get("limit", 20)),
            )
        if name == "dsh_wait":
            return e.wait(
                run_ids=args.get("run_ids"),
                session_ids=args.get("session_ids"),
                leader_task_id=args.get("leader_task_id"),
                return_when=args.get("return_when", "all"),
                timeout_seconds=float(args.get("timeout_seconds", 120)),
            )
        if name == "dsh_get_result":
            return e.get_result(
                run_id=args.get("run_id"),
                session_id=args.get("session_id"),
                include_thoughts=bool(args.get("include_thoughts", False)),
            )
        if name == "dsh_cancel":
            return e.cancel(
                run_id=args.get("run_id"),
                session_id=args.get("session_id"),
            )
        if name == "dsh_list_sessions":
            return e.list_sessions(
                cwd=args.get("cwd"),
                leader_task_id=args.get("leader_task_id"),
                include_dsh_native=bool(args.get("include_dsh_native", False)),
                limit=int(args.get("limit", 50)),
            )
        if name == "dsh_reply_callback":
            return e.reply_callback(
                callback_id=args["callback_id"],
                decision=args.get("decision", "allow_once"),
                option_id=args.get("option_id"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 120)),
            )
        raise ValueError(f"Unknown tool: {name}")

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no id
        if req_id is None:
            return None

        if method == "initialize":
            client_ver = params.get("protocolVersion")
            negotiated = (
                client_ver
                if client_ver in SUPPORTED_PROTOCOL_VERSIONS
                else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "dsh-bridge", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_SPECS}}

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            try:
                result = self._dispatch_tool(tool_name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:
                err_payload = {"error": str(exc), "type": type(exc).__name__}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        try:
            for raw in sys.stdin:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception as exc:
                    resp = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    }
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
                    continue

                try:
                    resp = self.handle_message(msg)
                except Exception:
                    resp = {
                        "jsonrpc": "2.0",
                        "id": msg.get("id"),
                        "error": {"code": -32603, "message": traceback.format_exc()[-1000:]},
                    }
                if resp is not None:
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
        finally:
            self._cleanup()


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    server = MCPServer()
    server.serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
