# Bidirectional Linkage: Codex Hooks & `ask_leader` Dynamic Tools

`codex-bridge` supports two complementary ways for Codex (Executor) to notify or wake up the Leader:

## 1. Codex Lifecycle Hooks (Works in Desktop + CLI + RPC)

Installed into `~/.codex/hooks.json` via `python3 install.py --target codex-hooks`.
Every hook invokes `codex_bridge/hook_bridge.py`, which writes structured records to:
- `~/.codex-bridge/ledger.sqlite` (queryable via `codex_events`)
- `~/.codex-bridge/events.jsonl` (newline-delimited JSON for external watchers/daemons)

| Hook Event | Trigger | Behavior |
| :--- | :--- | :--- |
| `Stop` | Codex finishes a turn | Records `last_assistant_message` and updates run status; if `~/.codex-bridge/stop_directives/<thread_id>.json` contains `{"reason": "..."}`, consumes it and instructs Codex to continue automatically (`{"decision":"block","reason":"..."}`). |
| `PermissionRequest` | Codex is about to request human approval | Records tool name & input into `codex_events` so Leader is notified immediately. |
| `PostToolUse` (`async: true`) | After `Bash` or `apply_patch` finishes | Background non-blocking trajectory telemetry. |
| `SessionEnd` / `Interrupt` | Thread ends or user interrupts turn | Records lifecycle termination for cleanup. |

> **First-time trust**: Non-managed hooks in `~/.codex/hooks.json` are hash-verified by Codex. After installing or editing `hooks.json`, run `/hooks` once inside Codex CLI/Desktop and trust the `codex-bridge` hooks.

## 2. Mid-Turn `ask_leader` Dynamic Tool (`headless_rpc`)

Pass `enable_ask_leader=True` to `codex_run`:

1. `codex-bridge` registers the `ask_leader(question, context)` function tool on `thread/start`.
2. When Codex needs a decision mid-turn, Codex sends a JSON-RPC `item/tool/call` request and pauses.
3. `codex_run` / `codex_wait` returns immediately with:
   ```json
   {
     "status": "waiting_for_leader",
     "pending_callbacks": [
       {"callback_id": "cb_...", "tool_name": "ask_leader", "request": {"arguments": {"question": "..."}}}
     ]
   }
   ```
4. The Leader calls `codex_reply_callback(callback_id="cb_...", answer="Use TOML.")`.
5. Codex receives the answer inline and finishes the turn seamlessly.
