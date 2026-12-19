# Security Policy

## 1. 安全设计边界

`gemini-app-subagents` 定位为单用户本机桌面辅助工具，在系统架构上实施以下四项默认安全边界：

1. **零凭据读取与零网络拦截**：本工具不读取、不存储、也不传输任何 Google 账号 Cookie、OAuth 令牌、macOS Keychain 凭据或网络通信数据。所有模型推理请求均由本机官方 `/Applications/Gemini.app`（`com.google.GeminiMacOS`）自身完成。
2. **仅本地 `stdio` MCP 与 CLI（零端口监听）**：`bin/gemini-subagent-mcp` 仅通过标准输入输出（`stdio`）提供 JSON-RPC 2.0 服务，`bin/gemini-subagent` 仅作为本机命令行工具运行。两者不监听任何 TCP、UDP 或 HTTP 端口，也不提供任何网络代理或反向代理功能。
3. **分级确认卡审计门禁（`lib/safety_gate.py` 与 `config/settings.json`）**：
   - **路径规范化与目录边界校验**：`audit_confirmation_card` 在比对目录边界之前，通过 `_extract_candidate_paths` 与 `_normalize_path` 对波浪号路径（`~`）、符号链接、相对路径穿越（`..`）、引号包裹路径、键值对参数（`key=path`）、`@path` 参数以及 POSIX 短选项粘连路径执行规范化展开；除显式授权的 `workspace_root` 与 `allowed_roots` 外，门禁不会隐式放行全局公共 `/tmp` 或其他未授权目录。
   - **确认卡 SHA-256 摘要校验**：`compute_card_fingerprint` 会对确认卡标题与正文计算 SHA-256 摘要；在原生控制器 `inspectConfirmationCard` 执行点击前，卡片必须同时满足正文未被截断（上限为 `16,384` 字符）、`--expected-card-sha256` 与实时卡片摘要一致以及工具名称校验通过三项条件，否则控制器拒绝自动放行。
   - **受保护系统路径阻断（`block_system_paths`）**：除安全解释器白名单（`/usr/bin/python3`、`/usr/bin/swiftc`、`/usr/bin/git`、`/usr/bin/env`、`/bin/bash`、`/bin/sh`）的可执行程序自身外，凡命中 `config/settings.json` 中配置的 `/System`、`/Library`、`/Applications`、`/usr`、`/bin`、`/sbin`、`/etc`、`/private/etc`（以及 `lib/safety_gate.py` 内置的 `/private/var/db`、`/Volumes/Macintosh HD/System`）的操作，门禁一律返回 `decision="block"`。
   - **敏感凭据路径阻断（`block_sensitive_paths`）**：凡命中 `config/settings.json` 中配置的 `.ssh`、`.aws`、`.gnupg`、`.netrc`、`.npmrc`、`.pypirc`、`Keychain`、`.gemini/config/config.json`、`Cookies`、`oauth`、`credentials`（以及 `lib/safety_gate.py` 内置的私钥文件 `id_rsa`、`id_ed25519`、钥匙串文件 `login.keychain` 与客户端数据目录 `/Library/Application Support/com.google.GeminiMacOS`）的操作，门禁一律返回 `decision="block"`。
   - **高危命令与支付登录卡片拦截**：凡命中 `DANGEROUS_COMMAND_PATTERNS`（包括 `sudo`、`rm -rf`、`mkfs`、`dd if=`、`diskutil` 分区或擦除、`chmod 777`、`chown -R`、`git push --force`、`git reset --hard`、`git clean -fd`、`curl` 或 `wget` 管道执行脚本、`launchctl` 修改、`shutdown`、`reboot`、`halt`、`killall` 与 `security` 钥匙串操作）的操作，门禁一律返回 `decision="block"`；命令执行卡片还须逐段通过 `_is_safe_dev_command_body` 白名单校验，拒绝命令替换（`$(...)`）、环境变量展开（`$VAR` 与 `${VAR}`）、输出重定向、后台连接符 `&`、`python -c`、`rg --pre`、`find -exec`、`-delete`、`sed -i` 与网络外发命令。凡命中 `HIGH_RISK_PAYMENT_AUTH_PATTERNS`（包括 `google pay`、`google wallet`、`check out`、`set up purchase`、`verify it's you`、`sign-in`、`password`、结账、购买授权、谷歌钱包、验证你的身份、共享密码、重新登录）以及空卡片、截断卡片、只读模式下的写入请求或未识别卡片，门禁一律返回 `decision="needs_human"` 并挂起任务等待人工决策。
   - **运行标识符校验**：`validate_safe_identifier` 限制 `run_id` 与 `agent_id` 仅可包含 `[A-Za-z0-9._-]` 字符（长度为 `1` 至 `64` 字符），拒绝包含 `..`、`/` 或 `\` 的输入。
4. **单层派生深度限制（`max_depth = 1`）**：`check_recursion_guard` 在提示词前缀标记（`[GEMINI-SUBAGENT-LEAF`）与环境变量（`GEMINI_SUBAGENT_DEPTH`）两个层级将最大派生深度限制为 `1`。如果检测到叶子节点标记或当前深度已达到上限，编排器将直接拒绝派发并返回 `code="RECURSION_BLOCKED"`，从而防止提示词注入触发多级递归派生。

## 2. 安全漏洞上报流程

如果您在本项目中发现安全门禁绕过、路径穿越、命令注入或权限边界缺陷，请按照以下流程私密上报：

1. 请勿在公开 Issue 或公开 Pull Request 中直接披露可复现的攻击载荷。
2. 请通过 GitHub 仓库的 **Security -> Advisories -> Report a vulnerability** 私密通道提交漏洞报告，并附上受影响版本、最小复现步骤与修复建议。
3. 项目维护者将在收到报告后尽快完成复现核实，并在确认问题后协调发布修复补丁与安全公告。
