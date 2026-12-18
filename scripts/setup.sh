#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOCAL_BIN="$HOME/.local/bin"
BUNDLE_DIR="$PLUGIN_DIR/gemini-app-bundle"

DRY_RUN=0
SKIP_COMPILE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-compile) SKIP_COMPILE=1; shift ;;
    -h|--help)
      echo "用法: bash scripts/setup.sh [--dry-run] [--skip-compile]"
      exit 0
      ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

echo "=== Gemini App 自派生子代理引擎（gemini-app-subagents）本机构建与部署 ==="
echo "插件目录: $PLUGIN_DIR"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "错误：本插件仅支持 macOS（依赖原生 Gemini.app 与 AXUIElement）。" >&2
  exit 1
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] 将编译 $PLUGIN_DIR/src/ax_subagent_helper.swift -> $PLUGIN_DIR/bin/gemini-ax-subagent"
  echo "[dry-run] 将创建软链至 $LOCAL_BIN/gemini-subagent 与 $LOCAL_BIN/gemini-subagent-mcp"
  echo "[dry-run] 将生成 $BUNDLE_DIR/gemini-local-mcp.json 与 $BUNDLE_DIR/gemini-subagent-orchestrator.skill"
  exit 0
fi

mkdir -p "$LOCAL_BIN" "$BUNDLE_DIR"

if [[ "$SKIP_COMPILE" -eq 0 ]]; then
  echo "1/4 编译原生 Swift 后台控制器（-warnings-as-errors）..."
  swiftc -O -warnings-as-errors -framework Cocoa -framework ApplicationServices \
    "$PLUGIN_DIR/src/ax_subagent_helper.swift" \
    -o "$PLUGIN_DIR/bin/gemini-ax-subagent"
fi

if [[ -f "$PLUGIN_DIR/bin/gemini-ax-subagent" ]]; then
  chmod +x "$PLUGIN_DIR/bin/gemini-ax-subagent"
fi
chmod +x \
  "$PLUGIN_DIR/bin/gemini-subagent" \
  "$PLUGIN_DIR/bin/gemini-subagent-mcp" \
  "$PLUGIN_DIR/scripts/setup.sh" \
  "$PLUGIN_DIR/scripts/doctor.sh"

if [[ -f "$PLUGIN_DIR/install.sh" ]]; then chmod +x "$PLUGIN_DIR/install.sh"; fi
if [[ -f "$PLUGIN_DIR/uninstall.sh" ]]; then chmod +x "$PLUGIN_DIR/uninstall.sh"; fi

echo "2/4 创建 ~/.local/bin 快捷软链..."
ln -sf "$PLUGIN_DIR/bin/gemini-subagent" "$LOCAL_BIN/gemini-subagent"
ln -sf "$PLUGIN_DIR/bin/gemini-subagent-mcp" "$LOCAL_BIN/gemini-subagent-mcp"

echo "3/4 生成 Gemini.app Custom Local MCP 导入配置（优先锁定 macOS 系统 Python 防 venv 失效）..."
if [[ -x "/usr/bin/python3" ]]; then
  PY_BIN="/usr/bin/python3"
else
  PY_BIN="$(command -v python3)"
fi

"$PY_BIN" - "$PY_BIN" "$PLUGIN_DIR/bin/gemini-subagent-mcp" "$BUNDLE_DIR/gemini-local-mcp.json" <<'PY'
import json, sys
from pathlib import Path

py_bin, mcp_bin, out_path = sys.argv[1], sys.argv[2], Path(sys.argv[3])
cfg = {
    "mcpServers": {
        "gemini-subagents": {
            "command": py_bin,
            "args": [mcp_bin],
            "description": "Gemini.app 内部自派生多路子代理引擎（聊天模式 @gemini-subagents 与任务模式通用，100% 消耗 Gemini App 订阅额度）",
        }
    }
}
out_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

echo "4/4 打包 Gemini.app 专属技能归档（主文件夹根路径直接包含 SKILL.md）..."
"$PY_BIN" - "$BUNDLE_DIR" <<'PY'
import sys, zipfile
from pathlib import Path

bundle = Path(sys.argv[1])
src_dir = bundle / "gemini-subagent-orchestrator"
out_skill = bundle / "gemini-subagent-orchestrator.skill"
with zipfile.ZipFile(out_skill, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for f in sorted(src_dir.rglob("*")):
        if f.is_file():
            # 以 src_dir 为根打包，使压缩包主文件夹根路径直接为 SKILL.md，满足 Gemini.app 上传校验
            zf.write(f, f.relative_to(src_dir))
print(f"✓ 已生成技能包: {out_skill}")
PY

echo ""
echo "✅ 安装完成！请按以下两步将其挂载到 Gemini.app（本插件未向 Antigravity 注入任何 MCP 工具）："
echo "   1. 打开 Gemini.app → 设置 → 关联的应用 → 连接到 MCP 服务器 → 本地 MCP，依次填写："
echo "      - 名称: gemini-subagents"
echo "      - 说明: Gemini.app 内部自派生多路隔离上下文子代理引擎（聊天与任务模式通用，100% 消耗 Gemini App 订阅额度）"
echo "      - 命令: $PY_BIN $PLUGIN_DIR/bin/gemini-subagent-mcp"
echo "        （备选单文件路径: $PLUGIN_DIR/bin/gemini-subagent-mcp）"
echo "      - 勾选「授予完整文件访问权限」→ 点击「继续」（备用 JSON 参考已同步生成于 $BUNDLE_DIR/gemini-local-mcp.json）"
echo "   2. 打开 Gemini.app → 技能（Skills）→ 上传技能（拖放或选择文件/文件夹）："
echo "      选择主文件夹: $BUNDLE_DIR/gemini-subagent-orchestrator （内含 kebab-case 强制版 SKILL.md）"
echo "      或直接选择打包文件: $BUNDLE_DIR/gemini-subagent-orchestrator.skill"
echo "   3. （可选）为常用项目父目录预建 6 个任务复用槽位："
echo "      gemini-subagent prepare-pool --dir ~/你的项目父目录 --count 6"
