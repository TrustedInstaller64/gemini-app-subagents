# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-18

### Added
- **Gemini.app 自派生双模式子代理引擎**：支持 macOS 原生 `/Applications/Gemini.app`（`com.google.GeminiMacOS`）在聊天模式（`@gemini-subagents` 本地 Custom MCP）与任务模式（本地 MCP + `gemini-subagent` CLI 双通道）中派遣独立上下文子代理，100% 消耗 Gemini App 订阅额度。
- **后台无焦点 Swift 控制器（`ax_subagent_helper.swift`）**：基于 macOS 原生 `AXUIElement`，保护父窗口不被打扰，支持后台临时对话（`Temporary Chat`）无痕执行与预建任务槽位池复用，并原生兼容中英文模型与思考等级（如 `Carbon 高` ↔ `Carbon High`）。
- **高并发调度与跨进程互斥**：默认最高 6 路并发、跨进程持久化槽位租约（带崩溃进程孤儿租约自动回收）、CLI 独立脱离会话后台子进程（`_bg-worker`）、随机错峰派发与限流指数退避（`5s → 15s → 45s`）。
- **五档激进模型选档宪法**：`deep-research` 固定 `Carbon High`、`code` 固定 `Carbon High` 前置架构指导 + `Neon` 编码实现、`deep-review` 固定 `Carbon High` 多视角并行盲审集群、`writing / low-aigc` 固定 `Hydrogen`、其余任务激进高思考深度默认 `Neon`。
- **安全与隔离护栏**：硬锁 `max_depth=1` 双重防套娃递归熔断；对齐高安全边界的分级确认卡审计门禁（含相对路径穿越防护与常见凭证拦截）；写代码并行任务在已关联父目录内自动创建与回收临时 `git worktree`。
- **RegisterDevice code=13 防护**：全自动 JSON Schema 扁平化清洗器与校验器，确保 5 项 MCP 工具完全兼容 Gemini.app 本地 MCP 注册。
- **开箱即用安装与开源 CI**：提供 `install.sh`、`uninstall.sh`、`scripts/doctor.sh`、`scripts/release_audit.py` 与 GitHub Actions `macos-15` 自动化验证流水线。
