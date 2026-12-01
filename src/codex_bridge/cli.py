#!/usr/bin/env python3
"""Standalone CLI for codex-bridge (for humans and shell-based agents without MCP)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from codex_bridge.engine import CodexBridgeEngine
from codex_bridge.mcp_server import MCPServer


def _out(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(prog="codex-bridge", description="Control OpenAI Codex as a real-time Executor / Sub-Agent.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("mcp", help="Run the MCP stdio server.")

    p_cap = sub.add_parser("capabilities", help="Inspect Codex models, reasoning efforts, permissions, and hooks.")
    p_cap.add_argument("--cwd", default=None)

    p_run = sub.add_parser("run", help="Launch a new Codex task.")
    p_run.add_argument("--cwd", required=True)
    p_run.add_argument("--prompt", default=None)
    p_run.add_argument("--mode", choices=["desktop_live", "headless_rpc"], default="desktop_live")
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--collaboration-mode", choices=["plan", "default"], default=None)
    p_run.add_argument("--plan", dest="collaboration_mode", action="store_const", const="plan")
    p_run.add_argument("--leader-approval", action="store_true")
    p_run.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max", "ultra"], default=None)
    p_run.add_argument("--sandbox", choices=["read-only", "workspace-write", "danger-full-access"], default="workspace-write")
    p_run.add_argument("--permissions", default=None)
    p_run.add_argument("--approval-policy", choices=["never", "on-request", "untrusted"], default="never")
    p_run.add_argument("--approvals-reviewer", choices=["auto_review", "user"], default="auto_review")
    p_run.add_argument("--approved-plan", default=None, help="Approved plan Markdown or path to a text file.")
    p_run.add_argument("--goal", default=None)
    p_run.add_argument("--goal-token-budget", type=int, default=None)
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--leader-task-id", default=None)
    p_run.add_argument("--output-schema", default=None, help="JSON string or path to schema file.")
    p_run.add_argument("--no-open", action="store_true")
    p_run.add_argument("--no-wait", action="store_true")
    p_run.add_argument("--trust-project", dest="trust_project", action="store_true", default=True, help="Auto-trust cwd in ~/.codex/config.toml (default: true).")
    p_run.add_argument("--no-trust-project", dest="trust_project", action="store_false", help="Do not auto-trust cwd in ~/.codex/config.toml.")
    p_run.add_argument("--timeout", type=float, default=300.0)

    p_send = sub.add_parser("send", help="Send a follow-up prompt to an existing thread.")
    p_send.add_argument("--thread", required=True)
    p_send.add_argument("--prompt", required=True)
    p_send.add_argument("--mode", choices=["auto", "desktop_live", "headless_rpc"], default="auto")
    p_send.add_argument("--model", default=None)
    p_send.add_argument("--collaboration-mode", choices=["plan", "default"], default=None)
    p_send.add_argument("--plan", dest="collaboration_mode", action="store_const", const="plan")
    p_send.add_argument("--leader-approval", action="store_true")
    p_send.add_argument("--effort", default=None)
    p_send.add_argument("--no-open", action="store_true")
    p_send.add_argument("--no-wait", action="store_true")
    p_send.add_argument("--timeout", type=float, default=300.0)

    p_res = sub.add_parser("result", help="Read structured result of a thread.")
    p_res.add_argument("--thread", required=True)
    p_res.add_argument("--include-tool-outputs", action="store_true")
    p_res.add_argument("--max-turns", type=int, default=5)

    p_thr = sub.add_parser("threads", help="List threads (Leader ledger by default).")
    p_thr.add_argument("--cwd", default=None)
    p_thr.add_argument("--all", action="store_true", help="Include non-Leader Codex threads.")
    p_thr.add_argument("--task", default=None, help="Filter by leader_task_id.")
    p_thr.add_argument("--limit", type=int, default=20)

    p_proj = sub.add_parser("projects", help="Manage Codex projects.")
    p_proj.add_argument("action", choices=["list", "read", "create", "update", "delete", "move"], default="list", nargs="?")
    p_proj.add_argument("--project-id", default=None)
    p_proj.add_argument("--name", default=None)
    p_proj.add_argument("--root", action="append", default=None)

    p_ev = sub.add_parser("events", help="Inspect Codex Hook & callback events.")
    p_ev.add_argument("--thread", default=None)
    p_ev.add_argument("--all", action="store_true", help="Include acknowledged events.")
    p_ev.add_argument("--ack", action="store_true")

    args = parser.parse_args()
    if args.cmd == "mcp":
        MCPServer().serve_stdio()
        return 0

    engine = CodexBridgeEngine()
    if args.cmd == "capabilities":
        _out(engine.capabilities(cwd=args.cwd))
    elif args.cmd == "run":
        approved_plan = args.approved_plan
        if approved_plan:
            try:
                plan_path = Path(approved_plan).expanduser()
                if plan_path.is_file():
                    approved_plan = plan_path.read_text(encoding="utf-8")
            except OSError:
                pass  # Literal Markdown may exceed filesystem path limits.
        schema = None
        if args.output_schema:
            p = Path(args.output_schema)
            schema = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else json.loads(args.output_schema)
        _out(
            engine.run(
                cwd=args.cwd,
                prompt=args.prompt,
                mode=args.mode,
                collaboration_mode=args.collaboration_mode,
                leader_approval=args.leader_approval,
                model=args.model,
                effort=args.effort,
                sandbox=args.sandbox,
                permissions=args.permissions,
                approval_policy=args.approval_policy,
                approvals_reviewer=args.approvals_reviewer,
                goal=args.goal,
                goal_token_budget=args.goal_token_budget,
                title=args.title,
                leader_task_id=args.leader_task_id,
                output_schema=schema,
                approved_plan=approved_plan,
                open_desktop=False if args.no_open else None,
                wait=not args.no_wait,
                trust_project=args.trust_project,
                timeout_seconds=args.timeout,
            )
        )
    elif args.cmd == "send":
        _out(
            engine.send(
                thread_id=args.thread,
                prompt=args.prompt,
                mode=args.mode,
                collaboration_mode=args.collaboration_mode,
                leader_approval=True if args.leader_approval else None,
                model=args.model,
                effort=args.effort,
                open_desktop=False if args.no_open else None,
                wait=not args.no_wait,
                timeout_seconds=args.timeout,
            )
        )
    elif args.cmd == "result":
        _out(engine.get_result(thread_id=args.thread, include_tool_outputs=args.include_tool_outputs, max_turns=args.max_turns))
    elif args.cmd == "threads":
        _out(engine.list_threads(cwd=args.cwd, leader_only=not args.all, leader_task_id=args.task, limit=args.limit))
    elif args.cmd == "projects":
        _out(engine.projects(action=args.action, project_id=args.project_id, name=args.name, roots=args.root))
    elif args.cmd == "events":
        _out(engine.events(thread_id=args.thread, unacked_only=not args.all, ack=args.ack))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
