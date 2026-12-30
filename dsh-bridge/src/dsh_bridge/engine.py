"""Multi-worker parallel execution engine for dsh-bridge."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dsh_bridge import __version__
from dsh_bridge.acp_client import ACPError, ACPProcessClient
from dsh_bridge.config import (
    DshLaunchSpec,
    discover_dsh_launch_spec,
    get_dsh_version,
    get_ledger_db_path,
    get_traces_dir,
    resolve_model_value,
)
from dsh_bridge.ledger import DshLedger

VALID_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
VALID_EFFORTS = ("off", "low", "high", "max")
VALID_APPROVAL_POLICIES = ("auto", "leader", "reject")
TERMINAL_STATUSES = ("completed", "failed", "cancelled", "interrupted")


def _parse_config_options(config_options: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Flatten ACP configOptions into structured models & reasoning_efforts lists."""
    models: List[Dict[str, Any]] = []
    efforts: List[Dict[str, Any]] = []
    for item in config_options or []:
        cid = item.get("id")
        if cid == "model":
            for grp in item.get("options") or []:
                group_id = grp.get("group", "")
                group_name = grp.get("name", group_id)
                for opt in grp.get("options") or []:
                    val = opt.get("value", "")
                    slug = ""
                    try:
                        parsed = json.loads(val)
                        if isinstance(parsed, list) and len(parsed) >= 2:
                            slug = str(parsed[1])
                    except Exception:
                        slug = val
                    models.append(
                        {
                            "group": group_id,
                            "group_name": group_name,
                            "slug": slug,
                            "name": opt.get("name", slug),
                            "value": val,
                            "description": opt.get("description", ""),
                        }
                    )
        elif cid == "reasoning_effort":
            for opt in item.get("options") or []:
                efforts.append(
                    {
                        "value": opt.get("value", ""),
                        "name": opt.get("name", ""),
                        "description": opt.get("description", ""),
                    }
                )
    return models, efforts


def _select_permission_option(
    options: List[Dict[str, Any]],
    preferred_kinds: Tuple[str, ...],
    explicit_option_id: Optional[str] = None,
) -> Optional[str]:
    if explicit_option_id:
        for opt in options:
            if opt.get("optionId") == explicit_option_id:
                return explicit_option_id
    for kind in preferred_kinds:
        for opt in options:
            if opt.get("kind") == kind:
                return opt.get("optionId")
    return None


@dataclass
class _PendingCallbackState:
    callback_id: str
    run_id: str
    options: List[Dict[str, Any]]
    event: threading.Event = field(default_factory=threading.Event)
    result: Optional[Dict[str, Any]] = None


@dataclass
class _ActiveWorker:
    run_id: str
    cwd: str
    prompt: str
    model_value: str
    model_name: str
    effort: str
    sandbox: str
    approval_policy: str
    title: Optional[str]
    leader_task_id: Optional[str]
    resume_session_id: Optional[str]
    override_model: bool
    override_effort: bool
    execution_timeout_seconds: float
    trace_path: Path

    session_id: Optional[str] = None
    status: str = "starting"
    stop_reason: Optional[str] = None
    error: Optional[str] = None
    client: Optional[ACPProcessClient] = None
    thread: Optional[threading.Thread] = None
    session_ready: threading.Event = field(default_factory=threading.Event)
    cancel_requested: threading.Event = field(default_factory=threading.Event)

    message_chunks: List[str] = field(default_factory=list)
    thought_chunks: List[str] = field(default_factory=list)
    tool_calls_by_id: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    tool_call_order: List[str] = field(default_factory=list)
    usage: Dict[str, Any] = field(default_factory=dict)
    last_flush_ts: float = 0.0
    started_at: float = field(default_factory=time.time)

    def tool_calls_list(self) -> List[Dict[str, Any]]:
        return [self.tool_calls_by_id[k] for k in self.tool_call_order if k in self.tool_calls_by_id]


class DshBridgeEngine:
    """
    Core orchestrator managing concurrent `dsh --profile acp` worker processes.

    Each run/worker executes in its own isolated `dsh --profile acp` subprocess with
    its own `cwd` and `DSH_PERMISSION_MODE`, enabling true N-way parallelism without
    stdout/stdin contention.
    """

    def __init__(
        self,
        launch_spec: Optional[DshLaunchSpec] = None,
        ledger_path: Optional[Path] = None,
        traces_dir: Optional[Path] = None,
    ) -> None:
        self._explicit_launch_spec = launch_spec
        self._ledger = DshLedger(ledger_path or get_ledger_db_path())
        self._traces_dir = traces_dir or get_traces_dir()
        self._traces_dir.mkdir(parents=True, exist_ok=True)
        self._ledger.mark_stale_running_as_interrupted()

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._workers: Dict[str, _ActiveWorker] = {}
        self._active_sessions: Dict[str, str] = {}  # session_id -> run_id
        self._pending_callbacks: Dict[str, _PendingCallbackState] = {}
        self._capabilities_cache: Optional[Dict[str, Any]] = None

    def _get_launch_spec(self) -> DshLaunchSpec:
        if self._explicit_launch_spec is not None:
            return self._explicit_launch_spec
        return discover_dsh_launch_spec()

    def shutdown(self) -> None:
        """Gracefully cancel and terminate any still-running worker processes."""
        with self._lock:
            active_ids = list(self._workers.keys())
        for run_id in active_ids:
            try:
                self.cancel(run_id=run_id)
            except Exception:
                pass
        self._ledger.close()

    # ------------------------------------------------------------------
    # Capabilities discovery
    # ------------------------------------------------------------------
    def capabilities(self, cwd: Optional[str] = None, refresh: bool = False) -> Dict[str, Any]:
        with self._lock:
            if self._capabilities_cache is not None and not refresh:
                return dict(self._capabilities_cache)

        spec = self._get_launch_spec()
        dsh_version = get_dsh_version(spec)
        probe_cwd = str(Path(cwd).resolve()) if cwd else str(Path.cwd().resolve())

        client = ACPProcessClient(launch_spec=spec, cwd=probe_cwd, sandbox="read-only")
        agent_info: Dict[str, Any] = {}
        agent_caps: Dict[str, Any] = {}
        models: List[Dict[str, Any]] = []
        efforts: List[Dict[str, Any]] = []
        probe_error: Optional[str] = None

        try:
            client.start()
            init_res = client.initialize(timeout=25.0)
            agent_info = init_res.get("agentInfo") or {}
            agent_caps = init_res.get("agentCapabilities") or {}

            sess_res = client.session_new(timeout=25.0)
            session_id = sess_res.get("sessionId")
            models, efforts = _parse_config_options(sess_res.get("configOptions") or [])
            if session_id:
                client.session_close(session_id, timeout=5.0)
        except Exception as e:
            probe_error = str(e)
        finally:
            client.close()

        account_models = [m for m in models if m.get("group") == "deepseek-account"]
        result: Dict[str, Any] = {
            "bridge_version": __version__,
            "dsh_version": dsh_version,
            "dsh_cmd": spec.dsh_cmd,
            "launch_source": spec.source,
            "agent_info": agent_info,
            "agent_capabilities": agent_caps,
            "default_model": "deepseek-flash",
            "default_effort": "high",
            "account_logged_in": len(account_models) > 0,
            "models": models,
            "model_aliases": {
                "flash": '["deepseek-account","deepseek-flash"]',
                "pro": '["deepseek-account","deepseek-v4-pro"]',
            },
            "reasoning_efforts": efforts
            or [{"value": e, "name": e.title(), "description": ""} for e in VALID_EFFORTS],
            "sandbox_modes": list(VALID_SANDBOXES),
            "approval_policies": list(VALID_APPROVAL_POLICIES),
            "state_dir": str(self._ledger.db_path.parent),
        }
        if probe_error:
            result["probe_error"] = probe_error
        else:
            with self._lock:
                self._capabilities_cache = dict(result)
        return result

    # ------------------------------------------------------------------
    # Run & Resume
    # ------------------------------------------------------------------
    def _validate_run_args(
        self,
        cwd: str,
        prompt: str,
        sandbox: str,
        effort: str,
        approval_policy: str,
    ) -> str:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        resolved_cwd = Path(cwd).expanduser().resolve()
        if not resolved_cwd.is_dir():
            raise ValueError(f"cwd does not exist or is not a directory: {cwd}")
        if sandbox not in VALID_SANDBOXES:
            raise ValueError(f"Invalid sandbox '{sandbox}'. Expected one of {VALID_SANDBOXES}")
        if effort not in VALID_EFFORTS:
            raise ValueError(f"Invalid effort '{effort}'. Expected one of {VALID_EFFORTS}")
        if approval_policy not in VALID_APPROVAL_POLICIES:
            raise ValueError(
                f"Invalid approval_policy '{approval_policy}'. Expected one of {VALID_APPROVAL_POLICIES}"
            )
        return str(resolved_cwd)

    def run(
        self,
        cwd: str,
        prompt: str,
        model: Optional[str] = None,
        effort: str = "high",
        sandbox: str = "workspace-write",
        approval_policy: Optional[str] = None,
        title: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        wait: bool = True,
        timeout_seconds: float = 120.0,
        execution_timeout_seconds: float = 3600.0,
    ) -> Dict[str, Any]:
        effective_approval = approval_policy or ("reject" if sandbox == "read-only" else "auto")
        resolved_cwd = self._validate_run_args(cwd, prompt, sandbox, effort, effective_approval)

        cached_models = (self._capabilities_cache or {}).get("models")
        model_value, model_name = resolve_model_value(model, cached_models)

        return self._launch_worker(
            cwd=resolved_cwd,
            prompt=prompt,
            model_value=model_value,
            model_name=model_name,
            effort=effort,
            sandbox=sandbox,
            approval_policy=effective_approval,
            title=title,
            leader_task_id=leader_task_id,
            resume_session_id=None,
            override_model=True,
            override_effort=True,
            wait=wait,
            timeout_seconds=timeout_seconds,
            execution_timeout_seconds=execution_timeout_seconds,
        )

    def resume(
        self,
        session_id: str,
        prompt: str,
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        sandbox: Optional[str] = None,
        approval_policy: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        wait: bool = True,
        timeout_seconds: float = 120.0,
        execution_timeout_seconds: float = 3600.0,
    ) -> Dict[str, Any]:
        if not session_id or not session_id.strip():
            raise ValueError("session_id is required")
        session_id = session_id.strip()

        existing = self._ledger.get_session(session_id)
        resolved_cwd_in = cwd or (existing["cwd"] if existing else None)
        if not resolved_cwd_in:
            raise ValueError(
                f"Session '{session_id}' not found in local ledger; please supply `cwd` explicitly."
            )

        effective_sandbox = sandbox or (existing.get("sandbox") if existing else None) or "workspace-write"
        effective_effort = effort or (existing.get("effort") if existing else None) or "high"
        effective_approval = approval_policy or ("reject" if effective_sandbox == "read-only" else "auto")
        resolved_cwd = self._validate_run_args(
            resolved_cwd_in, prompt, effective_sandbox, effective_effort, effective_approval
        )

        cached_models = (self._capabilities_cache or {}).get("models")
        if model:
            model_value, model_name = resolve_model_value(model, cached_models)
            override_model = True
        elif existing and existing.get("model_value"):
            model_value = existing["model_value"]
            model_name = existing.get("model_name") or model_value
            override_model = False
        else:
            model_value, model_name = resolve_model_value(None, cached_models)
            override_model = False

        with self._lock:
            active_run = self._active_sessions.get(session_id)
            if active_run is not None:
                raise RuntimeError(
                    f"Session '{session_id}' already has an active run ({active_run}). "
                    "Wait for it to finish or cancel it before resuming."
                )

        return self._launch_worker(
            cwd=resolved_cwd,
            prompt=prompt,
            model_value=model_value,
            model_name=model_name,
            effort=effective_effort,
            sandbox=effective_sandbox,
            approval_policy=effective_approval,
            title=existing.get("title") if existing else None,
            leader_task_id=leader_task_id or (existing.get("leader_task_id") if existing else None),
            resume_session_id=session_id,
            override_model=override_model,
            override_effort=(effort is not None),
            wait=wait,
            timeout_seconds=timeout_seconds,
            execution_timeout_seconds=execution_timeout_seconds,
        )

    def _launch_worker(
        self,
        cwd: str,
        prompt: str,
        model_value: str,
        model_name: str,
        effort: str,
        sandbox: str,
        approval_policy: str,
        title: Optional[str],
        leader_task_id: Optional[str],
        resume_session_id: Optional[str],
        override_model: bool,
        override_effort: bool,
        wait: bool,
        timeout_seconds: float,
        execution_timeout_seconds: float,
    ) -> Dict[str, Any]:
        run_id = f"dsh_{uuid.uuid4().hex[:12]}"
        trace_path = self._traces_dir / f"{run_id}.jsonl"
        exec_timeout = max(float(execution_timeout_seconds), float(timeout_seconds), 60.0)

        worker = _ActiveWorker(
            run_id=run_id,
            cwd=cwd,
            prompt=prompt,
            model_value=model_value,
            model_name=model_name,
            effort=effort,
            sandbox=sandbox,
            approval_policy=approval_policy,
            title=title,
            leader_task_id=leader_task_id,
            resume_session_id=resume_session_id,
            override_model=override_model,
            override_effort=override_effort,
            execution_timeout_seconds=exec_timeout,
            trace_path=trace_path,
            session_id=resume_session_id,
        )

        self._ledger.create_run(
            run_id=run_id,
            cwd=cwd,
            prompt=prompt,
            model_value=model_value,
            model_name=model_name,
            effort=effort,
            sandbox=sandbox,
            approval_policy=approval_policy,
            session_id=resume_session_id,
            title=title,
            leader_task_id=leader_task_id,
            trace_path=str(trace_path),
        )

        with self._lock:
            if resume_session_id:
                active = self._active_sessions.get(resume_session_id)
                if active is not None:
                    self._ledger.update_run(
                        run_id,
                        status="failed",
                        error=f"Session '{resume_session_id}' already has an active run ({active})",
                        completed_at=time.time(),
                    )
                    raise RuntimeError(f"Session '{resume_session_id}' already has an active run ({active})")
                self._active_sessions[resume_session_id] = run_id
            self._workers[run_id] = worker

        t = threading.Thread(
            target=self._worker_main,
            args=(worker,),
            name=f"dsh-worker-{run_id}",
            daemon=True,
        )
        worker.thread = t
        t.start()

        # Wait briefly for session initialization so even wait=False returns a real session_id
        # and surfaces immediate startup errors (like missing binary or bad session_id).
        ready_wait = min(25.0, max(5.0, float(timeout_seconds)))
        worker.session_ready.wait(timeout=ready_wait)

        if not wait:
            return self._build_run_view(run_id, include_thoughts=False)

        waited = self.wait(run_ids=[run_id], return_when="all", timeout_seconds=timeout_seconds)
        if waited["runs"]:
            return waited["runs"][0]
        return self._build_run_view(run_id, include_thoughts=False)

    # ------------------------------------------------------------------
    # Worker thread lifecycle
    # ------------------------------------------------------------------
    def _handle_notification(self, worker: _ActiveWorker, method: str, params: Dict[str, Any]) -> None:
        if method != "session/update":
            return
        upd = params.get("update") or {}
        utype = upd.get("sessionUpdate")

        with self._lock:
            if utype == "agent_message_chunk":
                txt = (upd.get("content") or {}).get("text", "")
                if txt:
                    worker.message_chunks.append(txt)
            elif utype == "agent_thought_chunk":
                txt = (upd.get("content") or {}).get("text", "")
                if txt:
                    worker.thought_chunks.append(txt)
            elif utype == "tool_call":
                tc_id = upd.get("toolCallId") or f"tc_{len(worker.tool_call_order) + 1}"
                entry = {
                    "toolCallId": tc_id,
                    "title": upd.get("title") or tc_id,
                    "kind": upd.get("kind"),
                    "status": upd.get("status") or "in_progress",
                }
                if upd.get("rawInput") is not None:
                    entry["input_preview"] = str(upd.get("rawInput"))[:300]
                if tc_id not in worker.tool_calls_by_id:
                    worker.tool_call_order.append(tc_id)
                worker.tool_calls_by_id[tc_id] = entry
            elif utype == "tool_call_update":
                tc_id = upd.get("toolCallId")
                if tc_id:
                    entry = worker.tool_calls_by_id.get(tc_id)
                    if entry is None:
                        entry = {"toolCallId": tc_id, "title": upd.get("title") or tc_id}
                        worker.tool_call_order.append(tc_id)
                        worker.tool_calls_by_id[tc_id] = entry
                    if upd.get("title"):
                        entry["title"] = upd["title"]
                    if upd.get("status"):
                        entry["status"] = upd["status"]
                    if upd.get("rawOutput") is not None:
                        entry["output_preview"] = str(upd.get("rawOutput"))[:300]
            elif utype == "usage_update":
                worker.usage = {
                    "used": upd.get("used"),
                    "size": upd.get("size"),
                }

            now = time.time()
            if utype in ("tool_call", "tool_call_update", "usage_update") or (now - worker.last_flush_ts >= 1.5):
                worker.last_flush_ts = now
                self._ledger.update_run(
                    worker.run_id,
                    final_message="".join(worker.message_chunks),
                    thought_text="".join(worker.thought_chunks),
                    tool_calls=worker.tool_calls_list(),
                    usage=worker.usage,
                )

    def _handle_server_request(
        self,
        worker: _ActiveWorker,
        method: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        if method != "session/request_permission":
            raise ACPError(f"Unsupported client method: {method}", code=-32601)

        options = params.get("options") or []
        if worker.approval_policy == "auto":
            chosen = _select_permission_option(options, ("allow_always", "allow_once"))
            if not chosen and options:
                chosen = options[0].get("optionId")
            if chosen:
                return {"outcome": {"outcome": "selected", "optionId": chosen}}
            return {"outcome": {"outcome": "cancelled"}}

        if worker.approval_policy == "reject":
            chosen = _select_permission_option(options, ("reject_once", "reject_always"))
            if chosen:
                return {"outcome": {"outcome": "selected", "optionId": chosen}}
            return {"outcome": {"outcome": "cancelled"}}

        # approval_policy == "leader": pause worker and wait for dsh_reply_callback
        callback_id = f"cb_{uuid.uuid4().hex[:12]}"
        tool_call = params.get("toolCall") or {}
        title = tool_call.get("title") or params.get("title") or "Permission requested by dsh"

        cb_state = _PendingCallbackState(
            callback_id=callback_id,
            run_id=worker.run_id,
            options=options,
        )
        self._ledger.create_callback(
            callback_id=callback_id,
            run_id=worker.run_id,
            session_id=worker.session_id,
            method=method,
            title=str(title),
            params=params,
            options=options,
        )
        with self._lock:
            self._pending_callbacks[callback_id] = cb_state
            worker.status = "waiting_for_leader"
            self._ledger.update_run(worker.run_id, status="waiting_for_leader")
            self._cond.notify_all()

        # Block until Leader replies or worker is cancelled/timed out
        cb_state.event.wait(timeout=worker.execution_timeout_seconds)

        with self._lock:
            self._pending_callbacks.pop(callback_id, None)
            if worker.status == "waiting_for_leader" and not worker.cancel_requested.is_set():
                worker.status = "running"
                self._ledger.update_run(worker.run_id, status="running")
                self._cond.notify_all()

        if cb_state.result is not None:
            return cb_state.result
        self._ledger.resolve_callback(callback_id, status="cancelled", decision="cancelled")
        return {"outcome": {"outcome": "cancelled"}}

    def _worker_main(self, worker: _ActiveWorker) -> None:
        client: Optional[ACPProcessClient] = None
        try:
            spec = self._get_launch_spec()
            client = ACPProcessClient(
                launch_spec=spec,
                cwd=worker.cwd,
                sandbox=worker.sandbox,
                trace_path=worker.trace_path,
                on_notification=lambda m, p: self._handle_notification(worker, m, p),
                on_server_request=lambda m, p: self._handle_server_request(worker, m, p),
            )
            with self._lock:
                worker.client = client
            client.start()
            client.initialize(timeout=30.0)

            if worker.resume_session_id:
                sess_res = client.session_resume(worker.resume_session_id, timeout=30.0)
                session_id = worker.resume_session_id
            else:
                sess_res = client.session_new(timeout=30.0)
                session_id = sess_res.get("sessionId")
                if not session_id:
                    raise ACPError("ACP session/new did not return a sessionId")

            # Inspect current model/effort from configOptions
            config_options = sess_res.get("configOptions") or []
            current_model = None
            current_effort = None
            for item in config_options:
                if item.get("id") == "model":
                    current_model = item.get("currentValue")
                elif item.get("id") == "reasoning_effort":
                    current_effort = item.get("currentValue")

            # Always switch off deepseek-official unless user explicitly chose it
            should_set_model = worker.override_model or (
                current_model and "deepseek-official" in str(current_model)
            )
            if should_set_model and worker.model_value != current_model:
                client.session_set_config_option(session_id, "model", worker.model_value, timeout=20.0)

            if (worker.override_effort or current_effort != worker.effort) and worker.effort:
                client.session_set_config_option(session_id, "reasoning_effort", worker.effort, timeout=20.0)

            with self._lock:
                worker.session_id = session_id
                worker.status = "running"
                self._active_sessions[session_id] = worker.run_id
                self._ledger.upsert_session(
                    session_id=session_id,
                    cwd=worker.cwd,
                    title=worker.title,
                    leader_task_id=worker.leader_task_id,
                    model_value=worker.model_value,
                    model_name=worker.model_name,
                    effort=worker.effort,
                    sandbox=worker.sandbox,
                )
                self._ledger.update_run(
                    worker.run_id,
                    session_id=session_id,
                    status="running",
                )
                worker.session_ready.set()
                self._cond.notify_all()

            prompt_res = client.session_prompt(
                session_id=session_id,
                prompt=worker.prompt,
                timeout=worker.execution_timeout_seconds,
            )
            stop_reason = (prompt_res or {}).get("stopReason") or "end_turn"
            final_status = "cancelled" if (worker.cancel_requested.is_set() or stop_reason == "cancelled") else "completed"

            # Close session and process BEFORE notifying waiters so an immediate
            # `dsh_resume` sees the session fully released and flushed on disk.
            if not worker.cancel_requested.is_set():
                client.session_close(session_id, timeout=5.0)
            client.close()
            client = None

            with self._lock:
                worker.status = final_status
                worker.stop_reason = stop_reason
                if self._active_sessions.get(session_id) == worker.run_id:
                    self._active_sessions.pop(session_id, None)
                self._workers.pop(worker.run_id, None)
                self._ledger.update_run(
                    worker.run_id,
                    status=final_status,
                    stop_reason=stop_reason,
                    final_message="".join(worker.message_chunks),
                    thought_text="".join(worker.thought_chunks),
                    tool_calls=worker.tool_calls_list(),
                    usage=worker.usage,
                    completed_at=time.time(),
                )
                self._ledger.upsert_session(
                    session_id=session_id,
                    cwd=worker.cwd,
                    model_value=worker.model_value,
                    model_name=worker.model_name,
                    effort=worker.effort,
                    sandbox=worker.sandbox,
                )
                self._cond.notify_all()

        except Exception as e:
            err_msg = str(e)
            final_status = "cancelled" if worker.cancel_requested.is_set() else "failed"
            if client is not None:
                client.close()
                client = None
            with self._lock:
                worker.status = final_status
                worker.error = None if final_status == "cancelled" else err_msg
                if worker.session_id and self._active_sessions.get(worker.session_id) == worker.run_id:
                    self._active_sessions.pop(worker.session_id, None)
                self._workers.pop(worker.run_id, None)
                self._ledger.update_run(
                    worker.run_id,
                    status=final_status,
                    error=worker.error,
                    final_message="".join(worker.message_chunks),
                    thought_text="".join(worker.thought_chunks),
                    tool_calls=worker.tool_calls_list(),
                    usage=worker.usage,
                    completed_at=time.time(),
                )
                worker.session_ready.set()
                self._cond.notify_all()
        finally:
            if client is not None:
                if worker.session_id and not worker.cancel_requested.is_set():
                    client.session_close(worker.session_id, timeout=5.0)
                client.close()
            with self._lock:
                # Unblock any orphaned callbacks for this worker
                for cb_id, cb in list(self._pending_callbacks.items()):
                    if cb.run_id == worker.run_id:
                        cb.event.set()
                        self._pending_callbacks.pop(cb_id, None)
                if worker.session_id and self._active_sessions.get(worker.session_id) == worker.run_id:
                    self._active_sessions.pop(worker.session_id, None)
                self._workers.pop(worker.run_id, None)
                worker.session_ready.set()
                self._cond.notify_all()

    # ------------------------------------------------------------------
    # Status, Wait, Result, Cancel, List, Callback Reply
    # ------------------------------------------------------------------
    def _build_run_view(
        self,
        run_id: str,
        include_thoughts: bool = False,
        compact: bool = False,
    ) -> Dict[str, Any]:
        row = self._ledger.get_run(run_id)
        if row is None:
            raise ValueError(f"Unknown run_id: {run_id}")

        with self._lock:
            worker = self._workers.get(run_id)
            if worker is not None:
                row["status"] = worker.status
                row["session_id"] = worker.session_id or row.get("session_id")
                row["final_message"] = "".join(worker.message_chunks)
                row["thought_text"] = "".join(worker.thought_chunks)
                row["tool_calls"] = worker.tool_calls_list()
                row["usage"] = dict(worker.usage)
                row["duration_ms"] = int(max(0.0, time.time() - worker.started_at) * 1000)

        pending = self._ledger.list_pending_callbacks(run_id=run_id)
        view: Dict[str, Any] = {
            "run_id": row["run_id"],
            "session_id": row.get("session_id"),
            "status": row["status"],
            "stop_reason": row.get("stop_reason"),
            "title": row.get("title"),
            "leader_task_id": row.get("leader_task_id"),
            "cwd": row["cwd"],
            "model": row.get("model_name") or row.get("model_value"),
            "model_value": row.get("model_value"),
            "effort": row.get("effort"),
            "sandbox": row.get("sandbox"),
            "approval_policy": row.get("approval_policy"),
            "duration_ms": row.get("duration_ms", 0),
            "usage": row.get("usage") or {},
            "tool_calls_count": len(row.get("tool_calls") or []),
            "error": row.get("error"),
            "trace_path": row.get("trace_path"),
        }
        if pending:
            view["pending_callbacks"] = pending

        if compact:
            msg = row.get("final_message") or ""
            view["message_preview"] = msg[-500:] if len(msg) > 500 else msg
            view["recent_tool_calls"] = (row.get("tool_calls") or [])[-5:]
        else:
            view["final_message"] = row.get("final_message") or ""
            view["tool_calls"] = row.get("tool_calls") or []
            if include_thoughts:
                view["thought_text"] = row.get("thought_text") or ""

        return view

    def status(
        self,
        run_id: Optional[str] = None,
        session_id: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        active_only: bool = False,
        limit: int = 20,
    ) -> Dict[str, Any]:
        if run_id:
            return {"run": self._build_run_view(run_id, compact=True)}
        rows = self._ledger.list_runs(
            session_id=session_id,
            leader_task_id=leader_task_id,
            active_only=active_only,
            limit=limit,
        )
        runs = [self._build_run_view(r["run_id"], compact=True) for r in rows]
        with self._lock:
            active_count = len(self._workers)
        return {
            "active_workers": active_count,
            "count": len(runs),
            "runs": runs,
            "pending_callbacks": self._ledger.list_pending_callbacks(),
        }

    def get_result(
        self,
        run_id: Optional[str] = None,
        session_id: Optional[str] = None,
        include_thoughts: bool = False,
    ) -> Dict[str, Any]:
        target_id = run_id
        if not target_id and session_id:
            latest = self._ledger.get_latest_run_for_session(session_id)
            if latest is None:
                raise ValueError(f"No runs found for session_id: {session_id}")
            target_id = latest["run_id"]
        if not target_id:
            raise ValueError("Provide either run_id or session_id")
        return self._build_run_view(target_id, include_thoughts=include_thoughts, compact=False)

    def wait(
        self,
        run_ids: Optional[List[str]] = None,
        session_ids: Optional[List[str]] = None,
        leader_task_id: Optional[str] = None,
        return_when: str = "all",
        timeout_seconds: float = 120.0,
    ) -> Dict[str, Any]:
        if return_when not in ("all", "any"):
            raise ValueError("return_when must be 'all' or 'any'")

        target_ids: List[str] = []
        if run_ids:
            target_ids.extend(run_ids)
        if session_ids:
            for sid in session_ids:
                latest = self._ledger.get_latest_run_for_session(sid)
                if latest:
                    target_ids.append(latest["run_id"])
        if leader_task_id:
            for r in self._ledger.list_runs(leader_task_id=leader_task_id, limit=100):
                target_ids.append(r["run_id"])

        # Deduplicate while preserving order
        seen = set()
        unique_ids: List[str] = []
        for rid in target_ids:
            if rid not in seen:
                seen.add(rid)
                unique_ids.append(rid)

        if not unique_ids:
            raise ValueError("No target runs found to wait for")

        deadline = time.time() + max(0.0, float(timeout_seconds))
        timed_out = False

        with self._cond:
            while True:
                statuses: List[str] = []
                for rid in unique_ids:
                    w = self._workers.get(rid)
                    if w is not None:
                        statuses.append(w.status)
                    else:
                        row = self._ledger.get_run(rid)
                        statuses.append(row["status"] if row else "unknown")

                # Always wake immediately if ANY run needs Leader attention
                if any(s == "waiting_for_leader" for s in statuses):
                    break
                if return_when == "any" and any(s in TERMINAL_STATUSES for s in statuses):
                    break
                if return_when == "all" and all(s in TERMINAL_STATUSES for s in statuses):
                    break

                remaining = deadline - time.time()
                if remaining <= 0:
                    timed_out = True
                    break
                self._cond.wait(timeout=min(remaining, 1.0))

        runs = [self._build_run_view(rid, include_thoughts=False, compact=False) for rid in unique_ids]
        return {
            "timed_out": timed_out,
            "return_when": return_when,
            "runs": runs,
            "pending_callbacks": [
                cb for r in runs for cb in (r.get("pending_callbacks") or [])
            ],
        }

    def cancel(
        self,
        run_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            target_id = run_id
            if not target_id and session_id:
                target_id = self._active_sessions.get(session_id)
            if not target_id:
                raise ValueError("No active run found for the given run_id / session_id")
            worker = self._workers.get(target_id)

        if worker is None:
            row = self._ledger.get_run(target_id)
            if row is None:
                raise ValueError(f"Unknown run_id: {target_id}")
            return {"run_id": target_id, "status": row["status"], "already_finished": True}

        worker.cancel_requested.set()
        # Wake any blocked leader callback
        with self._lock:
            for cb in self._pending_callbacks.values():
                if cb.run_id == target_id:
                    cb.result = {"outcome": {"outcome": "cancelled"}}
                    cb.event.set()

        if worker.client is not None and worker.session_id:
            try:
                worker.client.session_cancel(worker.session_id)
            except Exception:
                pass

        if worker.thread is not None:
            worker.thread.join(timeout=3.0)

        if worker.client is not None and (worker.thread is None or worker.thread.is_alive()):
            worker.client.close()
            if worker.thread is not None:
                worker.thread.join(timeout=3.0)

        return self._build_run_view(target_id, compact=True)

    def reply_callback(
        self,
        callback_id: str,
        decision: str = "allow_once",
        option_id: Optional[str] = None,
        wait: bool = True,
        timeout_seconds: float = 120.0,
    ) -> Dict[str, Any]:
        with self._lock:
            cb_state = self._pending_callbacks.get(callback_id)

        if cb_state is None:
            row = self._ledger.get_callback(callback_id)
            if row is None:
                raise ValueError(f"Unknown callback_id: {callback_id}")
            raise RuntimeError(f"Callback '{callback_id}' is no longer pending (status={row['status']})")

        if decision == "cancel":
            result_payload: Dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
            chosen_opt = None
        else:
            kind_map = {
                "allow_once": ("allow_once", "allow_always"),
                "allow_always": ("allow_always", "allow_once"),
                "reject_once": ("reject_once", "reject_always"),
                "reject_always": ("reject_always", "reject_once"),
            }
            preferred = kind_map.get(decision, (decision,))
            chosen_opt = _select_permission_option(
                cb_state.options,
                preferred_kinds=preferred,
                explicit_option_id=option_id,
            )
            if not chosen_opt:
                raise ValueError(
                    f"Could not match decision='{decision}' / option_id='{option_id}' "
                    f"to available options: {cb_state.options}"
                )
            result_payload = {"outcome": {"outcome": "selected", "optionId": chosen_opt}}

        self._ledger.resolve_callback(
            callback_id=callback_id,
            status="resolved",
            decision=decision,
            option_id=chosen_opt,
        )
        with self._lock:
            self._pending_callbacks.pop(callback_id, None)
            worker = self._workers.get(cb_state.run_id)
            if worker is not None and worker.status == "waiting_for_leader":
                worker.status = "running"
                self._ledger.update_run(cb_state.run_id, status="running")
            cb_state.result = result_payload
            cb_state.event.set()
            self._cond.notify_all()

        if not wait:
            return {
                "callback_id": callback_id,
                "run_id": cb_state.run_id,
                "decision": decision,
                "option_id": chosen_opt,
                "status": "resumed",
            }
        waited = self.wait(run_ids=[cb_state.run_id], return_when="all", timeout_seconds=timeout_seconds)
        return waited["runs"][0] if waited["runs"] else self._build_run_view(cb_state.run_id)

    def list_sessions(
        self,
        cwd: Optional[str] = None,
        leader_task_id: Optional[str] = None,
        include_dsh_native: bool = False,
        limit: int = 50,
    ) -> Dict[str, Any]:
        resolved_cwd = str(Path(cwd).expanduser().resolve()) if cwd else None
        ledger_sessions = self._ledger.list_sessions(
            cwd=resolved_cwd,
            leader_task_id=leader_task_id,
            limit=limit,
        )
        with self._lock:
            for s in ledger_sessions:
                active_run = self._active_sessions.get(s["session_id"])
                s["active_run_id"] = active_run

        result: Dict[str, Any] = {
            "count": len(ledger_sessions),
            "sessions": ledger_sessions,
        }

        if include_dsh_native:
            spec = self._get_launch_spec()
            probe_cwd = resolved_cwd or str(Path.cwd().resolve())
            client = ACPProcessClient(launch_spec=spec, cwd=probe_cwd, sandbox="read-only")
            try:
                client.start()
                client.initialize(timeout=20.0)
                native_res = client.session_list(cwd=resolved_cwd, timeout=20.0)
                result["dsh_native_sessions"] = (native_res or {}).get("sessions") or []
            except Exception as e:
                result["dsh_native_error"] = str(e)
            finally:
                client.close()

        return result
