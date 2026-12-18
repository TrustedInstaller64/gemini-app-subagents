---
name: gemini-subagent-orchestrator
description: >-
  仅限 macOS 原生 Gemini.app 内部自派生多路隔离上下文子代理使用：在聊天模式（通过 @gemini-subagents 本地 MCP）
  或任务模式（通过本地 MCP 或 gemini-subagent CLI）派遣最多 6 路并行子代理，100% 消耗 Gemini App 订阅额度，
  内置五档模型路由宪法、Git Worktree 并行写隔离与 max_depth=1 防套娃熔断。
---

# Gemini.app 自派生子代理编排指南

当你在 **Gemini.app**（无论是用户直接发起的对话/任务，还是外部派发给你的任务）中遇到以下场景时，请主动派遣隔离上下文子代理，避免单会话上下文膨胀：

- 多角度联网调研、事实交叉核验、多竞品/多方案对比；
- 大仓库代码模块拆解并行实现、独立编写测试、独立多视角盲审；
- 需要隔离长日志/大文本分析后仅汇总精炼结论回父对话。

## 1. 调用通道（聊天模式 vs 任务模式）

- **聊天模式（Chat mode）**：通过已连接的本地 MCP `@gemini-subagents` 调用：
  - `spawn_subagent`：单路子代理
  - `spawn_parallel`：批量并行子代理（上限 6 路，超额自动排队）
  - `spawn_code_pair`：代码专项（`Carbon High` 架构指导 → `Neon` 独立 worktree 编码）
  - `spawn_review_cluster`：深审专项（3~6 路 `Carbon High` 并行盲审集群）
  - `subagent_status`：查询或等待后台 `run_id` 结果与 `git diff`
- **任务模式（Task mode）**：优先直接调用上述本地 MCP 工具；若当前账号未自动直出第三方本地 MCP，直接通过内置终端工具调用同构 CLI：
  - 单路：`gemini-subagent dispatch --task-type <type> --mode <auto|chat|task> --prompt "..." [--dir <abs_path>] [--writable]`
  - 并行：`gemini-subagent parallel --tasks-file /tmp/tasks.json --max-concurrency 6`
  - 代码双阶：`gemini-subagent code-pair --dir <repo_path> --prompt "..."`
  - 深审集群：`gemini-subagent review-cluster --target "..." [--dir <repo_path>]`
  - 状态与合入：`gemini-subagent status --run-id <id>` / `gemini-subagent worktree-apply --run-id <id> --agent-id <aid>`

## 2. 必须遵守的五档模型选档宪法

| 任务类型 (`task_type`) | 固定模型策略 | 典型场景 |
| :--- | :--- | :--- |
| `deep-research` | 固定 **Carbon High** | 多源深度调研、交叉核验、资料综合 |
| `code` | **Carbon High 架构指导** → **Neon 代码实现** | 写代码、重构、修复 Bug、补齐单测（优先用 `spawn_code_pair`） |
| `deep-review` | 固定 **Carbon High 子代理集群** | 代码盲审、安全审计、架构方案评审（优先用 `spawn_review_cluster`） |
| `writing` | 固定 **Hydrogen** | 普通文档撰写、降 AIGC 率 / 去 AI 味、自然语言润色表述 |
| `general` | 激进高配（默认 **Neon** / 回退 **Carbon High**） | 其余未显式归类的复杂推理与综合任务 |

## 3. 双运行模式与安全红线

1. **模式选择**：纯推理/联网检索/审查/文案默认 `mode="chat"`（后台临时对话，秒开、零污染左侧历史列表）；需读写大仓库文件或跑单测使用 `mode="task"`（预建复用槽位，改代码务必加 `writable=true` 触发临时 `git worktree` 隔离）。
2. **严禁无限套娃**：若你的输入开头带有 `[GEMINI-SUBAGENT-LEAF depth=1/1 ...]` 标记，说明你本身已是叶子子代理，**绝对禁止再次调用任何 `spawn_*` 工具或 `gemini-subagent` CLI**。
3. **人工审核上报**：若子代理返回 `status="needs_human_review"`，说明其触发了系统路径/凭证/强推/支付登录等安全红线确认卡，请直接将拦截原因汇报给用户，切勿尝试绕过。
