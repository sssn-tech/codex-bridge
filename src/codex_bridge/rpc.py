"""Thread-safe JSON-RPC 2.0 clients for Codex app-server (stdio and Unix WebSocket daemon)."""
from __future__ import annotations

import base64
import json
import os
import queue
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .config import fast_stdio_cmd, find_codex_bin, get_daemon_socket_path


class RPCError(RuntimeError):
    def __init__(self, method: str, error: Any):
        self.method = method
        self.error = error
        super().__init__(f"Codex RPC error on {method}: {error}")


class StdioAppServerClient:
    """Thread-safe JSON-RPC 2.0 client over `codex app-server --stdio`."""

    def __init__(
        self,
        cmd: Optional[List[str]] = None,
        client_name: str = "codex_bridge_leader",
        client_title: str = "Codex Bridge Leader",
        lightweight: bool = True,
        extra_config: Optional[List[str]] = None,
    ):
        if cmd is None:
            if lightweight:
                cmd = fast_stdio_cmd(extra_config=extra_config)
            else:
                cmd = [find_codex_bin()]
                if extra_config:
                    for item in extra_config:
                        cmd.extend(["-c", item])
                cmd.extend(["app-server", "--stdio"])

        self.cmd = cmd
        self.client_name = client_name
        self.client_title = client_title
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._next_id = 1
        self._closed = False
        self.events: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self.stderr_tail: List[str] = []

        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_tail.append(line.rstrip())
            if len(self.stderr_tail) > 40:
                self.stderr_tail.pop(0)

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if "id" in obj and ("result" in obj or "error" in obj) and "method" not in obj:
                rid = obj["id"]
                with self._pending_lock:
                    q = self._pending.get(rid)
                if q is not None:
                    q.put(obj)
                    continue
            self.events.put(obj)
        # Signal EOF to all pending waiters & event consumers
        with self._pending_lock:
            for q in self._pending.values():
                q.put({"_eof": True})
        self.events.put(None)

    def send(self, msg: Dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False)
        with self._write_lock:
            if self.proc.stdin is None or self._closed:
                raise RuntimeError("StdioAppServerClient is closed")
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Any:
        with self._pending_lock:
            rid = self._next_id
            self._next_id += 1
            resp_q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
            self._pending[rid] = resp_q

        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self.send(msg)
            try:
                obj = resp_q.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"Timeout waiting for RPC {method} ({timeout}s)")
            if obj.get("_eof"):
                stderr_txt = "\n".join(self.stderr_tail[-10:])
                raise RuntimeError(f"Codex app-server EOF during {method}. stderr={stderr_txt}")
            if "error" in obj:
                raise RPCError(method, obj["error"])
            return obj.get("result")
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)

    def reply(self, request_id: Any, result: Any) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def reply_error(self, request_id: Any, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    def initialize(self, experimental_api: bool = True) -> Dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": self.client_name,
                    "title": self.client_title,
                    "version": "0.1.0",
                },
                "capabilities": {"experimentalApi": experimental_api},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        return res

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2.0)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


class UnixWebSocketAppServerClient:
    """Minimal RFC6455 WebSocket JSON-RPC client over the shared Codex daemon Unix socket."""

    def __init__(
        self,
        sock_path: Optional[str] = None,
        client_name: str = "codex_bridge_leader",
        client_title: str = "Codex Bridge Leader",
        timeout: float = 10.0,
    ):
        self.sock_path = sock_path or str(get_daemon_socket_path())
        self.client_name = client_name
        self.client_title = client_title
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.sock.connect(self.sock_path)
        self._buf = b""
        self._next_id = 1
        self._handshake()

    def _handshake(self) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            "GET / HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("Daemon socket closed during WebSocket handshake")
            buf += chunk
        header, self._buf = buf.split(b"\r\n\r\n", 1)
        if b"101" not in header.split(b"\r\n")[0]:
            raise RuntimeError(f"WebSocket upgrade failed: {header.decode(errors='replace')}")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket EOF")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode: int, data: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self, timeout: float = 10.0) -> str:
        self.sock.settimeout(timeout)
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = bytearray(self._recv_exact(length))
            if masked:
                for i in range(length):
                    payload[i] ^= mask[i % 4]
            if opcode == 0x8:
                raise RuntimeError("WebSocket closed by daemon")
            if opcode == 0x9:
                self._send_frame(0xA, bytes(payload))
                continue
            if opcode in (0x1, 0x2):
                return payload.decode("utf-8", errors="replace")

    def send(self, msg: Dict[str, Any]) -> None:
        self._send_frame(0x1, json.dumps(msg, ensure_ascii=False).encode("utf-8"))

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Any:
        rid = self._next_id
        self._next_id += 1
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        deadline = time.time() + timeout
        while time.time() < deadline:
            text = self.recv_text(max(0.2, deadline - time.time()))
            obj = json.loads(text)
            if "id" in obj and obj["id"] == rid and ("result" in obj or "error" in obj) and "method" not in obj:
                if "error" in obj:
                    raise RPCError(method, obj["error"])
                return obj.get("result")
        raise TimeoutError(f"Timeout waiting for daemon RPC {method}")

    def initialize(self, experimental_api: bool = True) -> Dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": self.client_name,
                    "title": self.client_title,
                    "version": "0.1.0",
                },
                "capabilities": {"experimentalApi": experimental_api},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        return res

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def call_control_rpc(
    fn: Callable[[Any], Any],
    prefer_daemon: bool = True,
    client_name: str = "codex_bridge_leader",
) -> Any:
    """Execute a short control/metadata RPC, preferring warm daemon socket and falling back to fast stdio."""
    if prefer_daemon and get_daemon_socket_path().exists():
        try:
            client = UnixWebSocketAppServerClient(client_name=client_name, timeout=5.0)
            try:
                client.initialize(experimental_api=True)
                return fn(client)
            finally:
                client.close()
        except Exception:
            pass

    client = StdioAppServerClient(client_name=client_name, lightweight=True)
    try:
        client.initialize(experimental_api=True)
        return fn(client)
    finally:
        client.close()
