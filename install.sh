#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="$HOME/.gemini/config/plugins/gemini-app-subagents"
DRY_RUN=0
SKIP_DOCTOR=0

usage() {
  cat <<'EOF'
用法: bash install.sh [OPTIONS]

将 gemini-app-subagents 安装至本地插件目录（默认 ~/.gemini/config/plugins/gemini-app-subagents），
在本机编译原生 Swift 辅助功能控制器（零 Gatekeeper 拦截），创建 ~/.local/bin 快捷命令，
并生成供 Gemini.app 导入的本地 MCP JSON 配置与 .skill 技能包。

选项:
  --prefix <dir>   自定义安装目标目录（默认 ~/.gemini/config/plugins/gemini-app-subagents）
  --dry-run        仅打印将执行的操作，不修改任何文件
  --skip-doctor    安装完成后跳过自动体检
  -h, --help       显示帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      if [[ $# -lt 2 ]]; then echo "错误：--prefix 需要指定路径" >&2; exit 2; fi
      TARGET_DIR="$2"
      shift 2
      ;;
    --dry-run) DRY_RUN=1; shift ;;
    --skip-doctor) SKIP_DOCTOR=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "错误：gemini-app-subagents 仅支持 macOS（依赖原生 Gemini.app 与 AXUIElement）。" >&2
  exit 1
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] 源仓库: $REPO_DIR"
  echo "[dry-run] 目标目录: $TARGET_DIR"
  echo "[dry-run] 将同步插件核心源码并调用 scripts/setup.sh 编译与生成导入资产"
  exit 0
fi

mkdir -p "$TARGET_DIR"
REPO_REAL="$(cd "$REPO_DIR" && pwd -P)"
TARGET_REAL="$(cd "$TARGET_DIR" && pwd -P)"

if [[ "$REPO_REAL" != "$TARGET_REAL" ]]; then
  echo "📦 正在同步源码至 $TARGET_REAL ..."
  rsync -a --delete \
    --exclude '.git' \
    --exclude '.github' \
    --exclude 'bin/gemini-ax-subagent' \
    --exclude 'gemini-app-bundle/gemini-local-mcp.json' \
    --exclude 'gemini-app-bundle/*.skill' \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    --exclude '.DS_Store' \
    "$REPO_REAL/" "$TARGET_REAL/"
fi

bash "$TARGET_REAL/scripts/setup.sh"

if [[ "$SKIP_DOCTOR" -eq 0 ]]; then
  bash "$TARGET_REAL/scripts/doctor.sh" || true
fi
