<p align="right">
  <a href="README.md"><img alt="简体中文" src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-d97757?style=for-the-badge"></a>
  <a href="README.en.md"><img alt="English" src="https://img.shields.io/badge/English-555?style=for-the-badge"></a>
</p>

# codex-bridge

> 把 OpenAI Codex（CLI + Desktop）变成**任意顶层 Agent 都能自由编排、人类可以在 Codex Desktop 实时围观轨迹**的通用 Executor / Sub-Agent。顶层 Agent 可以是 Antigravity、Claude Code、Cursor、Gemini CLI 或你自己写的 Agent。基于零依赖的 **MCP + Skill + Codex Hooks** 实现。

如果你**不想直接和 Codex 打交道，但很欣赏 Codex 的代码实现能力**，`codex-bridge` 就是为你准备的：顶层 Agent 负责理解需求、写 Spec、用人话汇报，Codex 负责执行。

## 不用 codex-bridge：能调用，但 Codex 是个黑盒

<p align="center">
  <img src="assets/without-bridge-zh.gif" alt="不用 codex-bridge 的演示：顶层 Agent 用 codex exec 调用 Codex，接不上昨天的会话只能新开；Codex Desktop 里什么也看不到；顶层 Agent 反复 tail 日志轮询，上下文占用一路涨到 80% 以上" width="100%">
</p>

顶层 Agent 本来就能调用 Codex，通常是在 shell 里跑一条 `codex exec`。但这样做，Codex 只是一个**随用随弃的一次性黑盒工具**，会碰到三个问题：

1. **顶层 Agent 随用随弃，Codex 会话一团乱。** 每次 `codex exec` 都新开一个会话，没有标题，也不归属任何任务，顶层 Agent 也不会替你记住它们。想“接着上次那个会话”继续改，只能再开一个，把背景重新交代一遍。
2. **开发者看不见。** `codex exec` 的会话不会出现在 Codex Desktop 里（`source="exec"`）。你只能盯着顶层 Agent：它给 Codex 发了什么 prompt（常常藏在临时文件里），Codex 每一步怎么想、跑了什么命令、改了哪些文件，你都看不到。
3. **顶层 Agent 对执行无感知。** 它不知道 Codex 什么时候跑完，只能 `sleep` + `tail` 日志反复轮询，每一轮都把几百行日志塞进自己的上下文。

## 用了 codex-bridge：三个问题逐一解决

<p align="center">
  <img src="assets/with-bridge-zh.gif" alt="使用 codex-bridge 的演示：顶层 Agent 通过 codex_run 派发两份 Spec，线程按 leader_task_id 命名并记入账本；Codex Desktop 实时展示 Spec、推理、命令和 diff；顶层 Agent 空闲等待，由 Stop Hook 唤醒后用人话汇报；之后用 codex_send 在同一线程里续聊" width="100%">
</p>

同样的需求，这次顶层 Agent 通过 MCP 调用 Codex：

| | 不用 codex-bridge | 用 codex-bridge |
| :--- | :--- | :--- |
| **① 会话管理** | 每次 `codex exec` 都是新会话：无标题、无归属，无法续聊 | `codex_run` 按 `leader_task_id` 把线程记入 SQLite 账本，线程自动命名为 `[Leader/<task>] …` 并归到对应项目；之后用 `codex_send` 在**同一线程**里续聊，不用重新交代背景 |
| **② 可见性** | 会话不进 Codex Desktop，Agent 之间传了什么、Codex 做了什么都看不到 | 默认的 `desktop_live` 模式在 Codex Desktop 里实时展示整个过程：顶层 Agent 发来的 Spec、推理、命令、diff 都看得见，你随时可以接管、引导 |
| **③ 执行感知** | 只能反复轮询日志，白白消耗上下文 | Codex Hooks（`Stop` / `PostToolUse` / `PermissionRequest`）主动唤醒顶层 Agent；等待期间不轮询，也不占上下文 |

动图里还有一个细节：Codex 的回复满是黑话（琥珀色高亮），顶层 Agent 会把它翻译成人话再汇报，并附上 `codex://threads/<id>` 链接，点开就是完整轨迹。

### 其他亮点

| | |
| :--- | :--- |
| 🧭 **Plan Mode 与顶层 Agent 审批** | 支持原生 Plan Mode（`collaboration_mode="plan"` / `approved_plan`）先规划再实施，并支持**顶层 Agent 审批**（`leader_approval=true`）。无论是 `desktop_live`（同步 `PermissionRequest` Hook）还是 `headless_rpc`，高危命令和文件修改都可以先交给顶层 Agent 审阅放行。 |
| 🧠 **各司其职** | Codex 执行力很强，但**对提示词敏感**，回复也满是黑话。顶层 Agent 负责理清需求、写 Spec，再**把结果翻译成人话**。 |
| 🪶 **零依赖** | 只用 Python 3.9+ 标准库，不需要 `pip install`；任意 MCP 客户端都能接入（Antigravity、Claude Code、Cursor、Gemini CLI 等）。 |

---

## 工作原理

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

## 附带扩展：`dsh-bridge`（DeepSeek Harness 多 Worker 并行 MCP）

> 本分支（`dsh-bridge`）在独立子目录 [`dsh-bridge/`](dsh-bridge/) 下新增了 **DeepSeek Harness (`dsh --profile acp`)** 的零依赖本地 MCP Server 与配套 Skill，不改动原 `codex-bridge` 代码，便于后续随时同步上游 `main`。

### 为什么搭配 `codex-bridge` 使用？

在多 Agent 协作中，可以把「规划、并行实现、独立审查」拆成三段式流水线：
1. **顶层 Agent（Leader / Planner）**：理清需求、拆解模块、写清契约与验收标准。
2. **`dsh-bridge`（Executor）**：通过官方 ACP（`dsh --profile acp`）复用已登录的 DeepSeek Account（`DeepSeek-V4.1-Flash` / `DeepSeek-V4-Pro`），支持 **N 路独立子进程真并行**（按目录/文件隔离）、同会话单写锁续聊（`dsh_resume`）和权限审批拦截（`dsh_reply_callback`）。
3. **`codex-bridge`（Independent Reviewer）**：以 `sandbox="read-only"` 对 `dsh` 的改动做独立审计与边界测试；发现问题后再由 `dsh_resume` 在原会话中定点修复。

### 提供的 MCP 工具（共 9 个）

| 类别 | 工具 |
| :--- | :--- |
| **能力发现** | `dsh_capabilities`（本机 `dsh` 版本、已登录模型、推理档位与沙盒模式） |
| **执行与续聊** | `dsh_run`（支持 `wait=false` 并行扇出）、`dsh_resume`（同会话续跑 + 单写锁）、`dsh_cancel` |
| **异步与结果** | `dsh_status`、`dsh_wait`（`return_when="all" \| "any"`）、`dsh_get_result` |
| **会话与审批** | `dsh_list_sessions`、`dsh_reply_callback`（`approval_policy="leader"` 审批回调） |

### 快速配置 MCP

将 `dsh-bridge` 与 `codex-bridge` 一并加入 MCP 配置（如 `~/.gemini/config/mcp_config.json`）：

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

更多细节、环境变量（`DSH_BIN` / `DSH_BRIDGE_HOME`）与单测说明见 [`dsh-bridge/README.md`](dsh-bridge/README.md)，配套 Skill 位于 [`dsh-bridge/skills/dsh-leader/SKILL.md`](dsh-bridge/skills/dsh-leader/SKILL.md)。

---

## 仓库结构

```text
codex-bridge/
├── install.py                         # 通用一键安装器（Antigravity、Claude Code、Cursor、Gemini CLI、Codex Hooks）
├── pyproject.toml                     # 零依赖 Python 3.9+ 包
├── assets/{without,with}-bridge-{zh,en}.gif  # README 演示动图（分镜与渲染脚本在 assets/demo/，运行 build.sh 重新生成）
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
├── dsh-bridge/                        # DeepSeek Harness (ACP) 零依赖多 Worker MCP 扩展（本分支新增）
│   ├── README.md                      # dsh-bridge 使用文档
│   ├── pyproject.toml                 # 零依赖 Python 3.9+ 包
│   ├── skills/dsh-leader/SKILL.md     # 配套 Leader Skill（含三段式协作流程）
│   ├── src/dsh_bridge/                # config / acp_client / ledger / engine / mcp_server / cli
│   └── tests/                         # 单元测试与模拟 ACP 服务
└── tests/test_bridge.py               # 单元测试与 MCP 协议冒烟测试
```

## 许可证

MIT
