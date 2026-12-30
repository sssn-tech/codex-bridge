# dsh-bridge

Zero-dependency local **Model Context Protocol (MCP)** server and multi-worker parallel orchestrator for **DeepSeek Harness (`dsh --profile acp`)**, designed to mirror `codex-bridge` ergonomics.

## Features

- **Zero external dependencies**: Pure Python 3.9+ standard library (`sqlite3`, `subprocess`, `threading`, `json`).
- **DeepSeek Account ready**: Uses `dsh --profile acp` and automatically routes to your logged-in `deepseek-account` models (`DeepSeek-V4.1-Flash` via `flash`, `DeepSeek-V4-Pro` via `pro`), no separate API key needed.
- **True N-way parallel workers**: Each worker runs in its own isolated `dsh --profile acp` subprocess with independent `cwd` and `DSH_PERMISSION_MODE` (`read-only`, `workspace-write`, `danger-full-access`).
- **Persistent sessions & ledger**: SQLite ledger (`~/.dsh-bridge/ledger.db`) and per-run raw ACP traces (`~/.dsh-bridge/traces/<run_id>.jsonl`) survive MCP restarts and support `dsh_resume`.
- **Mid-turn permission interception**: Supports `approval_policy="auto" | "leader" | "reject"` with `dsh_reply_callback`.

## Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `dsh_capabilities` | Discover local `dsh` binary, version, logged-in models, efforts, and sandbox modes |
| `dsh_run` | Launch a new isolated `dsh` worker (sync `wait=true` or async `wait=false` for parallel fan-out) |
| `dsh_resume` | Send follow-up instructions to an existing `session_id` (enforces single-writer safety) |
| `dsh_status` | Live progress, elapsed time, tool calls, token usage, and pending callbacks |
| `dsh_wait` | Wait on one or more parallel `run_ids` / `session_ids` / `leader_task_id` (`return_when="all" \| "any"`) |
| `dsh_get_result` | Fetch full `final_message`, `tool_calls`, `usage`, and `trace_path` |
| `dsh_cancel` | Send ACP `session/cancel` and terminate the worker process tree |
| `dsh_list_sessions` | List ledger sessions (and optionally native `dsh` sessions) |
| `dsh_reply_callback` | Approve/reject a paused `session/request_permission` callback |

## Environment Variables

- `DSH_BIN`: Optional explicit path to `dsh.cmd` / `dsh`. If unset, auto-discovers via `PATH`, Windows Start Menu shortcut, and standard install locations.
- `DSH_BRIDGE_HOME`: Optional state directory (defaults to `~/.dsh-bridge`).
