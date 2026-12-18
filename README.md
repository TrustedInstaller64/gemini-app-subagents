<div align="center">

<img src="./assets/logo.svg" width="76" height="76" alt="gemini-app-subagents logo" />

# gemini-app-subagents

**赋能 macOS 原生 Gemini.app（聊天模式与任务模式）自派生多路隔离上下文子代理的本地编排插件。**

*100% 消耗 Gemini App 订阅额度 · 零反代 · 零抓包 · 原生 Swift `AXUIElement` · 6 路并发 · Git Worktree 写隔离*

<p>
  <strong>简体中文</strong> ·
  <a href="./README.en.md">English</a> ·
  <a href="./SECURITY.md">安全边界</a> ·
  <a href="./CONTRIBUTING.md">参与贡献</a> ·
  <a href="./CHANGELOG.md">更新日志</a>
</p>

</div>

---

## 为什么需要这个插件？

截至 `Gemini.app` (`com.google.GeminiMacOS`) `v1.156.x`：

- **聊天模式（Chat mode）** 原生不支持派遣子代理，默认也无法调用本地工具（仅在挂载 Custom Local MCP 并用 `@` 显式提及时可调用）；
- **任务模式（Task mode / Spark）** 虽有服务端黑盒自动并行子智能体，但并未向用户开放可编程的角色定义、独立系统提示词、模型档位路由或本地并行代码隔离能力。

**`gemini-app-subagents`** 专为 **赋能 `Gemini.app` 自身** 而设计（覆盖你在 `Gemini.app` 中直接发起的对话/任务，以及由其他宿主分流给 `Gemini.app` 执行的任务）：让一个 `Gemini.app` 父会话能够按需分裂出最多 **6 个隔离上下文的 `Gemini.app` 子代理会话**，跑完自动回收结论与 `git diff`，**全程仅消耗你的 Gemini App 订阅额度，零消耗其他平台或 Antigravity 额度**。

> [!IMPORTANT]
> **系统要求与零污染承诺**
> - 仅支持 **Apple Silicon（M 系列 `arm64`）+ macOS 15+**，需已安装并登录官方 `/Applications/Gemini.app`。
> - 严格遵守 Google 服务条款：**零反代流出、零网络抓包、零提取 Cookie / OAuth 令牌、零私有 RPC**。
> - 遵循 `/plugin` 目录结构以便统一管理，但刻意**不提供** `mcp_config.json` 与 `rules/AGENTS.md`，不会向 Antigravity 主会话注入任何 MCP 工具或占用上下文预算。

---

## 架构总览

```mermaid
flowchart LR
    Parent["Gemini.app 父会话<br/>(聊天模式 @gemini-subagents / 任务模式)"]
    MCP["并发非阻塞 stdio MCP<br/>(Schema 已清洗防 code=13)"]
    CLI["同构本地 CLI<br/>(gemini-subagent / _bg-worker)"]
    Orch["核心编排器 Orchestrator<br/>(6路并发 · 跨进程槽位租约 · 指数退避 · max_depth=1)"]
    Router["五档激进模型路由器"]
    Gate["分级安全确认门禁"]
    WT["Git Worktree 写隔离"]
    AX["原生 Swift AXUIElement 控制器<br/>(保护父窗口 · 零抢焦点)"]
    ChatSub["临时对话子代理<br/>(Temporary Chat · 无痕秒开)"]
    TaskSub["任务模式子代理<br/>(预建 6 槽位 · result.md)"]

    Parent -->|聊天/任务 MCP| MCP --> Orch
    Parent -->|任务模式 run_command| CLI --> Orch
    Orch --> Router
    Orch --> Gate
    Orch --> WT
    Orch --> AX
    AX -->|纯推理/调研/盲审/润色| ChatSub
    AX -->|读仓/测试/隔离改码| TaskSub
```

---

## 核心特性

1. **双模式子代理按需路由**
   - **临时对话子代理（`chat`）**：纯推理、多源联网调研、盲审与文案润色默认走后台「发起新的临时对话（Temporary Chat）」，免挂目录、秒开秒回、零污染左侧历史列表。
   - **任务槽位子代理（`task`）**：读仓、跑测试与修改源码走后台预建的 6 槽位复用池，通过 `.gemini-subagents/runs/<run_id>/<agent_id>/result.md`（末行 `DONE`）无损回传长篇报告。
2. **五档激进模型选档宪法**（原生适配中英文思考等级，如 `Carbon 高` ↔ `Carbon High`）

| 任务分类 (`task_type`) | 默认模型策略 | 典型场景 |
| :--- | :--- | :--- |
| `deep-research` | 固定 **Carbon High** | 多源深度调研、交叉核验、技术对比 |
| `code` | **Carbon High** 架构指导 → **Neon** 编码实现 | 功能开发、重构、修复 Bug、补全单测（`spawn_code_pair`） |
| `deep-review` | 固定 **Carbon High** 并行集群（3~6 路） | 多视角代码盲审、安全审计、方案评审（`spawn_review_cluster`） |
| `writing` | 固定 **Hydrogen** | 普通文档撰写、降 AIGC 率 / 去 AI 味、自然语言润色 |
| `general` | 激进高思考深度（默认 **Neon**，回退 **Carbon High**） | 其余未显式归类的综合复杂推理任务 |

3. **高并发调度、跨进程租约与防套娃熔断**
   - 默认最高 **6 路并发**（超额自动排队 + 1.0~2.2s 错峰抖动）；命中 `Too many requests` 自动执行 `5s → 15s → 45s` 指数退避。
   - 使用 `fcntl.flock` 维护跨进程持久化槽位租约（`slot_leases.json`），自动探活并回收已退出进程残留的孤儿槽位。
   - 强制 `max_depth = 1` 双重熔断（Prompt 注入 `[GEMINI-SUBAGENT-LEAF ...]` + `GEMINI_SUBAGENT_DEPTH` 环境变量硬拦截），彻底防止孙代理无限递归烧额度。
4. **分级安全确认门禁与并行写隔离**
   - 对齐高安全边界：仅对工作区内常规开发与测试确认卡自动放行；命中受保护系统目录、路径穿越（`../`）、敏感凭证（`~/.ssh`, `.netrc`, `config.json`, `Cookies` 等）、高危命令（`rm -rf`, `sudo`, `git push --force`, `curl | bash`）及网页支付/登录卡片时**绝不自动点击**，立即拦截并挂起上报。
   - 写代码任务（`writable=true`）自动在**同一已关联父目录内**创建临时 `git worktree`（自动继承 Connected Folder 授权、0 弹窗），完成后回传完整 `git diff`，由父会话审阅合入后自动清理。
5. **零第三方依赖与 `RegisterDevice code=13` 防护**
   - Python 代码 100% 兼容 macOS 系统自带 `/usr/bin/python3`（3.9+），零外部包依赖。
   - 内置 `schema_cleaner.py`，自动剔除 `$schema` / `additionalProperties` / `anyOf` / `default` 等导致 Gemini.app `RegisterDevice code=13` 报错的字段，5 项工具总 Schema 仅 ~5.6 KB。

---

## 快速上手

### 1. 克隆并本机编译安装

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-subagents.git
# 或 SSH: git clone git@github.com:TrustedInstaller64/gemini-app-subagents.git
cd gemini-app-subagents
bash install.sh
```

`install.sh` 会同步源码至 `~/.gemini/config/plugins/gemini-app-subagents`，在本机以 `swiftc -O -warnings-as-errors` 编译 `bin/gemini-ax-subagent`（避免 Gatekeeper 拦截），创建 `~/.local/bin/gemini-subagent` 软链，打印已填入你本机真实绝对路径的本地 MCP 启动命令，生成 `.skill` 技能包与备份 JSON，并自动运行端到端体检 `scripts/doctor.sh`。

### 2. 授予 macOS 辅助功能权限（仅需一次）

打开 **系统设置 → 隐私与安全性 → 辅助功能**，添加并开启：
- `~/.gemini/config/plugins/gemini-app-subagents/bin/gemini-ax-subagent`
- 发起调用的终端或宿主应用（如 `Gemini.app` / `Terminal.app`）

### 3. 在 `Gemini.app` 中连接本地 MCP 与导入技能（2 步）

1. **连接本地 MCP（同时赋能聊天模式 `@gemini-subagents` 与任务模式）**
   - 打开 `Gemini.app` → **设置 → 关联的应用 / 自定义应用 → 连接到 MCP 服务器 → 本地 MCP**，依次填写（`bash install.sh` 结束时也会直接在终端输出替换好本机绝对路径的可复制文案）：
     - **名称**：`gemini-subagents`
     - **说明**：`Gemini.app 内部自派生多路隔离上下文子代理引擎（聊天与任务模式通用，100% 消耗 Gemini App 订阅额度）`
     - **命令**（请将 `YOUR_USERNAME` 替换为你的 macOS 用户名，**不要使用 `~`**）：
       ```text
       /usr/bin/python3 /Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp
       ```
       *（如需填写无空格单文件路径，也可直接填可执行脚本绝对路径 `/Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp`）*
     - 勾选 **授予完整文件访问权限** → 点击 **继续**。
   - *提示*：也可切换到 `Gemini.app` **任务模式**，直接让内置 `start_mcp_server` 工具帮你自动注册并持久化该本地 MCP；如同时需要 JSON 参考模板可查看 [gemini-local-mcp.example.json](./gemini-app-bundle/gemini-local-mcp.example.json)。
2. **上传强制编排技能（`SKILL.md`）**
   - 打开 `Gemini.app` → **技能（Skills）→ 上传技能**
   - 直接拖放主文件夹 `./gemini-app-bundle/gemini-subagent-orchestrator`（内含严格 `kebab-case` 名称与强制派发宪法的 `SKILL.md`），或选择安装生成的 `~/.gemini/config/plugins/gemini-app-subagents/gemini-app-bundle/gemini-subagent-orchestrator.skill`（压缩包根路径直接为 `SKILL.md`）。
3. **（可选）预建 6 个任务模式复用槽位**
   - 先在 `Gemini.app` **设置 → 任务 → 关联的文件夹** 添加你的项目顶层父目录，再执行一次：
     ```bash
     gemini-subagent prepare-pool --dir ~/Projects --count 6
     ```

---

## MCP 工具与 CLI 参考

### 暴露给 `Gemini.app` 的 5 项标准 MCP 工具

| 工具名 | 作用 | 关键参数 |
| :--- | :--- | :--- |
| `spawn_subagent` | 派生单个聊天或任务子代理 | `prompt`, `role`, `task_type`, `mode`, `model`, `dir`, `writable`, `wait_seconds`, `background` |
| `spawn_parallel` | 并行派生最多 6 路混合子代理（超额排队） | `tasks[]`, `max_concurrency`, `wait_seconds`, `background` |
| `spawn_code_pair` | `Carbon High` 架构指导 → `Neon` 独立 worktree 编码 | `prompt`, `dir`, `writable`, `timeout_min`, `wait_seconds` |
| `spawn_review_cluster` | 3~6 路 `Carbon High` 独立视角并行盲审 | `target`, `dir`, `perspectives[]`, `mode`, `wait_seconds` |
| `subagent_status` | 查询或阻塞等待后台 `run_id` 结果与 `git diff` | `run_id`, `wait_seconds` |

### 同构 CLI 常用命令

```bash
gemini-subagent doctor                                                 # 环境与 AX 权限自检
gemini-subagent route-preview --task-type code --prompt "重构状态机"    # 预览五档模型路由
gemini-subagent dispatch --task-type deep-research --prompt "..."      # 单路调研子代理
gemini-subagent code-pair --dir ~/Projects/app --prompt "..."          # 架构+编码双阶流水线
gemini-subagent review-cluster --target "审查 diff" --dir ~/Projects/app # Carbon 并行盲审
gemini-subagent status --run-id <run_id>                               # 查询后台进度与结果
gemini-subagent worktree-apply --run-id <run_id> --agent-id neon-coder # 合入补丁并自动清理
```

---

## 配置、排障与卸载

- **自定义配置**：编辑 `~/.gemini/config/plugins/gemini-app-subagents/config/settings.json` 可调整并发上限（`1~6`）、`max_depth`、错峰抖动、限流退避与模型映射表。
- **常见排查**：
  - 辅助功能退出码 `10`：在系统设置「辅助功能」中先 `-` 删除再 `+` 重加 `gemini-ax-subagent`。
  - 任务槽位提示未就绪（退出码 `13`）：先在 `Gemini.app` 关联项目父目录，再跑 `gemini-subagent prepare-pool --dir <父目录> --count 6`。
  - 一键体检：`bash ~/.gemini/config/plugins/gemini-app-subagents/scripts/doctor.sh`
- **完整卸载**：
  ```bash
  bash uninstall.sh --purge-state
  ```

## 开源协议

基于 [MIT License](./LICENSE) 开源。
