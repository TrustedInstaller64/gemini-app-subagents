#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="$HOME/.gemini/config/plugins/gemini-app-subagents"
LOCAL_BIN="$HOME/.local/bin"
STATE_DIR="${GEMINI_SUBAGENT_STATE_DIR:-$HOME/.cache/gemini-app-subagents}"
DRY_RUN=0
PURGE_STATE=0

usage() {
  cat <<'EOF'
用法: bash uninstall.sh [OPTIONS]

卸载 gemini-app-subagents 本地安装目录与 ~/.local/bin 软链（不会删除您的项目文件）。

选项:
  --prefix <dir>   指定安装目录（默认 ~/.gemini/config/plugins/gemini-app-subagents）
  --purge-state    同时清理本地运行状态与日志缓存（默认 ~/.cache/gemini-app-subagents）
  --dry-run        仅预览将被删除的路径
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
    --purge-state) PURGE_STATE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

echo "=== 卸载 gemini-app-subagents ==="
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] 将移除软链: $LOCAL_BIN/gemini-subagent, $LOCAL_BIN/gemini-subagent-mcp"
  echo "[dry-run] 将移除安装目录: $TARGET_DIR"
  if [[ "$PURGE_STATE" -eq 1 ]]; then
    echo "[dry-run] 将清理状态目录: $STATE_DIR"
  fi
  exit 0
fi

rm -f "$LOCAL_BIN/gemini-subagent" "$LOCAL_BIN/gemini-subagent-mcp"
if [[ -d "$TARGET_DIR" ]]; then
  rm -rf "$TARGET_DIR"
  echo "✓ 已移除插件目录: $TARGET_DIR"
fi

if [[ "$PURGE_STATE" -eq 1 && -d "$STATE_DIR" ]]; then
  rm -rf "$STATE_DIR"
  echo "✓ 已清理状态缓存: $STATE_DIR"
fi

echo "✓ 卸载完成。如曾在 Gemini.app 中导入本地 MCP 或技能，可在 Gemini.app 设置中手动移除对应条目。"
