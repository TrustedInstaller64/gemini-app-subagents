# Security Policy

## 设计安全边界

`gemini-app-subagents` 严格定位为**单用户本机桌面辅助工具**，内置以下默认安全边界：

1. **零凭据接触**：本工具绝不读取、存储或传输任何 Google 账号 Cookie、OAuth Token、macOS Keychain 凭据或网络流量。所有模型推理均由本机官方正版 `/Applications/Gemini.app` 自身完成。
2. **零公网暴露**：仅提供标准 `stdio` MCP 协议与本机 CLI，不监听任何 TCP/HTTP 端口，绝不提供任何形式的 API 反代能力。
3. **分级确认门禁（`lib/safety_gate.py`）**：
   - 默认仅对已授权工作区内的常规文件读写、检索与测试构建确认卡自动放行；
   - 遇到受保护 macOS 系统目录（`/System`, `/Library`, `/Applications`, `/usr`, `/bin`, `/sbin`, `/etc`）、路径穿越（`..`）、敏感凭证文件（`~/.ssh`, `~/.aws`, `~/.gnupg`, `.netrc`, `.npmrc`, `.pypirc`, `config.json`, `Cookies`, `Keychain`）、高危命令（`rm -rf`, `sudo`, `git push --force`, `curl | bash` 等）以及任何网页支付/登录/Google Wallet 卡片时，一律拒绝自动点击并挂起上报。
4. **防无限递归（`max_depth=1`）**：默认在 Prompt 标记与环境变量双层硬拦截孙代理递归派生，防止提示词注入诱发额度耗尽。

## 报告安全漏洞

如果您发现安全门禁绕过、路径穿越、命令注入或权限边界缺陷：

- 请勿在公开 Issue 中直接披露可复现的攻击载荷；
- 请通过 GitHub 仓库的 **Security → Advisories → Report a vulnerability** 私密通道提交复现步骤、受影响版本与修复建议；
- 维护者将在收到报告后尽快核实并发布补丁。
