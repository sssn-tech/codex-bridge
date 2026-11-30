"""Unit and MCP protocol smoke tests for codex-bridge."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

from codex_bridge.ledger import BridgeLedger
from codex_bridge.mcp_server import MCPServer, TOOL_SPECS
from codex_bridge.rollout import parse_rollout_summary


class TestBridgeCore(unittest.TestCase):
    def test_ledger_runs_events_callbacks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = BridgeLedger(Path(td) / "ledger.sqlite")
            rid = ledger.create_run(
                thread_id="thr_test_1",
                mode="desktop_live",
                cwd="/tmp",
                leader_task_id="task_42",
                title="[Leader/task_42] Test",
                model="gpt-6.2-sol",
                effort="low",
            )
            row = ledger.get_run(run_id=rid)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertEqual(row["thread_id"], "thr_test_1")
            self.assertEqual(row["leader_task_id"], "task_42")

            eid = ledger.record_event("codex_hook", "Stop", {"last_assistant_message": "done"}, thread_id="thr_test_1", run_id=rid)
            evs = ledger.list_events(thread_id="thr_test_1", unacked_only=True)
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["id"], eid)
            self.assertEqual(ledger.ack_events([eid]), 1)
            self.assertEqual(len(ledger.list_events(thread_id="thr_test_1", unacked_only=True)), 0)

            cid = ledger.create_callback(rid, "thr_test_1", "ask_leader", {"arguments": {"question": "JSON or TOML?"}})
            self.assertEqual(len(ledger.list_callbacks(status="pending")), 1)
            res = ledger.resolve_callback(cid, "TOML")
            self.assertIsNotNone(res)
            assert res is not None
            self.assertEqual(res["status"], "resolved")
            self.assertEqual(len(ledger.list_callbacks(status="pending")), 0)

    def test_rollout_parser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "rollout.jsonl"
            lines = [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1", "turn_attribution": {"turn_trigger": "queue"}}},
                {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1", "item": {"type": "UserMessage", "content": [{"text": "hi"}]}}},
                {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1", "item": {"type": "CommandExecution", "command": ["echo", "ok"], "exit_code": 0}}},
                {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1", "item": {"type": "AgentMessage", "phase": "final_answer", "content": [{"text": "ALL_OK"}]}}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "ALL_OK", "duration_ms": 1234}},
            ]
            rp.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
            summary = parse_rollout_summary(str(rp))
            self.assertTrue(summary["exists"])
            self.assertEqual(summary["turns_count"], 1)
            self.assertEqual(summary["final_message"], "ALL_OK")
            self.assertEqual(summary["turns"][0]["tool_calls"][0]["type"], "CommandExecution")

    def test_mcp_protocol_stdio_handshake_and_tools_list(self) -> None:
        mcp_script = str(SRC_DIR / "codex_bridge" / "mcp_server.py")
        proc = subprocess.Popen(
            [sys.executable, mcp_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdin and proc.stdout
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "0.1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
            ]
            for m in msgs:
                proc.stdin.write(json.dumps(m) + "\n")
            proc.stdin.flush()
            proc.stdin.close()
            out_lines = [json.loads(l) for l in proc.stdout.read().splitlines() if l.strip()]
            self.assertEqual(len(out_lines), 3)
            self.assertEqual(out_lines[0]["result"]["serverInfo"]["name"], "codex-bridge")
            self.assertEqual(len(out_lines[1]["result"]["tools"]), len(TOOL_SPECS))
            self.assertEqual(out_lines[2]["result"], {})
        finally:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.terminate()
            proc.wait(timeout=3)

    def test_hook_bridge_records_event_and_consumes_stop_directive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["CODEX_BRIDGE_HOME"] = td
            hook_script = str(SRC_DIR / "codex_bridge" / "hook_bridge.py")

            # Plant a one-shot Stop directive
            d_dir = Path(td) / "stop_directives"
            d_dir.mkdir(parents=True, exist_ok=True)
            (d_dir / "thr_hook_1.json").write_text(json.dumps({"reason": "Run pytest once more."}), encoding="utf-8")

            payload = {
                "hook_event_name": "Stop",
                "session_id": "thr_hook_1",
                "turn_id": "turn_1",
                "cwd": "/tmp",
                "model": "gpt-6.2-sol",
                "stop_hook_active": False,
                "last_assistant_message": "Done.",
            }
            res = subprocess.run(
                [sys.executable, hook_script, "Stop"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            out = json.loads(res.stdout.strip())
            self.assertEqual(out, {"decision": "block", "reason": "Run pytest once more."})

            ledger = BridgeLedger(Path(td) / "ledger.sqlite")
            evs = ledger.list_events(thread_id="thr_hook_1")
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["event_type"], "Stop")


if __name__ == "__main__":
    unittest.main()
