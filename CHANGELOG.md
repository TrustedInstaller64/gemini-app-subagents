# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] - 2026-12-19

### Changed
- **单主窗口无弹窗复用架构（100% 移除 `New Window` 弹窗路径）**：新增 `ensurePrimaryMainWindow`，`ensureDedicatedWorkerWindow` 与 `ensureSidebarWindow` 全部统一复用 `Gemini.app` 唯一带侧边栏主窗口（仅在完全无窗时唤出主窗并立即归还前台焦点），`closeWorkerWindowSafely` 永不关闭主窗口或唯一标准窗，彻底消除每次派发弹出独立小窗口抢占桌面的问题。
- **单主窗口全程持锁排队与防重入自死锁**：`run-temp-chat`、`run-canvas`、`run-deep-research` 全程持有同一把 `ax_ui.lock` 直至收尾在锁内完成 `restoreModelIfChanged`（及 `run-temp-chat` 带 `--close-window` 时清屏回新对话页）后统一释放，彻底杜绝中途解锁冲突与重入自死锁。
- **Python 编排器进程内主窗口互斥排队**：`SubagentOrchestrator` 新增纯内存 `threading.Lock()`（`_inproc_window_lock`）保护 `chat` / `canvas` / `deep_research` 叶子调用，使 `parallel` / `review_cluster` 多线程任务先在内存排队再启动子进程独立计算 `timeout_sec`，既防止排队耗时挤占单路超时，又避免父子进程 `flock` 互锁。

### Added
- **中文元素模型名双端同构支持**：Swift `normalizeModelTokens`/`parseModelSpec` 与 Python `lib/model_router.py` 同步新增 `碳 → carbon`、`氖 → neon`、`氢 → hydrogen`、`氦 → helium` 解析支持（含 `helium` 模型族）。

### Fixed
- **强化 `activateFreshTemporaryChat`**：当主窗口当前停留在历史对话、任务槽位或非空临时对话时，先点击新对话并切回 `chat-input-mode-ask` 对话态，再等待并直点 `tempChat_button`。
- **修复 `scripts/doctor.sh` 第 41 行 Bash 3.2 `set -u` 变量边界**：将 `$AX_BIN（` 修正为 `${AX_BIN}（`，避免未编译目录在 macOS 默认 Bash 3.2 下误报 `unbound variable`。

## [1.1.0] - 2026-12-19

### Added
- **精确 `(family, tier)` 模型匹配与零 GUI 自测入口**：新增 `ModelSpec` 结构化解析、`modelMatchesTarget(_:target:isTaskMode:)` 及 `test-model-match` 子命令（Python 侧 `lib/model_router.py` 同步提供同构 `parse_model_spec` / `model_matches_target`），彻底消除对话模式下 `"Carbon 高"` / `"Neon 高"` 子串误匹配标准档 `"Carbon"` / `"Neon"` 的问题，并同步校准五档路由候选链。
- **后台无焦点静默拉起 `Gemini.app`**：新增 `ensureGeminiRunning`，默认经 `/usr/bin/open -g -j -b com.google.GeminiMacOS` 静默启动并等待无障碍菜单栏就绪（支持 `--no-auto-launch` 与 `check --ensure-running`）。
- **对话模式原生 `run-deep-research` 与 `run-canvas` 子命令**：支持两阶段 Deep Research 计划捕获/修订/确认执行与 Canvas 源码/文档提取，并同步在 `SubprocessAxBackend` 与 `bin/gemini-subagent` 暴露对应封装。
- **`prepare-task-pool` 可选 `--model` 与自愈重试**：建槽支持指定任务模型候选，并在 2.2s 内速报服务端错误卡片时自动点击「返回」清卡并尝试切下一个模型重试一次。

### Fixed
- **标准窗与侧边栏任务窗分流（Gemini.app v1.156 真机修复）**：`getStandardWindows` / `getMainWindow` 严格仅筛选 `AXStandardWindow` 彻底排除 Mini Chat（`AXDialog`）；建窗前后自动保存并归还前台焦点（`restoreFrontmostIfStolen`）；`closeWorkerWindowSafely` 改为 `wins.count > 2` 保留常驻后台 Worker 标准窗；新增 `hasSidebarCapability` 与 `ensureSidebarWindow` 确保任务池/派发/轮询优先选用带侧边栏的完整标准窗。
- **后台无痕临时对话精准激活**：新增 `setAppMainWindowQuietly`、`pressWindowNewChatButton` 与 `activateFreshTemporaryChat`（优先直点目标窗内 `tempChat_button`，非空临时对话先新开再切），确保 `run-temp-chat` 不串台且不污染侧边栏历史。
- **`copy-button` 完成铁锚点与跨轮防串台**：新增 `countCopyButtons`、`isUiChromeNoise` 与 `extractLatestAssistantTurn`；`collectContentTexts` 默认跳过用户提问 `AXHeading`；移除会误杀按模板输出 JSON 回答的 `promptTrimmed.contains(t)` 子串过滤；`poll-task-slot` 切槽等待 `350ms` 并在检测到提问头（`sawHeading == true`）时绝不回退抓取上一轮历史片段。
- **`chat.failedTurnErrorView` 服务端回合错误（如 `1076`）自愈解锁与 `code=18` 透传**：新增 `inspectFailedTurnError`，在 `dispatch-task-slot` 遇 `needsAttention` 时先经 `inspectConfirmationCard(..., approveIfVerified: false)` 严防误清真实安全确认卡，仅确认是遗留报错卡片时点「返回」自愈解锁；在 `poll-task-slot`、`run-temp-chat`、`run-canvas` 检出服务端回合错误时返回 `ok: false, code: 18`，并在 `SubagentOrchestrator` 首轮即刻失败透传原文（避免误报安全门禁拦截）。

## [1.0.0] - 2026-12-18

### Added
- **Gemini.app 自派生双模式子代理引擎**：支持 macOS 原生 `/Applications/Gemini.app`（`com.google.GeminiMacOS`）在聊天模式（`@gemini-subagents` 本地 Custom MCP）与任务模式（本地 MCP + `gemini-subagent` CLI 双通道）中派遣独立上下文子代理，100% 消耗 Gemini App 订阅额度。
- **后台无焦点 Swift 控制器（`ax_subagent_helper.swift`）**：基于 macOS 原生 `AXUIElement`，保护父窗口不被打扰，支持后台临时对话（`Temporary Chat`）无痕执行与预建任务槽位池复用，并原生兼容中英文模型与思考等级（如 `Carbon 高` ↔ `Carbon High`）。
- **高并发调度与跨进程互斥**：默认最高 6 路并发、跨进程持久化槽位租约（带崩溃进程孤儿租约自动回收）、CLI 独立脱离会话后台子进程（`_bg-worker`）、随机错峰派发与限流指数退避（`5s → 15s → 45s`）。
- **五档激进模型选档宪法**：`deep-research` 固定 `Carbon High`、`code` 固定 `Carbon High` 前置架构指导 + `Neon` 编码实现、`deep-review` 固定 `Carbon High` 多视角并行盲审集群、`writing / low-aigc` 固定 `Hydrogen`、其余任务激进高思考深度默认 `Neon`。
- **安全与隔离护栏**：硬锁 `max_depth=1` 双重防套娃递归熔断；对齐高安全边界的分级确认卡审计门禁（含相对路径穿越防护与常见凭证拦截）；写代码并行任务在已关联父目录内自动创建与回收临时 `git worktree`。
- **RegisterDevice code=13 防护**：全自动 JSON Schema 扁平化清洗器与校验器，确保 5 项 MCP 工具完全兼容 Gemini.app 本地 MCP 注册。
- **开箱即用安装与开源 CI**：提供 `install.sh`、`uninstall.sh`、`scripts/doctor.sh`、`scripts/release_audit.py` 与 GitHub Actions `macos-15` 自动化验证流水线。
