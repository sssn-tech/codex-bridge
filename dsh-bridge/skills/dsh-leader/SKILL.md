---
name: dsh-leader
description: >-
  Orchestrate DeepSeek Harness (`dsh --profile acp`) as a fast, parallelizable Executor through
  the local `dsh-bridge` MCP server. Use whenever delegating coding, parallel multi-module
  implementation, or the tri-agent pipeline (Antigravity plans -> dsh executes -> Codex reviews).
---

# DSH Leader — Orchestrating DeepSeek Harness via `dsh-bridge`

You are the **Leader / Architect** (owning plan, contracts, file ownership boundaries, integration, and acceptance). **DeepSeek Harness (`dsh-bridge`)** is your fast, parallelizable **Executor** running over official ACP (`dsh --profile acp`) with your logged-in DeepSeek Account.

## 1. Model & Reasoning Effort Policy

Call `dsh_capabilities` once per session if you need to confirm live models.

| Model Alias | Underlying Model | When to Use |
| :--- | :--- | :--- |
| **`flash`** *(default)* | `DeepSeek-V4.1-Flash` | Fast, cost-effective implementation, boilerplate, tests, parallel fan-out tasks |
| **`pro`** | `DeepSeek-V4-Pro` | Complex multi-file refactors, tricky algorithms, subtle bug fixes |

- **`effort`**: `"high"` (default balance), `"low"` for trivial edits, `"max"` for hardest tasks.
- **`sandbox`**:
  - Implementation: `sandbox="workspace-write"`, `approval_policy="auto"` (default).
  - Read-only exploration/audit: `sandbox="read-only"`, `approval_policy="reject"` (default).
  - Sensitive tasks needing Leader sign-off per approval prompt: `approval_policy="leader"` (pauses in `waiting_for_leader`; resolve via `dsh_reply_callback`).

## 2. Async Dispatch & Multi-Worker Parallel Fan-Out

Each `dsh_run` launches an isolated `dsh --profile acp` subprocess with its own `cwd` and sandbox.

1. **Partition strictly by disjoint writable files or worktrees** before fanning out.
2. **Dispatch asynchronously** for substantive or parallel work:
   - Pass `wait=False` and a shared `leader_task_id` (e.g., `"feat-api-01"`) to each `dsh_run`.
   - Every `dsh_run(wait=False)` returns both `run_id` and `session_id` immediately once ACP handshake finishes.
3. **Wait cleanly without polling**:
   - Call `dsh_wait(leader_task_id="feat-api-01", return_when="all", timeout_seconds=120)` (or `return_when="any"` to process workers as each finishes). Keep `timeout_seconds <= 150`.
   - Inspect progress anytime with `dsh_status(leader_task_id=...)`.
   - Cancel hung or unneeded workers cleanly with `dsh_cancel(run_id=...)`.
4. **Follow-up in context**:
   - Use `dsh_resume(session_id=..., prompt=...)` to send review fixes or follow-up steps to the exact same session (single-writer lock enforced per session).

## 3. Recommended Tri-Agent Pipeline (Plan → Execute → Review)

1. **Plan (Antigravity)**: Write a crisp spec with explicit file ownership, fixed contracts, and exact verification commands.
2. **Execute (`dsh-bridge`)**: Dispatch 1 or N parallel `dsh_run(..., wait=False)` workers (typically `model="flash"` or `"pro"`), then collect via `dsh_wait`.
3. **Review (`codex-bridge`)**: Dispatch Codex in strict `sandbox="read-only"`, `trust_project=False` to audit the diff and edge cases.
4. **Repair loop (if P0/P1 found)**: Feed Codex's concrete findings back to the original `dsh` worker via `dsh_resume(session_id=..., prompt=...)`, re-run acceptance tests, and verify before reporting to the user.
