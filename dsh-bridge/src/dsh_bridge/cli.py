#!/usr/bin/env python3
"""Optional CLI entrypoint for invoking dsh-bridge outside an MCP client."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from dsh_bridge.engine import DshBridgeEngine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dsh-bridge", description="CLI for dsh-bridge (DeepSeek Harness ACP bridge)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cap = sub.add_parser("capabilities", help="Discover local dsh models and capabilities")
    p_cap.add_argument("--cwd", default=None)
    p_cap.add_argument("--refresh", action="store_true")

    p_run = sub.add_parser("run", help="Run a task in DeepSeek Harness")
    p_run.add_argument("--cwd", required=True)
    p_run.add_argument("--prompt", required=True)
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--effort", default="high", choices=["off", "low", "high", "max"])
    p_run.add_argument("--sandbox", default="workspace-write", choices=["read-only", "workspace-write", "danger-full-access"])
    p_run.add_argument("--approval-policy", default=None, choices=["auto", "leader", "reject"])
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--leader-task-id", default=None)
    p_run.add_argument("--timeout", type=float, default=300.0)

    p_res = sub.add_parser("resume", help="Resume an existing dsh session")
    p_res.add_argument("--session-id", required=True)
    p_res.add_argument("--prompt", required=True)
    p_res.add_argument("--cwd", default=None)
    p_res.add_argument("--model", default=None)
    p_res.add_argument("--effort", default=None, choices=["off", "low", "high", "max"])
    p_res.add_argument("--timeout", type=float, default=300.0)

    p_st = sub.add_parser("status", help="Inspect runs in the dsh-bridge ledger")
    p_st.add_argument("--run-id", default=None)
    p_st.add_argument("--session-id", default=None)
    p_st.add_argument("--leader-task-id", default=None)
    p_st.add_argument("--limit", type=int, default=20)

    p_ls = sub.add_parser("sessions", help="List persisted sessions")
    p_ls.add_argument("--cwd", default=None)
    p_ls.add_argument("--native", action="store_true")

    args = parser.parse_args(argv)
    engine = DshBridgeEngine()
    try:
        if args.cmd == "capabilities":
            out = engine.capabilities(cwd=args.cwd, refresh=args.refresh)
        elif args.cmd == "run":
            out = engine.run(
                cwd=args.cwd,
                prompt=args.prompt,
                model=args.model,
                effort=args.effort,
                sandbox=args.sandbox,
                approval_policy=args.approval_policy,
                title=args.title,
                leader_task_id=args.leader_task_id,
                wait=True,
                timeout_seconds=args.timeout,
            )
        elif args.cmd == "resume":
            out = engine.resume(
                session_id=args.session_id,
                prompt=args.prompt,
                cwd=args.cwd,
                model=args.model,
                effort=args.effort,
                wait=True,
                timeout_seconds=args.timeout,
            )
        elif args.cmd == "status":
            out = engine.status(
                run_id=args.run_id,
                session_id=args.session_id,
                leader_task_id=args.leader_task_id,
                limit=args.limit,
            )
        elif args.cmd == "sessions":
            out = engine.list_sessions(cwd=args.cwd, include_dsh_native=args.native)
        else:
            raise ValueError(f"Unknown command: {args.cmd}")

        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    finally:
        engine.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
