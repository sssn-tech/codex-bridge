#!/usr/bin/env python3
"""
Zero-dependency Model Context Protocol (MCP) stdio server for codex-bridge.

Works directly with Python 3.9+ standard library — no venv or pip install required.
Compatible with Antigravity, Claude Code, Cursor, Gemini CLI, and any MCP client.
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List

# Allow running directly via `python3 /path/to/src/codex_bridge/mcp_server.py`
_SRC = str(Path(__file__).resolve().parent.parent)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from codex_bridge import __version__
from codex_bridge.engine import CodexBridgeEngine

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")


TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "codex_capabilities",
        "description": (
            "Discover local Codex CLI/Desktop capabilities: available models and supported reasoning "
            "efforts (low/medium/high/xhigh/max/ultra), permission profiles, sandbox modes, and active hooks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Optional project path to inspect project-scoped hooks."},
                "include_hidden_models": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "codex_run",
        "description": (
            "Launch a new Codex Executor thread and run a task. "
            "Defaults to mode='desktop_live' so the human sees REAL-TIME streaming in Codex Desktop under the project with zero lock conflict. "
            "Use mode='headless_rpc' (or set output_schema / enable_ask_leader=true) for strict JSON output, mid-turn Leader callbacks, turn steering, or parallel background workers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "collaboration_mode": {"type": "string", "enum": ["plan", "default"]},
                "leader_approval": {"type": "boolean", "default": False, "description": "Route approvals to the Leader in either execution mode."},
                "approved_plan": {"type": "string", "description": "Approved plan Markdown to prepare before execution."},
                "cwd": {"type": "string", "description": "Absolute path to the working project directory."},
                "prompt": {"type": "string", "description": "Task instructions for Codex Executor."},
                "mode": {
                    "type": "string",
                    "enum": ["desktop_live", "headless_rpc"],
                    "default": "desktop_live",
                    "description": "desktop_live streams live in Codex Desktop; headless_rpc runs direct app-server RPC.",
                },
                "model": {"type": "string", "description": "Model slug from codex_capabilities (e.g. gpt-6.2-sol, gpt-6.2-astra, gpt-6-astra)."},
                "effort": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "xhigh", "max", "ultra"],
                    "description": "Reasoning effort level.",
                },
                "sandbox": {
                    "type": "string",
                    "enum": ["read-only", "workspace-write", "danger-full-access"],
                    "default": "workspace-write",
                    "description": "Sandbox policy (omit if passing `permissions`).",
                },
                "permissions": {
                    "type": "string",
                    "description": "Named permission profile ID (e.g. ':read-only', ':workspace', ':danger-full-access'). Mutually exclusive with `sandbox`.",
                },
                "approval_policy": {
                    "type": "string",
                    "enum": ["never", "on-request", "untrusted"],
                    "default": "never",
                },
                "approvals_reviewer": {
                    "type": "string",
                    "enum": ["auto_review", "user"],
                    "default": "auto_review",
                    "description": "auto_review uses Guardian risk review; user prompts human in Desktop.",
                },
                "goal": {
                    "type": "string",
                    "description": "Optional /goal long-running autonomous objective. When set, Codex works across turns until achieved.",
                },
                "goal_token_budget": {
                    "type": "integer",
                    "description": "Optional token budget when `goal` is set.",
                },
                "title": {"type": "string", "description": "Custom thread title shown in Codex Desktop sidebar."},
                "leader_task_id": {
                    "type": "string",
                    "description": "Leader correlation ID to group and trace multiple Codex runs belonging to one task.",
                },
                "output_schema": {
                    "type": "object",
                    "description": "Optional JSON Schema constraining final answer (automatically uses headless_rpc).",
                },
                "enable_ask_leader": {
                    "type": "boolean",
                    "default": False,
                    "description": "Attach `ask_leader` dynamic tool so Codex can pause mid-turn and ask Leader for decisions (uses headless_rpc).",
                },
                "open_desktop": {
                    "type": "boolean",
                    "description": "Open codex://threads/<id> in Codex Desktop. Defaults to true for desktop_live, false for headless_rpc.",
                },
                "wait": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true, wait until turn completes (or asks Leader); if false, return run_id/thread_id immediately for parallel work.",
                },
                "timeout_seconds": {"type": "number", "default": 300},
                "trust_project": {
                    "type": "boolean",
                    "default": True,
                    "description": "If true (default) and cwd is not yet trusted in ~/.codex/config.toml, mark it trusted so Codex Desktop does not downgrade sandbox to read-only.",
                },
                "developer_instructions": {"type": "string", "description": "Optional extra developer-level constraints for the thread."},
            },
            "required": ["cwd"],
        },
    },
    {
        "name": "codex_send",
        "description": (
            "Send a follow-up instruction to an existing Codex thread_id. "
            "In desktop_live mode, queues via `codex queue` so an open Desktop thread executes live immediately with zero lock conflict."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "collaboration_mode": {"type": "string", "enum": ["plan", "default"]},
                "leader_approval": {"type": "boolean", "description": "Route approvals to the Leader in either execution mode (omit to inherit from the thread's prior run)."},
                "thread_id": {"type": "string", "description": "Existing Codex thread UUID."},
                "prompt": {"type": "string", "description": "Follow-up prompt for Codex."},
                "mode": {"type": "string", "enum": ["auto", "desktop_live", "headless_rpc"], "default": "auto"},
                "model": {"type": "string"},
                "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max", "ultra"]},
                "sandbox": {"type": "string", "enum": ["read-only", "workspace-write", "danger-full-access"]},
                "approval_policy": {"type": "string", "enum": ["never", "on-request", "untrusted"]},
                "approvals_reviewer": {"type": "string", "enum": ["auto_review", "user"]},
                "output_schema": {"type": "object"},
                "open_desktop": {"type": "boolean"},
                "wait": {"type": "boolean", "default": True},
                "timeout_seconds": {"type": "number", "default": 300},
            },
            "required": ["thread_id", "prompt"],
        },
    },
    {
        "name": "codex_goal",
        "description": "Get, set, pause, resume, or clear the native Codex /goal state on a thread.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "action": {"type": "string", "enum": ["get", "set", "pause", "resume", "clear"], "default": "get"},
                "objective": {"type": "string", "description": "Goal objective text (required for action='set')."},
                "token_budget": {"type": "integer"},
                "open_desktop": {"type": "boolean", "default": False},
            },
            "required": ["thread_id"],
        },
    },
    {
        "name": "codex_steer",
        "description": "Inject mid-turn steering guidance into an actively running headless_rpc Codex turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Steering instruction to inject mid-turn."},
                "run_id": {"type": "string"},
                "thread_id": {"type": "string"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "codex_interrupt",
        "description": "Interrupt/stop an actively running Codex turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "thread_id": {"type": "string"},
            },
        },
    },
    {
        "name": "codex_status",
        "description": "Check status of a specific run/thread or list recent Leader-initiated runs, pending callbacks, and unacknowledged Hook events.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "thread_id": {"type": "string"},
                "leader_task_id": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "codex_wait",
        "description": "Wait for one or more async Codex runs/threads to finish or pause with a waiting_for_leader callback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_ids": {"type": "array", "items": {"type": "string"}},
                "thread_ids": {"type": "array", "items": {"type": "string"}},
                "timeout_seconds": {"type": "number", "default": 300},
            },
        },
    },
    {
        "name": "codex_get_result",
        "description": "Read a clean, Leader-friendly summary of a Codex thread (final message, tool calls, token usage, goal status, codex:// deep link) without acquiring writer locks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "run_id": {"type": "string"},
                "include_tool_outputs": {"type": "boolean", "default": False},
                "max_turns": {"type": "integer", "default": 5},
            },
        },
    },
    {
        "name": "codex_list_threads",
        "description": "List Codex conversation threads. Defaults to leader_only=true (traceable Leader ledger); set leader_only=false to browse all local Codex threads.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Filter by exact project working directory."},
                "leader_only": {"type": "boolean", "default": True},
                "leader_task_id": {"type": "string"},
                "search_term": {"type": "string"},
                "archived": {"type": "boolean"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "codex_read_thread",
        "description": "Inspect full multi-turn trajectory of a Codex thread (read-only, zero lock conflict).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "max_turns": {"type": "integer", "default": 20},
                "include_tool_outputs": {"type": "boolean", "default": False},
            },
            "required": ["thread_id"],
        },
    },
    {
        "name": "codex_manage_thread",
        "description": "Manage a Codex thread: open in Desktop, rename, archive, unarchive, fork, revert, delete, or move sidebar section.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": ["open_desktop", "rename", "archive", "unarchive", "delete", "fork", "revert", "move_section"],
                },
                "name": {"type": "string", "description": "New name when action='rename'."},
                "last_turn_id": {"type": "string", "description": "Turn ID for fork/revert."},
                "section_id": {"type": "string", "description": "Target sidebar section ID for move_section (null to unsection)."},
            },
            "required": ["thread_id", "action"],
        },
    },
    {
        "name": "codex_projects",
        "description": "Manage Codex Desktop/App-Server projects: list, read, create, update, delete, or reorder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "read", "create", "update", "delete", "move"], "default": "list"},
                "project_id": {"type": "string"},
                "name": {"type": "string"},
                "roots": {"type": "array", "items": {"type": "string"}, "description": "List of absolute directory paths for the project."},
                "before_project_id": {"type": "string"},
            },
        },
    },
    {
        "name": "codex_events",
        "description": "Read incoming wakeup events from Codex Hooks (Stop, PermissionRequest, PostToolUse, SessionEnd, Interrupt) and pending ask_leader callbacks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "event_type": {"type": "string"},
                "since_id": {"type": "integer"},
                "unacked_only": {"type": "boolean", "default": True},
                "ack": {"type": "boolean", "default": False, "description": "Mark returned events as acknowledged."},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "codex_reply_callback",
        "description": "Reply to a pending `ask_leader` dynamic tool call or approval callback, unblocking the paused Codex Executor turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "callback_id": {"type": "string"},
                "answer": {"type": "string", "description": "Leader's decision/answer to return to Codex."},
                "success": {"type": "boolean", "default": True},
                "decision": {"type": "string", "enum": ["accept", "acceptForSession", "decline", "cancel"], "description": "Optional explicit approval decision (e.g. 'accept' or 'decline')."},
                "wait": {"type": "boolean", "default": True, "description": "Wait for the resumed turn to finish or ask again."},
                "timeout_seconds": {"type": "number", "default": 180},
            },
            "required": ["callback_id", "answer"],
        },
    },
]


class MCPServer:
    def __init__(self) -> None:
        self.engine = CodexBridgeEngine()

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Any:
        e = self.engine
        if name == "codex_capabilities":
            return e.capabilities(
                cwd=args.get("cwd"),
                include_hidden_models=bool(args.get("include_hidden_models", False)),
            )
        if name == "codex_run":
            return e.run(
                cwd=args["cwd"],
                prompt=args.get("prompt"),
                mode=args.get("mode", "desktop_live"),
                collaboration_mode=args.get("collaboration_mode"),
                approved_plan=args.get("approved_plan"),
                leader_approval=bool(args.get("leader_approval", False)),
                model=args.get("model"),
                effort=args.get("effort"),
                sandbox=args.get("sandbox", "workspace-write"),
                permissions=args.get("permissions"),
                approval_policy=args.get("approval_policy", "never"),
                approvals_reviewer=args.get("approvals_reviewer", "auto_review"),
                goal=args.get("goal"),
                goal_token_budget=args.get("goal_token_budget"),
                title=args.get("title"),
                leader_task_id=args.get("leader_task_id"),
                output_schema=args.get("output_schema"),
                enable_ask_leader=bool(args.get("enable_ask_leader", False)),
                open_desktop=args.get("open_desktop"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 300)),
                trust_project=bool(args.get("trust_project", True)),
                developer_instructions=args.get("developer_instructions"),
            )
        if name == "codex_send":
            return e.send(
                thread_id=args["thread_id"],
                prompt=args["prompt"],
                mode=args.get("mode", "auto"),
                collaboration_mode=args.get("collaboration_mode"),
                leader_approval=args.get("leader_approval"),
                model=args.get("model"),
                effort=args.get("effort"),
                sandbox=args.get("sandbox"),
                approval_policy=args.get("approval_policy"),
                approvals_reviewer=args.get("approvals_reviewer"),
                output_schema=args.get("output_schema"),
                open_desktop=args.get("open_desktop"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 300)),
            )
        if name == "codex_goal":
            return e.manage_goal(
                thread_id=args["thread_id"],
                action=args.get("action", "get"),
                objective=args.get("objective"),
                token_budget=args.get("token_budget"),
                open_desktop=bool(args.get("open_desktop", False)),
            )
        if name == "codex_steer":
            return e.steer(
                message=args["message"],
                run_id=args.get("run_id"),
                thread_id=args.get("thread_id"),
            )
        if name == "codex_interrupt":
            return e.interrupt(run_id=args.get("run_id"), thread_id=args.get("thread_id"))
        if name == "codex_status":
            return e.status(
                run_id=args.get("run_id"),
                thread_id=args.get("thread_id"),
                leader_task_id=args.get("leader_task_id"),
                limit=int(args.get("limit", 15)),
            )
        if name == "codex_wait":
            return e.wait(
                run_ids=args.get("run_ids"),
                thread_ids=args.get("thread_ids"),
                timeout_seconds=float(args.get("timeout_seconds", 300)),
            )
        if name == "codex_get_result":
            return e.get_result(
                thread_id=args.get("thread_id"),
                run_id=args.get("run_id"),
                include_tool_outputs=bool(args.get("include_tool_outputs", False)),
                max_turns=int(args.get("max_turns", 5)),
            )
        if name == "codex_list_threads":
            return e.list_threads(
                cwd=args.get("cwd"),
                leader_only=bool(args.get("leader_only", True)),
                leader_task_id=args.get("leader_task_id"),
                search_term=args.get("search_term"),
                archived=args.get("archived"),
                limit=int(args.get("limit", 20)),
            )
        if name == "codex_read_thread":
            return e.read_thread(
                thread_id=args["thread_id"],
                max_turns=int(args.get("max_turns", 20)),
                include_tool_outputs=bool(args.get("include_tool_outputs", False)),
            )
        if name == "codex_manage_thread":
            return e.manage_thread(
                thread_id=args["thread_id"],
                action=args["action"],
                name=args.get("name"),
                last_turn_id=args.get("last_turn_id"),
                section_id=args.get("section_id"),
            )
        if name == "codex_projects":
            return e.projects(
                action=args.get("action", "list"),
                project_id=args.get("project_id"),
                name=args.get("name"),
                roots=args.get("roots"),
                before_project_id=args.get("before_project_id"),
            )
        if name == "codex_events":
            return e.events(
                thread_id=args.get("thread_id"),
                event_type=args.get("event_type"),
                since_id=args.get("since_id"),
                unacked_only=bool(args.get("unacked_only", True)),
                ack=bool(args.get("ack", False)),
                limit=int(args.get("limit", 30)),
            )
        if name == "codex_reply_callback":
            return e.reply_callback(
                callback_id=args["callback_id"],
                answer=args["answer"],
                success=bool(args.get("success", True)),
                decision=args.get("decision"),
                wait=bool(args.get("wait", True)),
                timeout_seconds=float(args.get("timeout_seconds", 180)),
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
            negotiated = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "codex-bridge", "version": __version__},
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
                            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
                        ],
                        "isError": False,
                    },
                }
            except Exception as e:
                err_payload = {"error": str(e), "type": type(e).__name__}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(err_payload, ensure_ascii=False, indent=2)}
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
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception as e:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {e}"},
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


def main() -> int:
    server = MCPServer()
    server.serve_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
