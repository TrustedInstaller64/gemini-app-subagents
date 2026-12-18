# 参与贡献 / Contributing

感谢关注 `gemini-app-subagents`！欢迎提交 Issue、讨论与 Pull Request。

## 核心设计红线（提交前请务必确认）

1. **严格遵守 Google 服务条款**：严禁引入任何网络抓包、Cookie / OAuth 令牌读取、未公开私有 RPC 调用或对外暴露模型反代端口的代码。
2. **零外部 Python 依赖**：核心 `lib/`、`bin/` 与 `tests/` 必须兼容 macOS 系统自带的 `/usr/bin/python3`（Python 3.9+）标准库。
3. **零污染 Antigravity 主会话**：仓库及安装目录严禁包含会注入 Antigravity 的 `mcp_config.json` 或 `rules/AGENTS.md`。
4. **隐私零硬编码**：严禁提交包含本机真实用户名、邮箱、本机编译二进制或本地绝对路径的生成文件。

## 本地开发与提交前全检

```bash
# 1. 原生 Swift 零警告编译（严格模式）
swiftc -O -warnings-as-errors -framework Cocoa -framework ApplicationServices \
  src/ax_subagent_helper.swift -o /tmp/gemini-ax-subagent-test && rm -f /tmp/gemini-ax-subagent-test

# 2. 在系统自带 Python 3.9+ 下运行全量单元测试
/usr/bin/python3 -m unittest discover -s tests -v

# 3. 检查 Shell 脚本语法（兼容 macOS Bash 3.2）与 dry-run
bash -n install.sh uninstall.sh scripts/setup.sh scripts/doctor.sh
bash install.sh --dry-run
bash uninstall.sh --dry-run

# 4. 执行开源发版隐私与 Schema 合规扫描
/usr/bin/python3 scripts/release_audit.py
```

提交 PR 时请确保上述 4 项检查全部通过，并在 PR 描述中附上变更动机与实测输出。
