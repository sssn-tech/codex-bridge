<p align="right">
  <a href="README.md"><img alt="简体中文" src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-555?style=for-the-badge"></a>
  <a href="README.en.md"><img alt="English" src="https://img.shields.io/badge/English-d97757?style=for-the-badge"></a>
</p>

# codex-bridge

> Turn OpenAI Codex (CLI + Desktop) into a **real-time observable, agent-friendly Executor / Sub-Agent** for any Leader agent (Antigravity, Claude Code, Cursor, Gemini CLI, or custom agents) via zero-dependency **MCP + Skill + Codex Hooks**.

`codex-bridge` is built for developers who **prefer not to talk to Codex directly, yet love Codex's raw coding rigor**: the Leader agent clarifies the ask, writes the spec and reports back in plain language, while Codex does the execution.

## Without codex-bridge: it works, but Codex is a black box

<p align="center">
  <img src="assets/without-bridge-en.gif" alt="Demo without codex-bridge: the Leader shells out to codex exec, can't resume yesterday's session and starts a new one; Codex Desktop shows nothing; the Leader keeps tailing logs and its context usage climbs past 80%" width="100%">
</p>

A Leader agent can already call Codex, usually by running `codex exec` in a shell. That turns Codex into a **disposable, fire-and-forget black box**, with three problems:

1. **Fire-and-forget sessions pile up.** Every `codex exec` starts a new session with no title and no owning task, and the Leader doesn't remember any of them. "Continue yesterday's session" means starting yet another one and re-explaining the background.
2. **You can't see anything.** `codex exec` sessions never show up in Codex Desktop (`source="exec"`). All you see is the Leader: not the prompt it sent Codex (often hidden in a temp file), not Codex's reasoning, commands, or file edits.
3. **The Leader can't tell when Codex is done.** It has to `sleep` + `tail` the log over and over, and each poll dumps hundreds of log lines into its context.

## With codex-bridge: each problem is solved

<p align="center">
  <img src="assets/with-bridge-en.gif" alt="Demo with codex-bridge: the Leader dispatches two specs via codex_run, threads are titled by leader_task_id and recorded in the ledger; Codex Desktop streams the spec, reasoning, commands and diffs live; the Leader idles until a Stop hook wakes it, reports in plain language, then resumes the same thread with codex_send" width="100%">
</p>

The same kind of ask, now through MCP:

| | Without codex-bridge | With codex-bridge |
| :--- | :--- | :--- |
| **1. Sessions** | Every `codex exec` is a new session: untitled, unowned, can't be resumed | `codex_run` records each thread under a `leader_task_id` in a SQLite ledger, titles it `[Leader/<task>] …` and files it under the right project. `codex_send` later continues the **same thread**, with no re-briefing |
| **2. Visibility** | Sessions never reach Codex Desktop, so agent-to-agent messages and Codex's trajectory are invisible | The default `desktop_live` mode streams everything in Codex Desktop: the Leader's spec, reasoning, commands and diffs. You can jump in and steer at any time |
| **3. Awareness** | The Leader polls logs and wastes its context | Codex Hooks (`Stop` / `PostToolUse` / `PermissionRequest`) wake the Leader. No polling while it waits, and no context spent |

One more detail in the demo: Codex replies in terse jargon (highlighted in amber), so the Leader translates the result into plain language and includes a `codex://threads/<id>` link to the full trajectory.

### More highlights

| | |
| :--- | :--- |
| 🧭 **Plan Mode & Leader Approval** | Native Plan Mode (`collaboration_mode="plan"` / `approved_plan`) for plan-then-implement flows, plus **Top-Level Agent Approval** (`leader_approval=true`) in both `desktop_live` (via synchronous `PermissionRequest` Hook) and `headless_rpc`, so the Leader can review and approve/deny escalations before Codex executes them. |
| 🧠 **Each agent does what it's good at** | Codex is an excellent executor, but it's **prompt-sensitive** and replies in terse jargon. The Leader owns requirements, writes the spec, and **translates the results for humans**. |
| 🪶 **Zero dependencies** | Python 3.9+ standard library only, no `pip install`. Works with any MCP client (Antigravity, Claude Code, Cursor, Gemini CLI, …). |

---

## How it works

Standard `codex exec` runs are hidden from Codex Desktop's sidebar (`source="exec"`), while driving a live thread directly through an external `app-server` holds an exclusive writer lock (`~/.codex/thread-writer-locks/*.lock`), causing Codex Desktop to show *"This is open in another app"*.

`codex-bridge` solves both problems with a **dual-mode architecture**:

1. **`desktop_live` (Default — Real-Time Streaming in Codex Desktop)**
   - Spins up a lightweight `codex app-server --stdio` (~0.15s) to create the thread with exact `cwd`, `model`, `effort`, `sandbox`/`permissions`, `approval_policy`, `approvals_reviewer`, `title`, and optional `/goal`, then exits immediately to release the writer lock.
   - Queues the prompt into Codex's cross-process queue (`codex queue`) and opens `codex://threads/<id>`.
   - **Codex Desktop takes ownership cleanly (zero lock conflict, zero refresh)** and streams every reasoning/tool step live under the matching project.
   - `codex-bridge` tails the rollout JSONL read-only to return structured results to the Leader.

2. **`headless_rpc` (Direct App-Server Control & Parallel Workers)**
   - Runs `codex app-server --stdio` directly for features that need an active JSON-RPC stream:
     - **`output_schema`**: strict JSON Schema output
     - **`enable_ask_leader=true`**: injects an `ask_leader` dynamic tool (`item/tool/call`) so Codex can pause mid-turn and ask the Leader for decisions
     - **`codex_steer` / `codex_interrupt`**: live mid-turn steering or cancellation
     - **Parallel background fan-out** without stealing macOS window focus
   - Releases the writer lock cleanly on turn completion so the thread renders natively in Codex Desktop.

3. **Bidirectional Linkage & Traceability**
   - **SQLite Ledger (`~/.codex-bridge/ledger.sqlite`)**: groups multiple Codex threads under a `leader_task_id`, stores deep links (`codex://threads/<id>`), and indexes Hook/callback events.
   - **Codex Hooks (`~/.codex/hooks.json`)**: streams `Stop`, `PermissionRequest`, `PostToolUse`, `SessionEnd`, and `Interrupt` events back to the Leader — even when the human continues a thread manually in Codex Desktop.

---

## Zero-Dependency Quickstart

Requires **Python 3.9+** and **Codex CLI** (`codex` on `PATH` or `CODEX_BIN`). No `pip install` or `venv` required.

### One-Click Setup

```bash
# Install for Antigravity + Codex Hooks
python3 install.py --target antigravity --target codex-hooks

# Or install for Claude Code / Cursor / Gemini CLI / all
python3 install.py --target claude-code
python3 install.py --target cursor
python3 install.py --target gemini-cli
python3 install.py --target all

# Or inspect ready-to-paste snippets without modifying files
python3 install.py --print-configs
```

> **Note for Codex Hooks**: After running `--target codex-hooks`, open Codex CLI or Desktop and run `/hooks` once to review and trust the `codex-bridge` hooks.

### Manual MCP Configuration (Any MCP Client)

Add to your agent's MCP config (`~/.gemini/config/mcp_config.json`, `~/.claude.json`, `~/.cursor/mcp.json`, `~/.gemini/settings.json`, etc.):

```json
{
  "mcpServers": {
    "codex-bridge": {
      "command": "python3",
      "args": ["/ABSOLUTE/PATH/TO/codex-bridge/src/codex_bridge/mcp_server.py"]
    }
  }
}
```

For Claude Code CLI:

```bash
claude mcp add --scope user codex-bridge -- python3 /ABSOLUTE/PATH/TO/codex-bridge/src/codex_bridge/mcp_server.py
```

---

## Exposed MCP Tools (15 Tools)

| Category | Tools |
| :--- | :--- |
| **Discovery** | `codex_capabilities` (models, reasoning efforts, permission profiles, hooks) |
| **Execution** | `codex_run`, `codex_send`, `codex_goal`, `codex_steer`, `codex_interrupt` |
| **Async & Results** | `codex_status`, `codex_wait`, `codex_get_result` |
| **History & Threads** | `codex_list_threads`, `codex_read_thread`, `codex_manage_thread` |
| **Projects** | `codex_projects` (`list` / `read` / `create` / `update` / `delete` / `move`) |
| **Two-Way Wakeup** | `codex_events` (Hooks & callbacks), `codex_reply_callback` (`ask_leader` / approvals) |

---

## Included Agent Skill (`skills/codex-leader/`)

Point any Agent Skills-compatible client at `skills/codex-leader/SKILL.md` (done automatically by `install.py`) to teach your Leader agent:
- When to pick `desktop_live` vs `headless_rpc`
- How to route models, reasoning efforts, permissions, and `/goal`
- How to correlate multi-step invocations with `leader_task_id` and report `codex://threads/<id>` links back to the user

---

## Standalone CLI

```bash
python3 src/codex_bridge/cli.py capabilities
python3 src/codex_bridge/cli.py run --cwd /path/to/repo --model gpt-6.2-sol --effort medium --prompt "Run tests and summarize"
python3 src/codex_bridge/cli.py send --thread <THREAD_ID> --prompt "Now fix the failing test"
python3 src/codex_bridge/cli.py threads --cwd /path/to/repo
python3 src/codex_bridge/cli.py projects list
python3 src/codex_bridge/cli.py events --ack
```

---

## Companion Extension: `dsh-bridge` (DeepSeek Harness Parallel MCP)

> This branch (`dsh-bridge`) adds a self-contained, zero-dependency local MCP server and companion Skill for **DeepSeek Harness (`dsh --profile acp`)** under [`dsh-bridge/`](dsh-bridge/), leaving the original `codex-bridge` files untouched for clean upstream syncing.

### Tri-Agent Workflow (`Leader → dsh-bridge → codex-bridge`)

Pair `dsh-bridge` with `codex-bridge` to split planning, parallel execution, and independent verification:
1. **Leader Agent (Planner)**: Defines requirements, contracts, file ownership boundaries, and acceptance commands.
2. **`dsh-bridge` (Parallel Executor)**: Runs isolated `dsh --profile acp` worker subprocesses using your logged-in DeepSeek Account (`DeepSeek-V4.1-Flash` / `DeepSeek-V4-Pro`), with true N-way parallelism, per-session single-writer locking (`dsh_resume`), SQLite persistence, and mid-turn permission callbacks (`dsh_reply_callback`).
3. **`codex-bridge` (Independent Reviewer)**: Audits `dsh`'s changes in strict `sandbox="read-only"` mode; any P0/P1 findings are routed back to the original `dsh` session via `dsh_resume`.

### Exposed MCP Tools (9 Tools)

| Category | Tools |
| :--- | :--- |
| **Discovery** | `dsh_capabilities` (local `dsh` version, account models, reasoning efforts, sandbox modes) |
| **Execution & Resume** | `dsh_run` (sync or async `wait=false` parallel fan-out), `dsh_resume` (single-writer locked), `dsh_cancel` |
| **Async & Results** | `dsh_status`, `dsh_wait` (`return_when="all" \| "any"`), `dsh_get_result` |
| **Sessions & Approvals** | `dsh_list_sessions`, `dsh_reply_callback` (for `approval_policy="leader"`) |

### Quick MCP Setup

Add `dsh-bridge` alongside `codex-bridge` in your MCP configuration (e.g., `~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "dsh-bridge": {
      "command": "python3",
      "args": ["/ABSOLUTE/PATH/TO/codex-bridge/dsh-bridge/src/dsh_bridge/mcp_server.py"],
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

See [`dsh-bridge/README.md`](dsh-bridge/README.md) for environment variables (`DSH_BIN`, `DSH_BRIDGE_HOME`) and details, and [`dsh-bridge/skills/dsh-leader/SKILL.md`](dsh-bridge/skills/dsh-leader/SKILL.md) for the companion Skill.

---

## Repository Structure

```text
codex-bridge/
├── install.py                         # Universal one-click installer (Antigravity, Claude Code, Cursor, Gemini CLI, Codex Hooks)
├── pyproject.toml                     # Zero-dependency Python 3.9+ package
├── assets/{without,with}-bridge-{zh,en}.gif  # README demos (storyboards in assets/demo/, rebuild with build.sh)
├── configs/                           # Example MCP & Codex Hooks JSON configs
├── skills/codex-leader/               # Generic Leader Agent Skill + references
├── src/codex_bridge/
│   ├── config.py                      # Path & Codex binary discovery
│   ├── rpc.py                         # Thread-safe stdio & Unix WebSocket JSON-RPC clients
│   ├── ledger.py                      # SQLite Leader traceability & events ledger
│   ├── rollout.py                     # Read-only rollout JSONL parser & live tailer
│   ├── engine.py                      # Core desktop_live & headless_rpc orchestrator
│   ├── mcp_server.py                  # Zero-dependency MCP stdio server (15 tools)
│   ├── hook_bridge.py                 # Codex lifecycle Hook bridge
│   └── cli.py                         # Standalone CLI
├── dsh-bridge/                        # Zero-dependency DeepSeek Harness (ACP) parallel MCP extension (added on this branch)
│   ├── README.md                      # dsh-bridge documentation
│   ├── pyproject.toml                 # Zero-dependency Python 3.9+ package
│   ├── skills/dsh-leader/SKILL.md     # Companion Leader Skill & tri-agent pipeline guide
│   ├── src/dsh_bridge/                # config / acp_client / ledger / engine / mcp_server / cli
│   └── tests/                         # Unit tests & fake ACP server
└── tests/test_bridge.py               # Unit & MCP protocol smoke tests
```

## License

MIT
