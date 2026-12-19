# 参与贡献（Contributing）

感谢关注 `gemini-app-subagents`。本文件规定了面向本项目的贡献边界、本地验证流程以及代码提交规范。

## 1. 设计边界与合规要求

在提交 Issue 或 Pull Request 之前，贡献者 MUST 确认变更符合以下四项核心边界：

1. **遵守 Google 服务条款**：代码 MUST NOT 引入网络流量抓包、Google 账号 Cookie 或 OAuth 令牌读取、未公开私有 RPC 调用，或者任何对外暴露的 TCP 与 HTTP 模型反代端口。所有模型推理均由本机官方 `/Applications/Gemini.app` 客户端执行。
2. **零外部 Python 依赖**：核心模块 `lib/`、可执行入口 `bin/`、审计脚本 `scripts/release_audit.py` 以及测试套件 `tests/` MUST 兼容 macOS 系统内置的 `/usr/bin/python3`（Python 3.9+）标准库，不得引入第三方 PyPI 依赖包。
3. **保持 Antigravity 主会话隔离**：仓库源码与安装目录 MUST NOT 包含会向 Antigravity 主会话注入工具或上下文规则的 `mcp_config.json` 或 `rules/AGENTS.md`。
4. **禁止硬编码隐私信息与构建产物**：贡献者 MUST NOT 提交本机编译的二进制文件（`bin/gemini-ax-subagent`）、动态生成的导入资产（`gemini-app-bundle/gemini-local-mcp.json`、`gemini-app-bundle/*.skill`）、真实本机用户名路径（仅允许使用 `~`、`$HOME` 或 `/Users/YOUR_USERNAME` 占位路径）、个人真实邮箱（仅允许 `example.com` 或 `users.noreply.github.com` 域名）或任何密钥凭据。

## 2. 本地验证流程（与 CI 保持一致）

所有 Pull Request 在合并前均会在 GitHub Actions `macos-15` 环境中执行 `.github/workflows/ci.yml` 定义的自动化检查。贡献者在本地提交前应当完整运行以下四项验证：

```bash
# 1. 原生 Swift 零警告编译与零 GUI 算法自测
swiftc -O -warnings-as-errors \
  -framework Cocoa \
  -framework ApplicationServices \
  src/ax_subagent_helper.swift \
  -o /tmp/gemini-ax-subagent-ci
/tmp/gemini-ax-subagent-ci --version | grep -q '"version":"1.2.0"'
/tmp/gemini-ax-subagent-ci --help | grep -q 'run-deep-research'
/tmp/gemini-ax-subagent-ci --help | grep -q 'run-canvas'
/tmp/gemini-ax-subagent-ci test-model-match --actual "Carbon 高" --target "Carbon" | grep -q '"model_matched":false'
/tmp/gemini-ax-subagent-ci test-model-match --actual "Carbon 高" --target "Carbon High" | grep -q '"model_matched":true'
/tmp/gemini-ax-subagent-ci test-model-match --actual "Carbon 高" --target "Carbon" --task-mode | grep -q '"model_matched":true'
/tmp/gemini-ax-subagent-ci test-model-match --actual "Neon 高" --target "Neon" | grep -q '"model_matched":false'
/tmp/gemini-ax-subagent-ci test-model-match --actual "Neon 高" --target "Neon High" | grep -q '"model_matched":true'
/tmp/gemini-ax-subagent-ci test-model-match --actual "碳 高" --target "Carbon High" | grep -q '"model_matched":true'
/tmp/gemini-ax-subagent-ci test-model-match --actual "氖 高" --target "Neon" | grep -q '"model_matched":false'
/tmp/gemini-ax-subagent-ci test-model-match --actual "氢" --target "Hydrogen" | grep -q '"model_matched":true'
/tmp/gemini-ax-subagent-ci test-model-match --actual "氦" --target "Helium" | grep -q '"model_matched":true'
rm -f /tmp/gemini-ax-subagent-ci

# 2. 在 macOS 系统内置 Python 3.9+ 下运行全部单元测试
/usr/bin/python3 --version
/usr/bin/python3 -m unittest discover -s tests -v

# 3. 校验 Shell 脚本语法（兼容 macOS Bash 3.2）与 --dry-run 路径安全边界
bash -n install.sh uninstall.sh scripts/setup.sh scripts/doctor.sh
bash install.sh --dry-run
bash uninstall.sh --dry-run
! bash install.sh --prefix "$HOME" --dry-run
! bash install.sh --prefix "$HOME/.gemini/config/plugins" --dry-run
! bash uninstall.sh --prefix "$HOME" --dry-run
! bash uninstall.sh --prefix / --dry-run

# 4. 执行开源发布隐私、二进制与 MCP Schema 合规审计
/usr/bin/python3 scripts/release_audit.py
```

## 3. 提交规范与兼容性说明

- **提交作者与隐私保护**：贡献者应当将仓库本地的 `git config user.email` 配置为 GitHub 提供的隐私保护地址（例如 `<id>+<username>@users.noreply.github.com`），避免在提交记录、注释或签名元数据中暴露个人真实邮箱；无特殊需求时建议使用 `--no-gpg-sign` 生成不携带个人隐私邮箱公钥信息的干净提交。
- **Shell 与 Git 对象格式兼容性**：修改 Shell 脚本时应当避免使用 Bash 4.0 及以上版本的特性，并确保在 `set -u` 模式下正确书写 `${VAR}` 变量边界。涉及 Git 仓库交互的代码应当同时兼容 SHA-1（40 位十六进制）与 SHA-256（64 位十六进制）对象格式。
- **Pull Request 描述**：提交 PR 时请确认上述 4 项验证均已通过，并在 PR 描述中说明变更背景、影响范围与本地测试输出。
