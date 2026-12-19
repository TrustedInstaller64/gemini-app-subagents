# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] - 2026-12-19

### Changed
- **单主窗口复用架构（移除 `New Window` 弹窗路径）**：在 `src/ax_subagent_helper.swift` 中新增 `ensurePrimaryMainWindow`，并将 `ensureDedicatedWorkerWindow` 与 `ensureSidebarWindow` 统一路由至复用 `Gemini.app` 唯一带侧边栏的标准主窗口（仅在当前不存在任何标准窗口时从菜单栏唤出主窗口并立即归还先前的前台焦点）；同时调整 `closeWorkerWindowSafely` 使其不关闭主窗口或唯一标准窗口，避免派发子代理时弹出独立窗口。
- **单主窗口全程持锁串行排队**：`run-temp-chat`、`run-canvas` 与 `run-deep-research` 在整个执行周期内持续持有同一把 `ax_ui.lock`，直至收尾阶段在文件锁保护下完成 `restoreModelIfChanged`（当 `run-temp-chat` 携带 `--close-window` 且正常结束时调用 `pressWindowNewChatButton` 将界面重置为新对话页）后统一释放锁，避免中途解锁引发的窗口状态冲突与重入死锁。
- **Python 编排器进程内主窗口互斥排队**：`SubagentOrchestrator` 新增内存互斥锁 `threading.Lock()`（`_inproc_window_lock`）以串行保护 `chat`、`canvas` 与 `deep_research` 叶子调用，使 `parallel` 与 `review_cluster` 多线程任务先在内存侧排队，轮到执行时再启动子进程独立计算 `timeout_sec`，避免排队等待时间挤占单路超时预算或触发父子进程 `flock` 互锁。

### Added
- **中文元素名称双端同构解析**：Swift 侧 `normalizeModelTokens` / `parseModelSpec` 与 Python 侧 `lib/model_router.py` 同步新增 `碳 -> carbon`、`氖 -> neon`、`氢 -> hydrogen` 与 `氦 -> helium` 的解析支持（包含 `helium` 模型族）。

### Fixed
- **增强 `activateFreshTemporaryChat` 状态复位流程**：当主窗口当前停留在历史对话、任务槽位或非空临时对话（`countCopyButtons(win) > 0`）时，控制器先执行 `pressWindowNewChatButton` 并切换至 `chat-input-mode-ask` 对话态，再等待并点击 `tempChat_button` 以激活空白临时对话。
- **修复 `scripts/doctor.sh` 第 41 行在 Bash 3.2 `set -u` 模式下的变量边界问题**：将 `$AX_BIN（` 修正为 `${AX_BIN}（`，避免尚未编译原生二进制文件时在 macOS 默认 Bash 3.2 环境下触发 `unbound variable` 错误。

## [1.1.0] - 2026-12-19

### Added
- **精确 `(family, tier)` 模型规格匹配与零 GUI 自测子命令**：新增 `ModelSpec` 结构化解析、`modelMatchesTarget(_:target:isTaskMode:)` 以及 `test-model-match` 子命令（Python 侧 `lib/model_router.py` 同步提供同构的 `parse_model_spec` 与 `model_matches_target`），解决对话模式下 `"Carbon 高"` / `"Neon 高"` 子串误匹配标准档位 `"Carbon"` / `"Neon"` 的问题，并同步将 `code` 与 `general` 的默认首选模型校准为 `Neon High`。
- **后台无焦点静默启动 `Gemini.app`**：新增 `ensureGeminiRunning`，默认通过 `/usr/bin/open -g -j -b com.google.GeminiMacOS` 在后台静默启动应用并轮询等待无障碍菜单栏就绪（支持 `--no-auto-launch` 与 `check --ensure-running` 参数）。
- **对话模式原生 `run-deep-research` 与 `run-canvas` 子命令**：支持两阶段 Deep Research 研究计划捕获、修订（`--edit-prompt-file`）与确认执行，以及右侧 Canvas 代码视图和文档视图内容提取，并在 `SubprocessAxBackend`、`SubagentOrchestrator` 与 `bin/gemini-subagent` 中提供对应接口封装。
- **`prepare-task-pool` 可选 `--model` 参数与建槽错误恢复**：槽位预建命令支持指定任务模型候选列表；如果在发送初始化提示后 2.2 秒内出现服务端回合错误卡片（`chat.failedTurnErrorView`），控制器会自动点击“返回”按钮清理卡片并尝试切换至下一个候选模型重试一次。

### Fixed
- **标准窗口过滤与侧边栏任务窗口路由（适配 `Gemini.app` v1.156）**：`getStandardWindows` 与 `getMainWindow` 仅筛选 `AXStandardWindow` 以排除 Mini Chat（`AXDialog`）；窗口操作前后通过 `restoreFrontmostIfStolen` 保存并归还前台焦点；`closeWorkerWindowSafely` 改为保留常驻后台标准窗口；新增 `hasSidebarCapability` 与 `ensureSidebarWindow` 确保任务池与槽位调度优先选用带侧边栏的完整标准窗口。
- **后台临时对话激活隔离**：新增 `setAppMainWindowQuietly`、`pressWindowNewChatButton` 与 `activateFreshTemporaryChat`（优先点击目标窗口内 `tempChat_button`，处于非空临时对话时先新建对话再切换），确保 `run-temp-chat` 会话上下文隔离且不在侧边栏产生历史记录。
- **基于 `copy-button` 的完成判定与跨轮次消息隔离**：新增 `countCopyButtons`、`isUiChromeNoise` 与 `extractLatestAssistantTurn`；`collectContentTexts` 默认跳过用户提问 `AXHeading`；移除可能误滤模板化 JSON 输出的 `promptTrimmed.contains(t)` 子串过滤；`poll-task-slot` 在切换槽位后等待 `350ms`，且在检测到提问标题节点（`sawHeading == true`）时不再回退读取上一轮历史文本。
- **服务端回合错误（`chat.failedTurnErrorView`）解锁与 `code=18` 错误透传**：新增 `inspectFailedTurnError`，在 `dispatch-task-slot` 检测到 `needsAttention` 时先调用 `inspectConfirmationCard(..., approveIfVerified: false)` 确认不存在待处理的安全确认卡，仅在确认为遗留错误卡片时点击“返回”解锁槽位；在 `poll-task-slot`、`run-temp-chat` 与 `run-canvas` 检出服务端回合错误时返回 `ok: false, code: 18`，并在 `SubagentOrchestrator` 中立即终止并透传错误原文，避免将其误报为安全门禁拦截。

## [1.0.0] - 2026-12-18

### Added
- **Gemini.app 自派生双模式子代理编排引擎**：支持 macOS 原生 `/Applications/Gemini.app`（`com.google.GeminiMacOS`）在聊天模式（`@gemini-subagents` Custom Local MCP）与任务模式（本地 MCP 与 `gemini-subagent` CLI 双通道）中派生上下文隔离的子代理，仅消耗 Gemini App 订阅配额。
- **后台无焦点 Swift 控制器（`src/ax_subagent_helper.swift`）**：基于 macOS 原生 `AXUIElement` 接口实现，支持后台临时对话（`Temporary Chat`）执行与预建任务槽位池复用，保持前台应用焦点不被抢占，并支持中英文模型与思考等级标签映射（如 `Carbon 高` 与 `Carbon High`）。
- **并发调度与跨进程互斥机制**：支持默认最高 6 路并发、基于 `fcntl.flock` 的跨进程持久化槽位租约（`slot_leases.json`，含已退出进程孤儿租约自动回收）、脱离会话的 CLI 后台子进程（`_bg-worker`）、随机错峰派发（`dispatch_jitter_sec`）与限流指数退避（`5s`、`15s`、`45s`）。
- **五档模型路由策略**：`deep-research` 首选 `Carbon High`，`code` 首选 `Neon` 并默认搭配 `Carbon High` 前置架构指导，`deep-review` 首选 `Carbon High` 多视角并行审查集群，`writing`（含文档撰写与降低 AIGC 率）首选 `Hydrogen`，`general` 默认首选 `Neon`（回退 `Carbon High`）。
- **安全与写隔离护栏**：在提示词标记与环境变量（`GEMINI_SUBAGENT_DEPTH`）两层实施 `max_depth=1` 派生深度限制；提供分级确认卡安全审计门禁（`lib/safety_gate.py`，包含路径穿越规范化校验、敏感凭据路径与高危命令拦截）；可写代码任务在已关联父目录内自动创建与回收临时 `git worktree`。
- **`RegisterDevice code=13` 兼容性清洗**：提供 `lib/schema_cleaner.py` 对 5 项 MCP 工具的 JSON Schema 执行扁平化清洗与校验（`clean_json_schema`、`sanitize_tools`、`validate_gemini_register_device_compat`），确保兼容 `Gemini.app` 本地 MCP 注册。
- **安装部署脚本与开源 CI 流水线**：提供 `install.sh`、`uninstall.sh`、`scripts/setup.sh`、`scripts/doctor.sh`、`scripts/release_audit.py` 与 GitHub Actions `macos-15` 自动化验证工作流。
