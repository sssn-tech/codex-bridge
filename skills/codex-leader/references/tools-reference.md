# `codex-bridge` MCP Tools Reference

All 15 tools exposed by `codex-bridge-mcp`:

| Tool | Purpose | Key Parameters |
| :--- | :--- | :--- |
| `codex_capabilities` | Inspect local models, reasoning efforts, permission profiles, and hooks | `cwd?`, `include_hidden_models?` |
| `codex_run` | Start a new Codex thread & task | `cwd`, `prompt?`, `mode` (`desktop_live`\|`headless_rpc`), `model?`, `effort?`, `sandbox?`, `permissions?`, `approval_policy?`, `approvals_reviewer?`, `trust_project?` (default `true`), `collaboration_mode?`, `approved_plan?`, `leader_approval?`, `goal?`, `goal_token_budget?`, `title?`, `leader_task_id?`, `output_schema?`, `enable_ask_leader?`, `open_desktop?`, `wait?`, `timeout_seconds?` |
| `codex_send` | Continue an existing thread | `thread_id`, `prompt`, `mode` (`auto`\|`desktop_live`\|`headless_rpc`), `model?`, `effort?`, `sandbox?`, `approval_policy?`, `output_schema?`, `open_desktop?`, `wait?` |
| `codex_goal` | Manage `/goal` state on a thread | `thread_id`, `action` (`get`\|`set`\|`pause`\|`resume`\|`clear`), `objective?`, `token_budget?`, `open_desktop?` |
| `codex_steer` | Steer an active `headless_rpc` turn mid-flight | `message`, `run_id?`, `thread_id?` |
| `codex_interrupt` | Interrupt an active turn | `run_id?`, `thread_id?` |
| `codex_status` | Inspect active/recent Leader runs, pending callbacks, unacked Hook count | `run_id?`, `thread_id?`, `leader_task_id?`, `limit?` |
| `codex_wait` | Wait for async runs/threads until terminal or `waiting_for_leader` | `run_ids?`, `thread_ids?`, `timeout_seconds?` |
| `codex_get_result` | Read-only Leader summary (final answer, tool calls, tokens, deep link) | `thread_id?`, `run_id?`, `include_tool_outputs?`, `max_turns?` |
| `codex_list_threads` | List Leader ledger threads (`leader_only=true`) or all Codex threads | `cwd?`, `leader_only?`, `leader_task_id?`, `search_term?`, `archived?`, `limit?` |
| `codex_read_thread` | Read-only multi-turn trajectory inspection | `thread_id`, `max_turns?`, `include_tool_outputs?` |
| `codex_manage_thread` | Open in Desktop, rename, archive, unarchive, delete, fork, revert, section move | `thread_id`, `action`, `name?`, `last_turn_id?`, `section_id?` |
| `codex_projects` | Manage Codex Desktop projects | `action` (`list`\|`read`\|`create`\|`update`\|`delete`\|`move`), `project_id?`, `name?`, `roots?`, `before_project_id?` |
| `codex_events` | Poll Codex Hook events (`Stop`, `PermissionRequest`, `PostToolUse`, `SessionEnd`, `Interrupt`) & pending callbacks | `thread_id?`, `event_type?`, `since_id?`, `unacked_only?`, `ack?`, `limit?` |
| `codex_reply_callback` | Reply to a pending `ask_leader` or approval callback to resume Codex | `callback_id`, `answer`, `success?`, `decision?`, `wait?`, `timeout_seconds?` |

## CLI Equivalent (For Non-MCP Agents)

Every core operation is also available via `python3 /path/to/codex-bridge/src/codex_bridge/cli.py` (or `codex-bridge` if installed):

```bash
codex-bridge capabilities
codex-bridge run --cwd /path/to/project --model gpt-6.2-sol --effort medium --prompt "..."
codex-bridge send --thread <THREAD_ID> --prompt "..."
codex-bridge result --thread <THREAD_ID>
codex-bridge threads --cwd /path/to/project
codex-bridge projects list
codex-bridge events --ack
```

## Plan Mode and Leader Approval

Use `codex_run(..., collaboration_mode="plan")` to plan; results expose the latest
`plan` text. Start implementation with `approved_plan="<approved Markdown>"` and
`collaboration_mode="default"`, or switch an existing thread with
`codex_send(..., collaboration_mode="default")` (auto mode selects `headless_rpc`).
CLI: `run --plan`, `run --approved-plan <text-or-file>`, and
`send --collaboration-mode default`.

Set `leader_approval=True` on `codex_run` or `codex_send` in **either**
`desktop_live` or `headless_rpc` (CLI: `--leader-approval`). This changes an unset
or `never` approval policy to `on-request` and forces reviewer `user`.
On `waiting_for_leader`, inspect `pending_callbacks`, then use
`codex_reply_callback(callback_id=..., answer=..., decision="accept")`.
Decisions: `accept`, `acceptForSession`, `decline`, `cancel`.
