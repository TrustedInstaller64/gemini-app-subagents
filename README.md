<div align="center">

<img src="./assets/logo.svg" width="76" height="76" alt="gemini-app-subagents logo" />

# gemini-app-subagents

**支持 macOS 原生 Gemini.app（聊天模式与任务模式）自派生多路隔离上下文子代理的本地编排插件。**

*仅消耗 Gemini App 订阅配额 · 无反向代理 · 无网络抓包 · 原生 Swift `AXUIElement` · 最高 6 路并发 · Git Worktree 写隔离*

<p>
  <strong>简体中文</strong> ·
  <a href="./README.en.md">English</a> ·
  <a href="./SECURITY.md">安全边界</a> ·
  <a href="./CONTRIBUTING.md">参与贡献</a> ·
  <a href="./CHANGELOG.md">更新日志</a>
</p>

</div>

---

## 概述

截至 `Gemini.app`（`com.google.GeminiMacOS`）`v1.156.x`，原生桌面客户端在子代理调度方面存在以下运行边界：

- **聊天模式（Chat mode）**：客户端默认不支持派生子代理，且默认不开放本地工具调用；仅当用户挂载本地 Custom MCP 服务器并在输入框通过 `@` 显式提及时，当前会话才可调用对应的本地工具。
- **任务模式（Task mode / Spark）**：客户端虽然为部分云端任务内置了服务端自动并行机制，但尚未向用户开放可编程的角色定义、独立系统提示词、多档模型路由策略以及本地代码库并行写隔离能力。

`gemini-app-subagents`（`v1.2.0`）使 `Gemini.app` 会话能够在本地按需派生最多 **6 个上下文相互隔离的 `Gemini.app` 子代理**，并在执行结束后自动汇总结构化结论与 `git diff` 变更补丁。所有模型推理请求均由本机官方 `Gemini.app` 客户端执行，仅消耗用户的 Gemini App 订阅配额，不消耗其他平台或 Antigravity 的配额。

> [!IMPORTANT]
> **运行环境要求与系统隔离边界**
> - **硬件与操作系统**：本插件仅支持搭载 **Apple Silicon（`arm64`）与 macOS 15 及以上版本** 的设备，且本机需已安装并登录官方 `/Applications/Gemini.app`。
> - **本地运行时依赖**：本插件仅依赖 macOS 系统内置的 `/usr/bin/python3`（Python 3.9+ 标准库，无第三方包依赖）与 Xcode Command Line Tools（`swiftc`）。
> - **服务条款合规边界**：本插件不监听任何 TCP 或 HTTP 端口，不拦截网络数据包，不读取 Cookie、OAuth 令牌或 Keychain 凭据，也不调用未公开的私有 RPC 接口。
> - **宿主上下文隔离**：仓库遵循标准 `/plugin` 目录结构，但不包含 `mcp_config.json` 与 `rules/AGENTS.md`，因此不会向 Antigravity 主会话注册 MCP 工具，也不会占用其上下文预算。

---

## 架构总览

```mermaid
flowchart LR
    Parent["Gemini.app 父会话 (聊天模式 @gemini-subagents / 任务模式)"]
    MCP["并发非阻塞 stdio MCP (Schema 已清洗)"]
    CLI["同构本地 CLI (gemini-subagent / _bg-worker)"]
    Orch["核心编排器 Orchestrator (并发控制 / 槽位租约 / 指数退避 / max_depth=1)"]
    Router["五档模型路由器"]
    Gate["分级安全确认门禁"]
    WT["Git Worktree 写隔离"]
    AX["原生 Swift AXUIElement 控制器 (单主窗口复用)"]
    ChatSub["临时对话模式 (chat / canvas / deep-research)"]
    TaskSub["任务槽位池 (最多 6 槽位 / result.md)"]

    Parent -->|"MCP 调用"| MCP --> Orch
    Parent -->|"CLI 命令"| CLI --> Orch
    Orch --> Router
    Orch --> Gate
    Orch --> WT
    Orch --> AX
    AX -->|"串行排队执行"| ChatSub
    AX -->|"后台并发槽位"| TaskSub
```

---

## 核心机制与功能特性

### 1. 单主窗口复用与双模式并发调度

原生控制器 `bin/gemini-ax-subagent`（由 `src/ax_subagent_helper.swift` 在本地编译生成）通过 `ensurePrimaryMainWindow` 仅筛选 `AXStandardWindow` 标准窗口（排除 `AXDialog` 迷你窗口），全程复用带侧边栏的唯一主窗口。控制器不会调用“新窗口 / New Window”菜单创建独立弹窗，也不会关闭用户的主窗口。如果 `Gemini.app` 尚未运行，控制器默认通过 `/usr/bin/open -g -j -b com.google.GeminiMacOS` 在后台静默启动应用并等待菜单栏就绪（可通过 `--no-auto-launch` 参数关闭该行为），并在唤出窗口后自动归还先前的系统前台焦点。

- **`chat` 模式（临时对话）**：控制器在唯一主窗口内激活空白临时对话（`Temporary Chat`），不在侧边栏保留历史记录，也无需预先挂载本地项目目录，通常适用于纯逻辑推理、公开信息调研、多视角文本评审与文档润色。由于 `chat`、`canvas` 与 `deep-research` 模式共享同一主窗口，Python 编排器通过进程内互斥锁 `threading.Lock`（`_inproc_window_lock`）与跨进程文件锁 `~/.cache/gemini-app-subagents/ax_ui.lock` 对此类请求执行串行排队。子进程在持有文件锁期间恢复原始模型并将界面重置为新对话页，随后再统一释放锁，从而避免排队等待时间挤占单个子代理的执行超时预算。
- **`task` 模式（预建任务槽位池）**：编排器在已关联父目录下复用最多 6 个预先创建的侧边栏会话槽位（记录于 `task_pool.json`），通常适用于代码库读取、测试运行与源码修改。编排器通过 `fcntl.flock`（`pool.lock`）与 `slot_leases.json` 维护跨进程槽位租约，并自动探测回收已退出进程遗留的孤儿租约；派发与轮询操作仅短时持有界面锁以切换槽位，使最多 6 个任务槽位能够在后台并发执行，并通过 `<mount_dir>/.gemini-subagents/runs/<run_id>/<agent_id>/result.md`（末行单独写入 `DONE`）回传完整执行结果。

### 2. 五档模型路由策略

模型路由器（`lib/model_router.py`）与原生控制器（`src/ax_subagent_helper.swift`）同步实现了结构化的 `(family, tier)` 规格解析，同时支持英文模型名称、中文思考档位（“极高”、“超高”、“最高”、“高”、“中”、“低”、“标准”、“自动”）以及中文元素名称（“碳”、“氖”、“氢”、“氦”）。在对话模式下，路由器精确匹配目标模型族与思考档位，避免“Carbon 高”误匹配标准档位“Carbon”；在任务模式下，由于服务端固定思考深度，控制器按模型族自动匹配可用选项。

| 任务分类 (`task_type`) | 首选模型 | 回退链 | 说明与适用场景 |
| :--- | :--- | :--- | :--- |
| `deep-research` | `Carbon High` | `Neon High` -> `Carbon` -> `Neon` | 多源信息调研、事实交叉核验、技术方案对比 |
| `code` | `Neon High`（任务模式自动匹配 `Neon`） | `Neon` -> `Carbon High` -> `Carbon` | 代码实现、重构与单元测试；`spawn_code_pair` 默认启用 `Carbon High` 前置架构指导（回退链为 `Neon High` -> `Carbon`） |
| `deep-review` | `Carbon High` | `Neon High` -> `Carbon` | 多视角并行审查集群（默认 3 路并发，支持 3 至 6 路独立视角） |
| `writing` | `Hydrogen` | `Carbon High` -> `Carbon` -> `Neon` | 技术文档撰写、降低 AIGC 率与自然语言润色（支持 `doc`、`low-aigc` 等分类别名） |
| `general` | `Neon High` | `Carbon High` -> `Neon` -> `Carbon` | 未显式归类的综合推理任务 |

### 3. 并发节流、限流退避与单层派生限制

- **错峰派发与指数退避**：编排器支持 `1` 至 `6` 路并发（默认值为 `6`），在每次派发前施加 `1.0` 至 `2.2` 秒的随机错峰延迟（`dispatch_jitter_sec`）。如果请求触发短时限流（退出码 `19`），编排器将按 `5` 秒、`15` 秒、`45` 秒的间隔执行带随机抖动的指数退避重试；如果检测到订阅配额耗尽或服务端回合错误（`chat.failedTurnErrorView`，退出码 `18`），编排器将立即终止当前任务并原样透传错误信息。
- **单层派生深度限制**：编排器默认将最大派生深度设置为 `max_depth = 1`，通过提示词前缀标记（`[GEMINI-SUBAGENT-LEAF ...`）与 `GEMINI_SUBAGENT_DEPTH` 环境变量进行双重校验，阻止叶子子代理继续派生下级子代理（命中限制时返回 `RECURSION_BLOCKED`）。
- **脱离会话的后台执行**：当 CLI 命令携带 `--background` 参数时，主进程将派生脱离当前终端会话的 `_bg-worker` 子进程（`start_new_session=True`）以持续管理长耗时任务，并在 `status` 查询期间通过检测 `worker_pid` 存活状态自动恢复异常中断的任务记录。

### 4. 分级安全确认门禁与 Git Worktree 写隔离

- **分级确认门禁（`lib/safety_gate.py`）**：安全审计模块首先对确认卡片中的绝对路径、波浪号路径与相对路径（含 `../`）执行规范化展开与工作区边界校验，并在自动点击批准按钮前校验确认卡片的 SHA-256 摘要（`compute_card_fingerprint`），以防止界面状态变化引发误操作。该门禁仅对授权工作区内的白名单读写工具以及通过分段语法校验的常规本地开发测试命令自动放行；对于内容为空或长度超过 `16,384` 字符而被截断的卡片、受保护的 macOS 系统目录（`/System`、`/Library`、`/Applications`、`/usr`、`/bin`、`/sbin`、`/etc` 等）、敏感凭据路径（`~/.ssh`、`~/.aws`、`~/.gnupg`、`.netrc`、`.npmrc`、`.pypirc`、`Keychain`、`.gemini/config/config.json`、`Cookies` 等）、高危命令（`sudo`、`rm -rf`、`git push --force`、`curl | bash` 等）、只读模式下的写入请求以及涉及支付、结账或身份验证的卡片，门禁均会阻断自动放行并转为人工审核状态。
- **Git Worktree 写隔离（`lib/worktree_manager.py`）**：当任务指定 `writable=true` 且目标路径位于 Git 仓库内时，工作树管理器会在已关联父目录内的 `<mount_root>/.gemini-subagents/worktrees/<run_id>/<agent_id>` 路径下创建临时 `git worktree` 与独立分支 `subagent/<run_id>/<agent_id>`。该临时目录直接继承 `Gemini.app` 已关联文件夹的访问授权，无需重复弹出授权窗口。子代理执行完毕后，管理器通过 `git add -N` 采集包含新增未跟踪文件在内的完整 `git diff`，供父会话通过 `worktree-apply` 合入主仓库（单次补丁上限为 2 MB）或通过 `worktree-clean` 回收临时工作树与分支。

### 5. 零第三方依赖与 MCP Schema 兼容性清洗

- **系统内置运行时**：全部 Python 模块仅调用 macOS 系统预装 `/usr/bin/python3`（Python 3.9+）的标准库，无需配置虚拟环境或安装第三方依赖包。
- **Schema 清洗（`lib/schema_cleaner.py`）**：MCP 服务端在启动阶段自动移除 `$schema`、`additionalProperties`、`anyOf`、`oneOf`、`allOf`、`not`、`default`、`examples`、`title`、`$defs`、`definitions` 与 `$ref` 等字段，使 5 项工具的总体 Schema 体积保持在约 5.6 KB（低于 `8,192` 字节的校验上限），从而避免在 `Gemini.app` 中注册本地 MCP 时触发 `RegisterDevice code=13` 错误。

---

## 快速开始

### 1. 克隆仓库并执行本机编译安装

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-subagents.git
# 或通过 SSH 克隆: git clone git@github.com:TrustedInstaller64/gemini-app-subagents.git
cd gemini-app-subagents
bash install.sh
```

`install.sh` 支持 `--prefix <dir>`、`--dry-run` 与 `--skip-doctor` 选项。安装脚本会将源码同步至 `~/.gemini/config/plugins/gemini-app-subagents`，调用 `scripts/setup.sh` 使用 `swiftc -O -warnings-as-errors` 在本机编译 `bin/gemini-ax-subagent`，创建 `~/.local/bin/gemini-subagent` 与 `~/.local/bin/gemini-subagent-mcp` 符号链接，生成 `gemini-app-bundle/gemini-local-mcp.json` 与 `gemini-app-bundle/gemini-subagent-orchestrator.skill`，并在末尾调用 `scripts/doctor.sh` 执行环境自检。

### 2. 授予 macOS 辅助功能权限

请打开 **系统设置 -> 隐私与安全性 -> 辅助功能**，添加并启用以下两项权限（通常仅需在首次安装时配置一次）：

- `~/.gemini/config/plugins/gemini-app-subagents/bin/gemini-ax-subagent`
- 发起调用的终端或宿主应用程序（例如 `Gemini.app` 或 `Terminal.app`）

### 3. 在 `Gemini.app` 中连接本地 MCP 并导入编排技能

1. **连接本地 MCP 服务器（同时支持聊天模式 `@gemini-subagents` 与任务模式）**
   - 打开 `Gemini.app` -> **设置 -> 关联的应用 / 自定义应用 -> 连接到 MCP 服务器 -> 本地 MCP**，按以下内容填写配置项（`bash install.sh` 执行结束时也会在终端打印已填入本机绝对路径的配置文本）：
     - **名称**：`gemini-subagents`
     - **说明**：`Gemini.app 内部自派生多路隔离上下文子代理引擎（聊天与任务模式通用，仅消耗 Gemini App 订阅配额）`
     - **命令**（请将 `YOUR_USERNAME` 替换为实际的 macOS 用户名，请勿使用 `~` 缩写）：
       ```text
       /usr/bin/python3 /Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp
       ```
       如果界面要求填写不含空格的单一可执行文件路径，您也可以直接填写 `/Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp`。
     - 勾选 **授予完整文件访问权限**，随后点击 **继续**。如需查看 JSON 格式的参考配置，请参阅 [gemini-local-mcp.example.json](./gemini-app-bundle/gemini-local-mcp.example.json)。

2. **上传编排技能（`SKILL.md`）**
   - 打开 `Gemini.app` -> **技能（Skills） -> 上传技能**。
   - 选择仓库内的 `./gemini-app-bundle/gemini-subagent-orchestrator` 文件夹（根目录包含采用 `kebab-case` 命名的 `SKILL.md`），或者选择安装脚本生成的 `~/.gemini/config/plugins/gemini-app-subagents/gemini-app-bundle/gemini-subagent-orchestrator.skill` 技能包。

3. **（可选）预建 6 个任务模式复用槽位**
   - 请先在 `Gemini.app` 的 **设置 -> 任务 -> 关联的文件夹** 中添加项目所在的顶层父目录，再运行以下命令初始化任务槽位池：
     ```bash
     gemini-subagent prepare-pool --dir ~/Projects --count 6
     ```

---

## MCP 工具与 CLI 命令参考

### 暴露给 `Gemini.app` 的 5 项标准 MCP 工具

在同步等待模式下，MCP 工具调用默认最多等待 `145` 秒（上限为 `165` 秒）。如果子代理在到达等待上限时仍在运行，工具将返回 `status: "running"` 与对应的 `run_id`，后台工作线程将继续执行直至任务结束。

| 工具名称 | 功能说明 | 参数列表（`*` 表示必填参数） |
| :--- | :--- | :--- |
| `spawn_subagent` | 派生单个聊天模式或任务模式子代理 | `prompt*`, `role`, `task_type`, `mode`, `model`, `dir`, `writable`, `timeout_min`, `wait_seconds`, `background` |
| `spawn_parallel` | 并行派生最多 6 路子代理（超出部分自动排队） | `tasks*`（数组元素包含 `prompt*` 及可选 `role`, `task_type`, `mode`, `model`, `dir`, `writable`）, `max_concurrency`, `wait_seconds`, `background` |
| `spawn_code_pair` | 执行 `Carbon High` 架构指导与 `Neon High`（任务模式匹配 `Neon`）独立 worktree 编码流水线 | `prompt*`, `dir*`, `writable`, `timeout_min`, `wait_seconds`, `background` |
| `spawn_review_cluster` | 派生 3 至 6 路 `Carbon High` 子代理按独立视角并行审查 | `target*`, `dir`, `perspectives`, `mode`, `wait_seconds`, `background` |
| `subagent_status` | 按 `run_id` 查询或等待任务状态、输出正文与 `git diff`（省略 `run_id` 时列出近期记录） | `run_id`, `wait_seconds` |

### 12 项公开 CLI 子命令

| 子命令 | 功能说明 | 常用选项 |
| :--- | :--- | :--- |
| `doctor` | 检查辅助功能权限、原生二进制状态、任务槽位池与状态目录 | 无必填选项 |
| `route-preview` | 预览给定任务类型的五档模型选档结果与回退链 | `--task-type`, `--prompt`, `--model` |
| `dispatch` | 派发单个 `chat` 或 `task` 子代理 | `--prompt` / `--prompt-file`, `--role`, `--task-type`, `--mode`, `--model`, `--dir`, `--writable`, `--timeout-min`, `--wait-seconds`, `--background` |
| `parallel` | 从 JSON 任务文件批量并行派发子代理 | `--tasks-file`, `--max-concurrency`, `--wait-seconds`, `--background` |
| `code-pair` | 执行前置架构指导与隔离 worktree 编码双阶段流水线 | `--prompt` / `--prompt-file`, `--dir`, `--readonly`, `--timeout-min`, `--wait-seconds`, `--background` |
| `review-cluster` | 启动多视角并行审查子代理集群 | `--target` / `--target-file`, `--dir`, `--perspectives`, `--mode`, `--wait-seconds`, `--background` |
| `status` | 查询指定 `run_id` 的执行进度或列出近期运行记录 | `--run-id`, `--wait-seconds` |
| `prepare-pool` | 为已关联父目录预建最多 6 个后台任务复用槽位 | `--dir`, `--count`, `--model` |
| `worktree-apply` | 将子代理临时 worktree 的变更补丁合入主仓库并可选清理工作树 | `--run-id`, `--agent-id`, `--keep` |
| `worktree-clean` | 清理指定子代理的临时 worktree 与临时分支 | `--run-id`, `--agent-id` |
| `deep-research` | 调用对话模式原生 Deep Research（支持 `plan`、`confirm` 与 `auto` 阶段） | `--phase`, `--prompt` / `--prompt-file`, `--conv-id`, `--edit-prompt` / `--edit-prompt-file`, `--model`, `--timeout-sec`, `--close-window`, `--no-auto-launch` |
| `canvas` | 调用对话模式右侧 Canvas 并提取代码视图或文档视图内容 | `--prompt` / `--prompt-file`, `--model`, `--no-prefer-code`, `--timeout-sec`, `--keep-window`, `--no-auto-launch` |

常用命令行调用示例：

```bash
gemini-subagent doctor
gemini-subagent route-preview --task-type code --prompt "重构状态机"
gemini-subagent dispatch --task-type deep-research --prompt "对比主流本地任务调度方案"
gemini-subagent code-pair --dir ~/Projects/app --prompt "补充状态校验与单元测试"
gemini-subagent review-cluster --target "审查近期变更 diff" --dir ~/Projects/app
gemini-subagent status --run-id <run_id>
gemini-subagent worktree-apply --run-id <run_id> --agent-id neon-coder
```

---

## 配置管理、故障排查与卸载

### 配置文件与运行状态目录

- **配置文件**：用户可通过编辑 `~/.gemini/config/plugins/gemini-app-subagents/config/settings.json` 调整并发上限（`max_concurrency`，取值范围 `1` 至 `6`）、最大派生深度（`max_depth`）、错峰延迟区间（`dispatch_jitter_sec`）、限流退避序列（`rate_limit_backoff_sec`）、默认超时参数（`default_timeout_min`、`mcp_wait_seconds_default`、`mcp_wait_seconds_max`）、临时对话完成后清屏开关（`close_temp_chat_window_on_done`）、模型路由表（`model_routing`）以及安全门禁路径列表（`safety_gate`）。
- **状态目录**：运行时状态数据默认存储于 `~/.cache/gemini-app-subagents`（可通过环境变量 `GEMINI_SUBAGENT_STATE_DIR` 覆盖），其中包含 `runs/`、`prompts/`、`logs/`、`task_pool.json`、`slot_leases.json`、`ax_ui.lock`、`dispatch.lock` 与 `pool.lock`。

### 常见退出码与排查方法

| 退出码 | 状态含义 | 建议排查方法 |
| :--- | :--- | :--- |
| `10` | 当前进程缺少 macOS 辅助功能权限（`AXIsProcessTrusted=false`） | 在 **系统设置 -> 隐私与安全性 -> 辅助功能** 中将 `bin/gemini-ax-subagent` 与宿主应用移除后重新添加并启用 |
| `11` | `Gemini.app` 未安装、未运行或后台静默启动后等待菜单栏超时 | 确认 `/Applications/Gemini.app` 已安装并登录账号，手动启动一次应用后重新运行 `gemini-subagent doctor` |
| `12` | 控制器未能定位或唤出 `Gemini.app` 标准主窗口（`AXStandardWindow`） | 检查客户端主窗口是否处于正常可访问状态，并确认辅助功能授权已生效 |
| `13` | 侧边栏未找到目标任务槽位、槽位正在运行、存在待确认卡片或建槽失败 | 确认已在 `Gemini.app` 中关联目标父目录，随后运行 `gemini-subagent prepare-pool --dir <父目录> --count 6` |
| `18` | `Gemini.app` 返回服务端回合错误卡片（`chat.failedTurnErrorView`） | 查看输出中的原始服务端错误文本，核对当前模型可用性、账号配额或网络连接后重试 |
| `19` | 请求触发短时限流（`Too many requests`）或达到订阅配额上限 | 短时限流将由编排器自动按指数退避重试；若配额已达上限，请等待配额周期重置或切换订阅账号 |
| `124` | 等待模型回复、Deep Research 或 Canvas 生成完成超时 | 通过 `--timeout-min` 或 `--timeout-sec` 调大超时阈值，或添加 `--background` 转为后台异步执行 |

### 本地测试、健康检查与卸载

```bash
# 使用 macOS 系统内置 Python 3.9+ 运行全套单元测试
/usr/bin/python3 -m unittest discover -s tests -v

# 运行本地端到端环境健康检查
bash ~/.gemini/config/plugins/gemini-app-subagents/scripts/doctor.sh

# 运行开源发布隐私与 MCP Schema 合规审计
/usr/bin/python3 scripts/release_audit.py

# 卸载插件并清理运行状态缓存（不影响用户项目源码文件）
bash uninstall.sh --purge-state
```

---

## 开源许可

本项目基于 [MIT License](./LICENSE) 许可协议发布。
