"""Isolated ACP (Agent Client Protocol) stdio client for a single `dsh --profile acp` worker."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from dsh_bridge import __version__
from dsh_bridge.config import DshLaunchSpec


class ACPError(RuntimeError):
    """Raised when the ACP server returns a JSON-RPC error or exits unexpectedly."""

    def __init__(self, message: str, code: Optional[int] = None, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


NotificationHandler = Callable[[str, Dict[str, Any]], None]
ServerRequestHandler = Callable[[str, Dict[str, Any]], Dict[str, Any]]


def terminate_process_tree(proc: subprocess.Popen) -> None:
    """Terminate a subprocess and its entire child tree cleanly across Windows and POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            proc.wait(timeout=3)
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


class ACPProcessClient:
    """
    Manages one `dsh --profile acp` child process over NDJSON stdio.

    Thread-safe for sending requests/notifications while a dedicated reader thread
    dispatches responses, notifications, and server-to-client requests (e.g.
    `session/request_permission`).
    """

    def __init__(
        self,
        launch_spec: DshLaunchSpec,
        cwd: str,
        sandbox: str = "workspace-write",
        trace_path: Optional[Path] = None,
        on_notification: Optional[NotificationHandler] = None,
        on_server_request: Optional[ServerRequestHandler] = None,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.launch_spec = launch_spec
        self.cwd = str(Path(cwd).resolve())
        self.sandbox = sandbox
        self.trace_path = trace_path
        self.on_notification = on_notification
        self.on_server_request = on_server_request
        self.extra_env = extra_env or {}

        self._proc: Optional[subprocess.Popen] = None
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._next_id = 0
        self._closed = threading.Event()
        self._stderr_lines: List[str] = []
        self._trace_file: Optional[Any] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        env = os.environ.copy()
        env.update(self.launch_spec.extra_env)
        env["DSH_PERMISSION_MODE"] = self.sandbox
        env.update(self.extra_env)

        if self.trace_path is not None:
            self.trace_path.parent.mkdir(parents=True, exist_ok=True)
            self._trace_file = open(self.trace_path, "a", encoding="utf-8")

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        self._proc = subprocess.Popen(
            [*self.launch_spec.argv_prefix, "--profile", "acp"],
            cwd=self.cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )

        self._stderr_thread = threading.Thread(
            target=self._read_stderr_loop,
            name=f"dsh-acp-stderr-{self._proc.pid}",
            daemon=True,
        )
        self._stderr_thread.start()

        self._reader_thread = threading.Thread(
            target=self._read_stdout_loop,
            name=f"dsh-acp-stdout-{self._proc.pid}",
            daemon=True,
        )
        self._reader_thread.start()

    def _trace(self, direction: str, payload: Any) -> None:
        if self._trace_file is None:
            return
        try:
            rec = {"ts": time.time(), "dir": direction, "msg": payload}
            self._trace_file.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._trace_file.flush()
        except Exception:
            pass

    def _send_raw(self, obj: Dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise ACPError("ACP process is not running")
        line = json.dumps(obj, ensure_ascii=False)
        with self._write_lock:
            self._trace("out", obj)
            try:
                self._proc.stdin.write(line + "\n")
                self._proc.stdin.flush()
            except Exception as e:
                raise ACPError(f"Failed writing to ACP stdin: {e}") from e

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send_raw(payload)

    def request(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = 60.0,
    ) -> Any:
        event = threading.Event()
        holder: Dict[str, Any] = {"event": event, "response": None}
        with self._pending_lock:
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = holder

        payload: Dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        }
        try:
            self._send_raw(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise

        signaled = event.wait(timeout=timeout)
        with self._pending_lock:
            self._pending.pop(req_id, None)

        if not signaled:
            raise TimeoutError(f"ACP request '{method}' timed out after {timeout}s")

        resp = holder["response"]
        if resp is None:
            tail = " | ".join(self._stderr_lines[-5:])
            raise ACPError(f"ACP process closed while waiting for '{method}'. stderr: {tail}")
        if "error" in resp:
            err = resp["error"]
            raise ACPError(
                err.get("message") or str(err),
                code=err.get("code"),
                data=err.get("data"),
            )
        return resp.get("result")

    def _read_stderr_loop(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            for line in self._proc.stderr:
                s = line.rstrip()
                if s:
                    self._stderr_lines.append(s)
                    if len(self._stderr_lines) > 200:
                        self._stderr_lines = self._stderr_lines[-100:]
                    self._trace("stderr", s)
        except Exception:
            pass

    def _handle_server_request_async(self, req_id: Any, method: str, params: Dict[str, Any]) -> None:
        """Run server-to-client request handler on its own thread so stdout reading never stalls."""
        try:
            if self.on_server_request is not None:
                result = self.on_server_request(method, params)
                self._send_raw({"jsonrpc": "2.0", "id": req_id, "result": result})
            else:
                self._send_raw(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                    }
                )
        except Exception as e:
            try:
                self._send_raw(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(e)},
                    }
                )
            except Exception:
                pass

    def _read_stdout_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for raw in self._proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    self._trace("stdout_non_json", line)
                    continue

                self._trace("in", msg)

                # Response to an outgoing request
                if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
                    req_id = msg["id"]
                    with self._pending_lock:
                        holder = self._pending.get(req_id)
                    if holder is not None:
                        holder["response"] = msg
                        holder["event"].set()
                    continue

                # Server-to-client request (e.g. session/request_permission)
                if "id" in msg and "method" in msg:
                    t = threading.Thread(
                        target=self._handle_server_request_async,
                        args=(msg["id"], msg["method"], msg.get("params") or {}),
                        daemon=True,
                    )
                    t.start()
                    continue

                # Notification (e.g. session/update)
                if "method" in msg and self.on_notification is not None:
                    try:
                        self.on_notification(msg["method"], msg.get("params") or {})
                    except Exception:
                        pass
        finally:
            self._closed.set()
            with self._pending_lock:
                for holder in self._pending.values():
                    holder["event"].set()

    def initialize(self, timeout: float = 30.0) -> Dict[str, Any]:
        return self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "dsh-bridge", "version": __version__},
            },
            timeout=timeout,
        )

    def session_new(self, mcp_servers: Optional[List[Dict[str, Any]]] = None, timeout: float = 30.0) -> Dict[str, Any]:
        return self.request(
            "session/new",
            {"cwd": self.cwd, "mcpServers": mcp_servers or []},
            timeout=timeout,
        )

    def session_resume(
        self,
        session_id: str,
        mcp_servers: Optional[List[Dict[str, Any]]] = None,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        return self.request(
            "session/resume",
            {"sessionId": session_id, "cwd": self.cwd, "mcpServers": mcp_servers or []},
            timeout=timeout,
        )

    def session_list(self, cwd: Optional[str] = None, timeout: float = 30.0) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if cwd:
            params["cwd"] = str(Path(cwd).resolve())
        return self.request("session/list", params, timeout=timeout)

    def session_set_config_option(
        self,
        session_id: str,
        config_id: str,
        value: str,
        timeout: float = 20.0,
    ) -> Dict[str, Any]:
        return self.request(
            "session/set_config_option",
            {"sessionId": session_id, "configId": config_id, "value": value},
            timeout=timeout,
        )

    def session_prompt(
        self,
        session_id: str,
        prompt: str,
        timeout: Optional[float] = 3600.0,
    ) -> Dict[str, Any]:
        return self.request(
            "session/prompt",
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": prompt}],
            },
            timeout=timeout,
        )

    def session_cancel(self, session_id: str) -> None:
        self.notify("session/cancel", {"sessionId": session_id})

    def session_close(self, session_id: str, timeout: float = 10.0) -> None:
        try:
            self.request("session/close", {"sessionId": session_id}, timeout=timeout)
        except Exception:
            pass

    @property
    def stderr_tail(self) -> List[str]:
        return list(self._stderr_lines[-20:])

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin and not self._proc.stdin.closed:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.wait(timeout=2)
            except Exception:
                terminate_process_tree(self._proc)
            if self._reader_thread is not None and self._reader_thread.is_alive():
                self._reader_thread.join(timeout=1.0)
            if self._stderr_thread is not None and self._stderr_thread.is_alive():
                self._stderr_thread.join(timeout=1.0)
            for pipe in (self._proc.stdout, self._proc.stderr):
                try:
                    if pipe and not pipe.closed:
                        pipe.close()
                except Exception:
                    pass
        if self._trace_file is not None:
            try:
                self._trace_file.close()
            except Exception:
                pass
            self._trace_file = None
