<p align="right">
  <a href="README.md"><img alt="简体中文" src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-d97757?style=for-the-badge"></a>
  <a href="README.en.md"><img alt="English" src="https://img.shields.io/badge/English-555?style=for-the-badge"></a>
</p>

# codex-bridge

> 把 OpenAI Codex（CLI + Desktop）变成**任意顶层 Agent 都能自由编排、人类可以在 Codex Desktop 实时围观轨迹**的通用 Executor / Sub-Agent。顶层 Agent 可以是 Antigravity、Claude Code、Cursor、Gemini CLI 或你自己写的 Agent。基于零依赖的 **MCP + Skill + Codex Hooks** 实现。

<p align="center">
  <img src="assets/demo-zh.gif" alt="codex-bridge 演示：用户向 Claude 提需求，Claude 写出精确 Spec 并拉起 Codex Desktop 作为实时 sub-agent 执行，Codex 通过 Hook 回传结果，Claude 再用人话向用户汇报" width="100%">
</p>

**动图里发生了什么：**

1. **你用大白话向顶层 Agent 提需求**（Claude Code、Gemini CLI 等）。
2. **顶层 Agent 把需求写成精确的 Spec**（目标、范围、禁止改动的部分、验收命令、停止条件），通过 MCP `codex_run` 派发出去。
3. **Codex Desktop 被拉起，作为实时 sub-agent 执行。** 每一步推理、命令和 diff 都实时可见，你随时可以接管、引导。
4. **Codex Hooks 回调。** `Stop` / `PostToolUse` / `PermissionRequest` 事件唤醒顶层 Agent，不需要轮询。
5. **顶层 Agent 用人话汇报。** Codex 的黑话（动图中用琥珀色高亮）留在幕后；汇报里附带 `codex://threads/<id>` 链接，可以直接跳到完整轨迹。

### 适合谁？

如果你**不想直接和 Codex 打交道，但很欣赏 Codex 的代码实现能力**，`codex-bridge` 就是为你准备的。

诚然，直接用 Gemini CLI 或 Claude Code 也能调用 Codex（通常是跑一条 `codex exec` 命令），但那种做法基本把 Codex 当成了**随用随弃的一次性黑盒工具**：
- 执行过程中的 session 对开发者完全不可见（不会出现在 Codex Desktop 里，只能干等最后一段文本）；
- 会话无法统一管理、很难回溯和续聊（Gemini 和 Claude Code 也不会专门替你长期记忆这些 Codex 会话）。

`codex-bridge` 把 Codex 升级为**可实时围观、可审批、可追溯、可随时接管**的常驻子 Agent。

### 项目亮点

| | |
| :--- | :--- |
| 👀 **实时可见** | Codex 在 **Codex Desktop** 里运行，而不是藏起来的 `codex exec` 任务。执行过程中完整轨迹都看得见，没有写锁冲突。 |
| 🔁 **Hook 驱动的协作** | MCP 向下派发任务，Codex Hooks 向上推送事件。顶层 Agent 和 Codex 靠事件协作，你在 Desktop 里手动接着跑的线程也能回传。 |
| 🧭 **Plan Mode 与顶层 Agent 审批** | 支持原生 Plan Mode（`collaboration_mode="plan"` / `approved_plan`）先规划再实施，并支持**顶层 Agent 审批**（`leader_approval=true`），无论是 `desktop_live`（同步 `PermissionRequest` Hook）还是 `headless_rpc`，高危命令与文件修改都可先交由顶层 Agent 审阅放行。 |
| 🧠 **各司其职** | Codex 执行力很强，但**对提示词敏感**，回复也满是黑话。顶层 Agent 负责理清需求、写 Spec，再**把结果翻译成人话**。 |

---

## 为什么需要 `codex-bridge`？

普通的 `codex exec` 运行不会出现在 Codex Desktop 的侧边栏里（`source="exec"`）；而如果通过外部 `app-server` 直接驱动一个活跃线程，又会持有独占写锁（`~/.codex/thread-writer-locks/*.lock`），导致 Codex Desktop 提示 *"This is open in another app"*。

`codex-bridge` 用**双模式架构**同时解决这两个问题：

1. **`desktop_live`（默认：在 Codex Desktop 中实时流式展示）**
   - 启动一个轻量的 `codex app-server --stdio`（约 0.15 秒），按指定的 `cwd`、`model`、`effort`、`sandbox`/`permissions`、`approval_policy`、`approvals_reviewer`、`title` 以及可选的 `/goal` 创建线程，然后立即退出、释放写锁。
   - 把 prompt 放进 Codex 的跨进程队列（`codex queue`），并打开 `codex://threads/<id>`。
   - **Codex Desktop 干净地接管线程（无锁冲突、无需刷新）**，在对应项目下实时展示每一步推理和工具调用。
   - `codex-bridge` 以只读方式追踪 rollout JSONL，把结构化结果返回给顶层 Agent。

2. **`headless_rpc`（直接控制 App-Server，适合并行 Worker）**
   - 直接运行 `codex app-server --stdio`，用于需要活跃 JSON-RPC 流的功能：
     - **`output_schema`**：严格按 JSON Schema 输出
     - **`enable_ask_leader=true`**：注入 `ask_leader` 动态工具（`item/tool/call`），让 Codex 能在一轮执行中途暂停，向顶层 Agent 请示决策
     - **`codex_steer` / `codex_interrupt`**：执行中途实时引导或取消
     - **后台并行分发**，不会抢走 macOS 的窗口焦点
   - 一轮结束后干净地释放写锁，线程可以在 Codex Desktop 中原生展示。

3. **双向关联与可追溯**
   - **SQLite 账本（`~/.codex-bridge/ledger.sqlite`）**：用 `leader_task_id` 把多个 Codex 线程归到同一个任务下，保存深链接（`codex://threads/<id>`），并索引 Hook 和回调事件。
   - **Codex Hooks（`~/.codex/hooks.json`）**：把 `Stop`、`PermissionRequest`、`PostToolUse`、`SessionEnd`、`Interrupt` 事件推回顶层 Agent，即使是人在 Codex Desktop 里手动继续的线程也一样。

---

## 零依赖快速开始

需要 **Python 3.9+** 和 **Codex CLI**（`codex` 在 `PATH` 中，或设置 `CODEX_BIN`）。不需要 `pip install`，也不需要 `venv`。

### 一键安装

```bash
# 为 Antigravity 安装，并配置 Codex Hooks
python3 install.py --target antigravity --target codex-hooks

# 或者为 Claude Code / Cursor / Gemini CLI / 全部安装
python3 install.py --target claude-code
python3 install.py --target cursor
python3 install.py --target gemini-cli
python3 install.py --target all

# 或者只打印可直接粘贴的配置片段，不修改任何文件
python3 install.py --print-configs
```

> **关于 Codex Hooks**：运行 `--target codex-hooks` 之后，打开 Codex CLI 或 Desktop，执行一次 `/hooks`，审阅并信任 `codex-bridge` 的 hooks。

### 手动配置 MCP（适用于任意 MCP 客户端）

把下面的内容加入你的 Agent 的 MCP 配置（`~/.gemini/config/mcp_config.json`、`~/.claude.json`、`~/.cursor/mcp.json`、`~/.gemini/settings.json` 等）：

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

Claude Code CLI 用户：

```bash
claude mcp add --scope user codex-bridge -- python3 /ABSOLUTE/PATH/TO/codex-bridge/src/codex_bridge/mcp_server.py
```

---

## 提供的 MCP 工具（共 15 个）

| 类别 | 工具 |
| :--- | :--- |
| **能力发现** | `codex_capabilities`（模型、推理强度、权限配置、hooks） |
| **执行** | `codex_run`、`codex_send`、`codex_goal`、`codex_steer`、`codex_interrupt` |
| **异步与结果** | `codex_status`、`codex_wait`、`codex_get_result` |
| **历史与线程** | `codex_list_threads`、`codex_read_thread`、`codex_manage_thread` |
| **项目** | `codex_projects`（`list` / `read` / `create` / `update` / `delete` / `move`） |
| **双向唤醒** | `codex_events`（Hooks 与回调）、`codex_reply_callback`（`ask_leader` / 审批） |

---

## 附带的 Agent Skill（`skills/codex-leader/`）

让任意支持 Agent Skills 的客户端加载 `skills/codex-leader/SKILL.md`（`install.py` 会自动完成），教会你的顶层 Agent：
- 什么时候用 `desktop_live`，什么时候用 `headless_rpc`
- 如何选择模型、推理强度、权限和 `/goal`
- 如何用 `leader_task_id` 关联多次调用，并把 `codex://threads/<id>` 链接汇报给用户

---

## 独立 CLI

```bash
python3 src/codex_bridge/cli.py capabilities
python3 src/codex_bridge/cli.py run --cwd /path/to/repo --model gpt-6.2-sol --effort medium --prompt "Run tests and summarize"
python3 src/codex_bridge/cli.py send --thread <THREAD_ID> --prompt "Now fix the failing test"
python3 src/codex_bridge/cli.py threads --cwd /path/to/repo
python3 src/codex_bridge/cli.py projects list
python3 src/codex_bridge/cli.py events --ack
```

---

## 仓库结构

```text
codex-bridge/
├── install.py                         # 通用一键安装器（Antigravity、Claude Code、Cursor、Gemini CLI、Codex Hooks）
├── pyproject.toml                     # 零依赖 Python 3.9+ 包
├── assets/demo-{zh,en}.gif            # README 演示动图（分镜与渲染脚本在 assets/demo/）
├── configs/                           # MCP 与 Codex Hooks 的 JSON 配置示例
├── skills/codex-leader/               # 通用顶层 Agent Skill 及参考文档
├── src/codex_bridge/
│   ├── config.py                      # 路径与 Codex 可执行文件发现
│   ├── rpc.py                         # 线程安全的 stdio 与 Unix WebSocket JSON-RPC 客户端
│   ├── ledger.py                      # SQLite 任务追踪与事件账本
│   ├── rollout.py                     # 只读 rollout JSONL 解析与实时追踪
│   ├── engine.py                      # desktop_live 与 headless_rpc 核心调度
│   ├── mcp_server.py                  # 零依赖 MCP stdio 服务（15 个工具）
│   ├── hook_bridge.py                 # Codex 生命周期 Hook 桥接
│   └── cli.py                         # 独立 CLI
└── tests/test_bridge.py               # 单元测试与 MCP 协议冒烟测试
```

## 许可证

MIT
