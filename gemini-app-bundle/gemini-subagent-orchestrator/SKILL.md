---
name: gemini-subagent-orchestrator
description: "MANDATORY subagent orchestration policy for macOS native Gemini.app: when handling multi-source research, code implementation or refactoring, parallel multi-perspective review, long-form writing or natural-language polishing, or decomposable multi-step tasks, the host session MUST dispatch isolated subagents rather than executing serially in a single context."
---

# Gemini.app 强制子代理编排规范（MANDATORY）

> **核心原则**：本技能运行于 macOS 原生 `Gemini.app` 环境，属于 **MANDATORY** 编排协议。只要当前任务满足下文任一触发条件，主会话 **MUST** 优先派生上下文隔离的子代理执行并聚合结果，**MUST NOT** 在主对话中以单会话串行方式直接处理或跳过派发步骤。

---

## 0. 递归深度限制（`max_depth = 1`）

主会话在执行任何调度操作之前，**MUST** 先检查本轮输入内容：

- 如果输入前缀包含 **`[GEMINI-SUBAGENT-LEAF`** 标记，说明当前会话已经处于叶子子代理节点。
- 叶子子代理节点 **MUST NOT** 再次调用任何 `@gemini-subagents` MCP 工具或 `gemini-subagent` CLI 命令。叶子子代理仅需完成自身分配的单一子任务，并按照输入提示中的交付协议（在 `task` 模式下写入 `result.md` 且末行单独写入 `DONE`，或在 `chat` 模式下直接返回结构化结论）结束本轮任务。

---

## 1. 强制派发门禁（MANDATORY Dispatch Gate）

如果当前会话不是叶子子代理节点，则主会话在遇到以下任意一类任务时 **MUST** 立即派生子代理：

| 命中场景 | 强制调用方式 | 禁止行为 |
| :--- | :--- | :--- |
| **多源深度调研 / 竞品对比 / 交叉核验**（包含 `>= 2` 个检索视角或需要综合多份资料） | 主会话 **MUST** 调用 `spawn_subagent(task_type="deep-research")` 或 `spawn_parallel` 拆分为 2 至 6 路并发调研（首选 `Carbon High`） | **MUST NOT** 在单会话中长期串行检索并持续累积上下文 |
| **代码编写 / 功能实现 / 架构重构 / 缺陷修复 / 单元测试编写** | 主会话 **MUST** 调用 `spawn_code_pair`（先由 `Carbon High` 生成架构指导方案，再由 `Neon High` 在任务模式对应的临时 `git worktree` 中完成编码与测试并回传 `git_diff`）；如果需要多模块并行改造，主会话 **MUST** 使用 `spawn_parallel` 并为写任务设置 `writable=true` | **MUST NOT** 跳过架构指导或直接在主工作区执行无隔离的多路并发写操作 |
| **代码审查 / Diff 评审 / 方案评审 / 安全审计** | 主会话 **MUST** 调用 `spawn_review_cluster` 派生 3 至 6 路 `Carbon High` 独立视角并行审查集群 | **MUST NOT** 在同一主会话中自编自审 |
| **长文档撰写 / 降低 AIGC 率 / 自然语言润色** | 主会话 **MUST** 调用 `spawn_subagent(task_type="writing")`（首选 `Hydrogen`） | **MUST NOT** 省略 `task_type="writing"` 导致模型路由偏离 `Hydrogen` |
| **多子问题并行拆解 / 长日志或大型仓库多目录分析**（`>= 2` 个独立子任务） | 主会话 **MUST** 调用 `spawn_parallel` 并发派发（上限为 6 路，超额任务自动排队） | **MUST NOT** 在主窗口内逐一串行读取大量文件而耗尽上下文 |

- **唯一允许跳过派发的豁免情形**：纯单步简单问答（例如简短问候、单一术语释义或单条命令速查），或者当前会话已经处于 `[GEMINI-SUBAGENT-LEAF` 叶子节点状态。

---

## 2. 双通道调用规范（Dual-Channel Invocation Protocol）

### 通道 A：聊天模式（Chat Mode）

- 主会话 **MUST** 调用本地 MCP `@gemini-subagents`（`serverInfo.name` 为 `gemini-app-subagents`）暴露的 5 项标准工具：
  - `spawn_subagent`：派生单个子代理（参数：`prompt`, `role`, `task_type`, `mode`, `model`, `dir`, `writable`, `timeout_min`, `wait_seconds`, `background`）。
  - `spawn_parallel`：批量派生多路子代理（参数：`tasks[]`, `max_concurrency`, `wait_seconds`, `background`）。
  - `spawn_code_pair`：代码双阶流水线（参数：`prompt`, `dir`, `writable`, `timeout_min`, `wait_seconds`, `background`；由 `Carbon High` 提供前置架构指导并由 `Neon High` 在隔离 worktree 中编码）。
  - `spawn_review_cluster`：多视角并行审查集群（参数：`target`, `dir`, `perspectives[]`, `mode`, `wait_seconds`, `background`；默认由 3 路 `Carbon High` 从 `correctness`、`security`、`architecture` 视角并行审查，自定义视角最多 6 路）。
  - `subagent_status`：按 `run_id` 查询或继续等待后台子代理状态、结果正文与 `git_diff`（参数：`run_id`, `wait_seconds`；省略 `run_id` 时列出近期运行记录）。
- 如果当前新对话未检测到 `@gemini-subagents` 工具，主会话 **MUST** 立即提示用户在输入框中输入 `@gemini-subagents` 提及该本地 MCP 服务器以激活工具，随后再执行派发。

### 通道 B：任务模式（Task Mode）

- 主会话 **MUST** 优先直接调用本地 MCP `gemini-subagents` 提供的上述 5 项工具。
- 如果当前任务会话未暴露 MCP 工具，主会话 **MUST** 降级通过终端工具 `run_command` 调用同构 CLI `"$HOME/.local/bin/gemini-subagent"`，并 **MUST NOT** 放弃派生而退回单会话串行处理：
  - 单路派发：`"$HOME/.local/bin/gemini-subagent" dispatch --task-type <type> --mode <auto|chat|task> --prompt "..." [--dir <abs_path>] [--writable]`
  - 并行派发：`"$HOME/.local/bin/gemini-subagent" parallel --tasks-file /tmp/tasks.json --max-concurrency 6`
  - 代码双阶：`"$HOME/.local/bin/gemini-subagent" code-pair --dir <repo_path> --prompt "..."`
  - 并行审查：`"$HOME/.local/bin/gemini-subagent" review-cluster --target "..." [--dir <repo_path>]`
  - 状态查询：`"$HOME/.local/bin/gemini-subagent" status --run-id <run_id> --wait-seconds 60`
  - 补丁合入：`"$HOME/.local/bin/gemini-subagent" worktree-apply --run-id <run_id> --agent-id <agent_id>`

---

## 3. 五档模型路由策略（Model Routing Policy）

主会话在派发子代理时 **MUST** 正确传入 `task_type`，以便底层路由器依据 `config/settings.json` 与 `lib/model_router.py` 锁定首选模型与回退链：

| `task_type` | 模型策略与回退链 | 适用场景 |
| :--- | :--- | :--- |
| `deep-research` | 首选 **Carbon High**（回退：`Neon High`、`Carbon`、`Neon`） | 多源深度调研、事实交叉核验、技术方案对比 |
| `code` | 首选 **Neon High**（任务模式自动匹配 `Neon` 族；回退：`Neon`、`Carbon High`、`Carbon`），默认配套 **Carbon High** 前置架构指导 | 功能实现、代码重构、缺陷修复、单元测试编写（首选 `spawn_code_pair`） |
| `deep-review` | 首选 **Carbon High**（回退：`Neon High`、`Carbon`；默认 3 路集群） | 代码审查、安全审计、架构方案评审（首选 `spawn_review_cluster`） |
| `writing` | 首选 **Hydrogen**（回退：`Carbon High`、`Carbon`、`Neon`） | 文档撰写、降低 AIGC 率、自然语言润色 |
| `general` | 首选 **Neon High**（回退：`Carbon High`、`Neon`、`Carbon`） | 其余未显式归类的综合复杂推理任务 |

---

## 4. 运行模式、Worktree 审阅与安全门禁规范

1. **双模式路由规则**：
   - 纯推理、联网调研、文档写作与纯文本审查任务 **MUST** 路由至 `mode="chat"`（复用 `Gemini.app` 唯一主窗口激活空白临时对话，并通过进程内与跨进程锁串行排队执行，无需挂载目录且不向左侧历史列表写入记录）。
   - 仓库读取、测试执行与源码修改任务 **MUST** 路由至 `mode="task"`（复用预先创建的最多 6 个侧边栏任务槽位并发执行；涉及写代码时 **MUST** 设置 `writable=true` 以启用临时 `git worktree` 隔离）。
2. **后台任务续跑**：如果单次等待超过上限（MCP 默认等待 `145` 秒，上限 `165` 秒）并返回 `status="running"` 与 `run_id`，主会话 **MUST** 调用 `subagent_status(run_id=..., wait_seconds=120)` 持续跟进直至终态，**MUST NOT** 中途丢弃或重复派发同一任务。
3. **先审后合原则**：可写代码子代理完成后，父会话 **MUST** 先审阅返回的 `git_diff` 确认修改未越界且逻辑正确，再执行 `worktree-apply` 合入主仓库并清理临时 worktree（如果需要放弃改动，执行 `worktree-clean`）。
4. **安全门禁不可绕过**：如果子代理返回 `status="needs_human_review"`，说明其操作命中了受保护系统路径、敏感凭证文件、只读越权写入、高危命令或网页支付与身份验证卡片。父会话 **MUST** 原样向用户汇报 `safety_block` 或拦截原因以请求人工决策，**MUST NOT** 尝试改写指令绕过 `safety_gate`。
