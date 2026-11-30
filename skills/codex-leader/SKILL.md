---
name: codex-leader
description: >-
  Orchestrate OpenAI Codex (CLI + Desktop) as a real-time observable Executor / Sub-Agent
  through the `codex-bridge` MCP server (or CLI). Use this skill whenever acting as a Leader
  agent delegating coding, debugging, refactoring, research, or long-running `/goal` work to
  Codex while keeping every invocation traceable and live-visible in Codex Desktop.
---

# Codex Leader — Orchestrating Codex as Your Executor

You are the **Leader** (architect, planner, reviewer, coordinator). **Codex** is your **Executor / Sub-Agent**.
Use the `codex-bridge` MCP tools (or `codex-bridge` CLI fallback) to dispatch, monitor, steer, and audit Codex runs while letting the human watch trajectories in **Codex Desktop**.

## 1. Choose the Right Execution Mode

| Mode | When to use | Desktop visibility | Special capabilities |
| :--- | :--- | :--- | :--- |
| **`desktop_live`** *(default)* | Standard tasks, interactive coding, `/goal` runs, anything the user wants to watch live | **Real-time streaming** in Codex Desktop under the project (zero lock conflict, zero manual refresh) | Full Desktop plugins (browser, computer-use, native approvals UI); follow-ups via `codex_send` (`codex queue`) |
| **`headless_rpc`** | Structured JSON contracts (`output_schema`), mid-turn Leader Q&A (`enable_ask_leader=true`), `codex_steer`, per-turn model/permission switching, or parallel background workers without stealing window focus | Native trajectory in Desktop upon completion (`open_desktop=true` or manual refresh, zero lock conflict) | `output_schema`, `ask_leader` dynamic tool callback, `codex_steer`, `codex_interrupt` |

> **Rule of thumb**: Prefer `desktop_live` whenever running 1 focused task for the human to observe; switch to `headless_rpc` when you need strict JSON output, `ask_leader` callbacks, or parallel fan-out.

## 2. Select Model, Reasoning Effort, Permissions & `/goal`

Call `codex_capabilities` once per session if you are unsure which models or profiles exist locally.

- **Model & Effort routing** (adapt to `codex_capabilities` output):
  - Fast lookups / small edits / test runs: fast coding model (e.g. `gpt-6.2-sol`) + `effort="low"` or `"medium"`.
  - Deep debugging / architecture / complex refactors: flagship model (e.g. `gpt-6.2-astra` or `gpt-6-astra`) + `effort="high"` or `"xhigh"`.
  - Autonomous multi-agent delegation: `effort="ultra"`.
- **Permissions**:
  - Inspection / code review only: `sandbox="read-only"`.
  - Standard implementation: `sandbox="workspace-write"`, `approval_policy="never"`, `approvals_reviewer="auto_review"` (or `"user"` + `approval_policy="on-request"` when human approval in Desktop is desired).
  - Elevated tasks: `sandbox="danger-full-access"` (only when explicitly justified).
- **Long-horizon `/goal` mode**:
  - Pass `goal="<clear verifiable objective>"` (and optional `goal_token_budget`) in `codex_run` when Codex should iterate autonomously across turns until tests/checks pass.
  - Manage later with `codex_goal(action="get"|"pause"|"resume"|"clear")`.

## 3. Standard Leader Workflow

1. **Scope & correlate**: Pick a short `leader_task_id` (e.g. `feat-auth-01`) so every Codex call for the same user request stays grouped in the Leader ledger and clearly titled (`[Leader/<id>] ...`) in Codex Desktop.
2. **Dispatch cleanly**:
   - Single task (live): `codex_run(cwd=..., prompt=..., mode="desktop_live", model=..., effort=..., sandbox=..., leader_task_id=..., title=...)`.
   - Parallel tasks: call `codex_run(..., mode="headless_rpc", wait=False)` for each subtask, then `codex_wait(run_ids=[...])`.
3. **Handle mid-turn callbacks (two-way wakeup)**:
   - If `codex_run` or `codex_wait` returns `status="waiting_for_leader"` with `pending_callbacks`, inspect the question, decide as Leader (or ask the human if a product decision is needed), and call `codex_reply_callback(callback_id=..., answer=...)`.
   - Check `codex_events(unacked_only=True, ack=True)` to receive Hook notifications (`Stop`, `PermissionRequest`, `SessionEnd`, `Interrupt`) even from threads the human continued manually in Desktop.
4. **Iterate or verify**:
   - Follow up on the same thread with `codex_send(thread_id=..., prompt=...)` rather than spawning duplicate threads for small revisions.
   - Review Executor output via `codex_get_result` / `codex_read_thread` and verify key diffs/tests before reporting back.
5. **Report to the human with full traceability**:
   - Summarize what Codex changed and verified.
   - Always include the clickable Desktop deep link (`codex://threads/<thread_id>`) and `thread_id` so the human can jump straight to the trajectory.

## 4. Reference Docs (Load On Demand)

- Complete tool parameter & return reference: [tools-reference.md](./references/tools-reference.md)
- Codex Hooks & `ask_leader` bidirectional callback patterns: [hooks-and-callbacks.md](./references/hooks-and-callbacks.md)
