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

is_dangerous_path() {
  local p="$1"
  local norm="${p%/}"
  [[ -z "$norm" ]] && return 0
  case "$norm" in
    "/"|"$HOME"|"/Users"|"/Applications"|"/System"|"/Library"|"/usr"|"/bin"|"/sbin"|"/etc"|"/var"|"/tmp"|"/private/tmp")
      return 0
      ;;
  esac
  return 1
}

if is_dangerous_path "$TARGET_DIR"; then
  echo "错误：拒绝卸载受保护或顶层目录: $TARGET_DIR" >&2
  exit 2
fi
if [[ "$PURGE_STATE" -eq 1 ]] && is_dangerous_path "$STATE_DIR"; then
  echo "错误：拒绝清理受保护或顶层状态目录: $STATE_DIR" >&2
  exit 2
fi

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
  TARGET_REAL="$(cd "$TARGET_DIR" && pwd -P)"
  if is_dangerous_path "$TARGET_REAL"; then
    echo "错误：规范化后的目标目录受保护，拒绝删除: $TARGET_REAL" >&2
    exit 2
  fi
  if [[ ! -f "$TARGET_REAL/plugin.json" ]] || ! grep -q '"name"[[:space:]]*:[[:space:]]*"gemini-app-subagents"' "$TARGET_REAL/plugin.json"; then
    echo "错误：目标目录不含有效的 gemini-app-subagents/plugin.json，拒绝删除: $TARGET_REAL" >&2
    exit 2
  fi
  rm -rf "$TARGET_REAL"
  echo "✓ 已移除插件目录: $TARGET_REAL"
fi

if [[ "$PURGE_STATE" -eq 1 && -d "$STATE_DIR" ]]; then
  STATE_REAL="$(cd "$STATE_DIR" && pwd -P)"
  if is_dangerous_path "$STATE_REAL"; then
    echo "错误：规范化后的状态目录受保护，拒绝清理: $STATE_REAL" >&2
    exit 2
  fi
  rm -rf "$STATE_REAL"
  echo "✓ 已清理状态缓存: $STATE_REAL"
fi

echo "✓ 卸载完成。如曾在 Gemini.app 中导入本地 MCP 或技能，可在 Gemini.app 设置中手动移除对应条目。"
