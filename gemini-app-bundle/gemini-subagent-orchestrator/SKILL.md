---
name: gemini-subagent-orchestrator
description: "【强制子代理编排规范 / MANDATORY】在 macOS 原生 Gemini.app 聊天模式与任务模式中，凡遇到多维深度调研、代码编写与重构、代码/方案盲审、长文润色降AI率或可并行子任务时，必须优先加载本技能并强制派生隔离上下文子代理执行，严禁单会话串行硬扛。"
---

# Gemini.app 强制子代理编排宪法（MANDATORY）

> **核心原则**：你运行于 macOS 原生 `Gemini.app` 中。本技能不是可选建议，而是**强制编排协议**——凡任务命中下方任一触发条件，你**必须（MUST）**优先通过子代理隔离上下文执行并聚合结果，**严禁（FORBIDDEN）**在主对话内自行单线程硬扛或以“省事”为由跳过派发。

---

## 0. 首要硬红线：防无限套娃熔断（`max_depth = 1`）

在执行任何调度动作前，先检查本轮输入：
- 若输入开头包含 **`[GEMINI-SUBAGENT-LEAF`** 标记，说明**你自身已经是叶子子代理节点**。
- **绝对禁止（MUST NOT）**再次调用任何 `@gemini-subagents` MCP 工具（`spawn_*`）或 `gemini-subagent` CLI；请直接专注完成分配给你的单一子任务，并按输入中的交付协议（写入 `result.md` 末行 `DONE` 或直接回复结论）结束本轮。

---

## 1. 强制触发门禁（MANDATORY Dispatch Gate）

只要当前会话不是叶子节点，遇到以下**任意一类**任务时，**必须立即派遣子代理**（不可省略）：

| 命中场景 | 强制调用方式 | 严禁行为 |
| :--- | :--- | :--- |
| **多源深度调研 / 竞品对比 / 交叉核验**（含 `>= 2` 个检索视角或需多资料综合） | **强制**调用 `spawn_subagent(task_type="deep-research")` 或 `spawn_parallel` 拆分为 2~6 路并发调研（固定 `Carbon High`） | 严禁单会话长篇自行检索堆砌上下文 |
| **代码编写 / 功能实现 / 架构重构 / Bug 修复 / 补全单测** | **强制**调用 `spawn_code_pair`（先由 `Carbon High` 产出架构指导蓝图，再由 `Neon` 在独立临时 `git worktree` 中写码自测并回传 `git diff`）；若为多模块并行改造，使用 `spawn_parallel` 且写任务设置 `writable=true` | 严禁跳过架构指导或直接在主工作区无隔离多路并发改码 |
| **代码审查 / PR Diff 评审 / 方案评审 / 安全审计** | **强制**调用 `spawn_review_cluster` 派生 3~6 路 `Carbon High` 独立视角并行盲审集群 | 严禁主会话“自己写完自己审”走过场 |
| **长文档撰写 / 降 AIGC 率 / 去 AI 味 / 自然语言润色** | **强制**调用 `spawn_subagent(task_type="writing")`（固定 `Hydrogen`） | 严禁不指定 `task_type="writing"` 导致错配模型 |
| **多子问题并行拆解 / 长日志或大仓库多目录分析**（`>= 2` 个独立子任务） | **强制**调用 `spawn_parallel` 并发派发（上限 6 路，超额自动排队） | 严禁在主窗口逐一串行读取刷爆上下文 |

- **唯一允许跳过派发的豁免场景**：纯单步琐碎问答（如简单寒暄、名词一句话释义、单条命令速查），或当前已处于 `[GEMINI-SUBAGENT-LEAF` 叶子会话中。

---

## 2. 强制双通道调用协议（严禁以工具未出现为由放弃派生）

### 通道 A：聊天模式（Chat mode）
- **必须**调用已挂载的本地 MCP `@gemini-subagents` 暴露的 5 项标准工具：
  - `spawn_subagent`：单路子代理（`prompt`, `role`, `task_type`, `mode`, `model`, `dir`, `writable`, `wait_seconds`, `background`）
  - `spawn_parallel`：多路并行子代理（`tasks[]`, `max_concurrency`, `wait_seconds`, `background`）
  - `spawn_code_pair`：代码专项双阶流水线（`Carbon High` 架构指导 → `Neon` 独立 worktree 编码）
  - `spawn_review_cluster`：3~6 路 `Carbon High` 独立视角并行盲审集群
  - `subagent_status`：按 `run_id` 查询或继续阻塞等待后台子代理状态、正文与 `git diff`
- 若当前新对话未检测到 `@gemini-subagents` 工具，**必须立即提醒用户**在输入框中输入 `@gemini-subagents` 提及该本地 MCP 以激活工具，再继续派发。

### 通道 B：任务模式（Task mode）
- **优先**直接调用本地 MCP `gemini-subagents` 的上述 5 项工具；
- 若当前任务会话中 MCP 工具未直接暴露，**强制降级使用本机终端工具 `run_command` 调用同构 CLI**（绝不允许放弃派遣退回单会话硬扛）：
  - 单路派发：`"$HOME/.local/bin/gemini-subagent" dispatch --task-type <type> --mode <auto|chat|task> --prompt "..." [--dir <abs_path>] [--writable]`
  - 并行派发：`"$HOME/.local/bin/gemini-subagent" parallel --tasks-file /tmp/tasks.json --max-concurrency 6`
  - 代码双阶：`"$HOME/.local/bin/gemini-subagent" code-pair --dir <repo_path> --prompt "..."`
  - 深审集群：`"$HOME/.local/bin/gemini-subagent" review-cluster --target "..." [--dir <repo_path>]`
  - 状态查询：`"$HOME/.local/bin/gemini-subagent" status --run-id <run_id> --wait-seconds 60`
  - 补丁合入：`"$HOME/.local/bin/gemini-subagent" worktree-apply --run-id <run_id> --agent-id <agent_id>`

---

## 3. 强制五档模型选档宪法（严禁随意降档）

派发时**必须**正确传入 `task_type`，由底层路由器强制锁定对应模型与回退链：

| `task_type` | 强制模型策略 | 适用场景 |
| :--- | :--- | :--- |
| `deep-research` | 固定 **Carbon High** | 多源深度调研、事实交叉核验、行业/技术对比 |
| `code` | **Carbon High 架构指导** → **Neon 代码实现** | 写代码、重构、修复 Bug、编写单测（首选 `spawn_code_pair`） |
| `deep-review` | 固定 **Carbon High 盲审集群** | 代码盲审、安全审计、架构方案评审（首选 `spawn_review_cluster`） |
| `writing` | 固定 **Hydrogen** | 普通文档撰写、降 AIGC 率 / 去 AI 味、自然语言润色 |
| `general` | 激进高思考深度（默认 **Neon** / 回退 **Carbon High**） | 其余综合复杂推理任务 |

---

## 4. 运行模式选择、Worktree 审阅与安全门禁纪律

1. **双模式路由**：
   - 纯推理、联网调研、文档写作、文本盲审 → `mode="chat"`（后台临时对话，秒开、免挂目录、零污染历史侧边栏）；
   - 读取大仓库、运行测试、修改源码 → `mode="task"`（后台预建 6 槽位复用池；修改源码**必须**传 `writable=true` 触发临时 `git worktree` 隔离）。
2. **后台续跑**：若工具单次等待超过上限返回 `status="running"` 与 `run_id`，**必须**调用 `subagent_status(run_id=..., wait_seconds=120)` 持续跟进直至终态，严禁中途丢弃或重复派发同一任务。
3. **先审后合**：写代码子代理完成后，父会话**必须**先审阅返回的 `git_diff` 无越界、无缺陷，再执行 `worktree-apply` 合入主仓库并清理临时 worktree。
4. **安全拦截严禁绕过**：若子代理返回 `status="needs_human_review"`，说明其操作命中了受保护系统路径、凭证文件、只读越权写、高危命令或网页支付/登录卡片；**必须原样向用户汇报拦截原因请求人工决策**，严禁尝试改写指令绕过安全门禁。
