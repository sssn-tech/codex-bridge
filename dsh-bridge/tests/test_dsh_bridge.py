"""Comprehensive unit tests for dsh-bridge (engine, MCP server, parallel workers, callbacks)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from dsh_bridge.config import DshLaunchSpec, resolve_model_value
from dsh_bridge.engine import DshBridgeEngine
from dsh_bridge.mcp_server import MCPServer

FAKE_SERVER = str(ROOT / "tests" / "fake_acp_server.py")


class DshBridgeUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.work_a = self.tmp_dir / "work_a"
        self.work_b = self.tmp_dir / "work_b"
        self.work_c = self.tmp_dir / "work_c"
        for d in (self.work_a, self.work_b, self.work_c):
            d.mkdir()

        self.launch_spec = DshLaunchSpec(
            dsh_cmd=FAKE_SERVER,
            argv_prefix=[sys.executable, FAKE_SERVER],
            extra_env={},
            source="test-fake",
        )
        self.engine = DshBridgeEngine(
            launch_spec=self.launch_spec,
            ledger_path=self.tmp_dir / "ledger.db",
            traces_dir=self.tmp_dir / "traces",
        )
        self.server = MCPServer(engine=self.engine)

    def tearDown(self) -> None:
        self.engine.shutdown()
        self._tmp.cleanup()

    def test_model_alias_resolution(self) -> None:
        self.assertEqual(resolve_model_value(None)[0], '["deepseek-account","deepseek-flash"]')
        self.assertEqual(resolve_model_value("flash")[0], '["deepseek-account","deepseek-flash"]')
        self.assertEqual(resolve_model_value("pro")[0], '["deepseek-account","deepseek-v4-pro"]')
        self.assertEqual(resolve_model_value("deepseek-v4-pro")[0], '["deepseek-account","deepseek-v4-pro"]')
        self.assertEqual(
            resolve_model_value("deepseek-official/deepseek-v4-flash")[0],
            '["deepseek-official","deepseek-v4-flash"]',
        )
        self.assertEqual(
            resolve_model_value('["custom","m1"]')[0],
            '["custom","m1"]',
        )

    def test_mcp_protocol_handshake_and_tools_list(self) -> None:
        init = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "dsh-bridge")
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")

        ping = self.server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

        tools_resp = self.server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        names = {t["name"] for t in tools_resp["result"]["tools"]}
        expected = {
            "dsh_capabilities",
            "dsh_run",
            "dsh_resume",
            "dsh_status",
            "dsh_wait",
            "dsh_get_result",
            "dsh_cancel",
            "dsh_list_sessions",
            "dsh_reply_callback",
        }
        self.assertEqual(names, expected)

    def test_capabilities_discovery(self) -> None:
        caps = self.engine.capabilities(cwd=str(self.work_a))
        self.assertEqual(caps["dsh_version"], "0.3.0-fake")
        self.assertTrue(caps["account_logged_in"])
        slugs = {m["slug"] for m in caps["models"]}
        self.assertIn("deepseek-flash", slugs)
        self.assertIn("deepseek-v4-pro", slugs)

    def test_sync_run_and_get_result(self) -> None:
        res = self.engine.run(
            cwd=str(self.work_a),
            prompt="hello world",
            model="pro",
            effort="low",
            sandbox="workspace-write",
            title="Unit test run",
            wait=True,
            timeout_seconds=15.0,
        )
        self.assertEqual(res["status"], "completed")
        self.assertIn('model=["deepseek-account","deepseek-v4-pro"]', res["final_message"])
        self.assertIn("effort=low", res["final_message"])
        self.assertIn("sandbox=workspace-write", res["final_message"])
        self.assertEqual(res["usage"]["used"], 1234)
        self.assertEqual(res["tool_calls_count"], 1)
        self.assertTrue(Path(res["trace_path"]).is_file())

        full = self.engine.get_result(run_id=res["run_id"], include_thoughts=True)
        self.assertEqual(full["thought_text"], "thinking...")

    def test_parallel_three_workers(self) -> None:
        t0 = time.monotonic()
        r1 = self.engine.run(
            cwd=str(self.work_a),
            prompt="SLEEP:0.8 worker-1",
            model="flash",
            leader_task_id="parallel-demo",
            wait=False,
        )
        r2 = self.engine.run(
            cwd=str(self.work_b),
            prompt="SLEEP:0.8 worker-2",
            model="pro",
            leader_task_id="parallel-demo",
            wait=False,
        )
        r3 = self.engine.run(
            cwd=str(self.work_c),
            prompt="SLEEP:0.8 worker-3",
            model="flash",
            sandbox="read-only",
            leader_task_id="parallel-demo",
            wait=False,
        )

        # Each async launch already has a distinct run_id and session_id
        self.assertEqual(len({r1["run_id"], r2["run_id"], r3["run_id"]}), 3)
        self.assertEqual(len({r1["session_id"], r2["session_id"], r3["session_id"]}), 3)

        waited = self.engine.wait(leader_task_id="parallel-demo", return_when="all", timeout_seconds=15.0)
        elapsed = time.monotonic() - t0
        self.assertFalse(waited["timed_out"])
        self.assertEqual(len(waited["runs"]), 3)
        for run in waited["runs"]:
            self.assertEqual(run["status"], "completed")
        # Concurrency check: 3 x 0.8s sequential would be > 2.4s + process startup;
        # parallel should complete well under 2.4s of sleep overhead.
        self.assertLess(elapsed, 6.0)

    def test_resume_and_single_writer_lock(self) -> None:
        first = self.engine.run(
            cwd=str(self.work_a),
            prompt="initial turn",
            model="flash",
            wait=True,
            timeout_seconds=15.0,
        )
        sid = first["session_id"]
        self.assertTrue(sid)

        # Start an async resume that takes ~1.2s
        second = self.engine.resume(
            session_id=sid,
            prompt="SLEEP:1.2 second turn",
            wait=False,
        )
        # Concurrent resume on the SAME session must be rejected cleanly
        with self.assertRaises(RuntimeError):
            self.engine.resume(session_id=sid, prompt="colliding turn", wait=False)

        waited = self.engine.wait(run_ids=[second["run_id"]], timeout_seconds=15.0)
        self.assertEqual(waited["runs"][0]["status"], "completed")
        self.assertEqual(waited["runs"][0]["session_id"], sid)
        self.assertIn("second turn", waited["runs"][0]["final_message"])

    def test_permission_auto_reject_and_leader_callback(self) -> None:
        # 1. Auto-approve
        auto_res = self.engine.run(
            cwd=str(self.work_a),
            prompt="ASK_PERM auto test",
            approval_policy="auto",
            wait=True,
            timeout_seconds=15.0,
        )
        self.assertEqual(auto_res["status"], "completed")
        self.assertIn("opt_allow_always", auto_res["final_message"])

        # 2. Auto-reject (default for read-only)
        rej_res = self.engine.run(
            cwd=str(self.work_a),
            prompt="ASK_PERM reject test",
            sandbox="read-only",
            wait=True,
            timeout_seconds=15.0,
        )
        self.assertEqual(rej_res["status"], "completed")
        self.assertIn("opt_reject_once", rej_res["final_message"])

        # 3. Leader callback interception
        leader_run = self.engine.run(
            cwd=str(self.work_a),
            prompt="ASK_PERM leader test",
            approval_policy="leader",
            wait=False,
        )
        paused = self.engine.wait(run_ids=[leader_run["run_id"]], timeout_seconds=15.0)
        self.assertEqual(paused["runs"][0]["status"], "waiting_for_leader")
        self.assertEqual(len(paused["pending_callbacks"]), 1)
        cb_id = paused["pending_callbacks"][0]["callback_id"]

        resumed = self.engine.reply_callback(
            callback_id=cb_id,
            decision="allow_once",
            wait=True,
            timeout_seconds=15.0,
        )
        self.assertEqual(resumed["status"], "completed")
        self.assertIn("opt_allow_once", resumed["final_message"])

    def test_cancel_active_worker(self) -> None:
        run = self.engine.run(
            cwd=str(self.work_a),
            prompt="SLEEP:10 long task",
            wait=False,
        )
        cancelled = self.engine.cancel(run_id=run["run_id"])
        self.assertEqual(cancelled["status"], "cancelled")

        st = self.engine.status(active_only=True)
        self.assertEqual(st["active_workers"], 0)

    def test_mcp_tools_call_dispatch(self) -> None:
        resp = self.server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "dsh_run",
                    "arguments": {
                        "cwd": str(self.work_a),
                        "prompt": "via mcp",
                        "model": "flash",
                        "wait": True,
                        "timeout_seconds": 15,
                    },
                },
            }
        )
        self.assertFalse(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["status"], "completed")
        self.assertIn("via mcp", payload["final_message"])


if __name__ == "__main__":
    unittest.main()
