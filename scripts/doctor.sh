#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

PASS=0
WARN=0
FAIL=0

ok()   { echo "  ✅ [PASS] $*"; PASS=$((PASS + 1)); }
warn() { echo "  ⚠️  [WARN] $*"; WARN=$((WARN + 1)); }
fail() { echo "  ❌ [FAIL] $*"; FAIL=$((FAIL + 1)); }

echo "======================================================================"
echo "🩺 Gemini App 自派生子代理引擎（gemini-app-subagents）端到端体检"
echo "======================================================================"

ARCH="$(uname -m)"
if [[ "$(uname -s)" == "Darwin" && "$ARCH" == "arm64" ]]; then
  ok "平台校验通过: macOS $(sw_vers -productVersion) ($ARCH)"
else
  fail "平台不满足要求（需 macOS Apple Silicon arm64，当前: $(uname -s) $ARCH）"
fi

if [[ ! -e "$PLUGIN_DIR/mcp_config.json" && ! -e "$PLUGIN_DIR/rules/AGENTS.md" ]]; then
  ok "AGY 零污染护栏通过: 插件目录不含 mcp_config.json 与 rules/AGENTS.md"
else
  fail "检测到 mcp_config.json 或 rules/AGENTS.md，可能向 Antigravity 泄漏工具或上下文"
fi

AX_BIN="$PLUGIN_DIR/bin/gemini-ax-subagent"
if [[ -x "$AX_BIN" ]]; then
  AX_JSON="$("$AX_BIN" check || true)"
  if echo "$AX_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("app_installed") and d.get("ax_trusted") else 1)'; then
    ok "Swift AX 后台控制器就绪: $AX_JSON"
  else
    warn "Swift AX 控制器可执行，但环境未完全就绪: $AX_JSON"
  fi
else
  fail "缺少可执行 Swift 二进制: ${AX_BIN}（请运行 bash scripts/setup.sh）"
fi

MCP_CHECK="$(python3 - "$PLUGIN_DIR" <<'PY'
import json, os, subprocess, sys
from pathlib import Path

plugin_dir = Path(sys.argv[1])
sys.path.insert(0, str(plugin_dir))
from lib.schema_cleaner import validate_gemini_register_device_compat

mcp_bin = str(plugin_dir / "bin" / "gemini-subagent-mcp")
env = dict(os.environ)
env["GEMINI_SUBAGENT_DEPTH"] = "1"

proc = subprocess.Popen(
    [sys.executable, mcp_bin],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    env=env,
)
try:
    def rpc(req):
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    r1 = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "doctor", "version": "1.0"}}})
    r2 = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools = r2.get("result", {}).get("tools", [])
    schema_errs = validate_gemini_register_device_compat(tools)

    r3 = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spawn_subagent", "arguments": {"prompt": "hello"}}})
    call_body = json.loads(r3["result"]["content"][0]["text"])
    rec_blocked = (call_body.get("code") == "RECURSION_BLOCKED")

    out = {
        "ok": bool(r1.get("result")) and len(tools) == 5 and not schema_errs and rec_blocked,
        "tools_count": len(tools),
        "tools_bytes": len(json.dumps({"tools": tools}, ensure_ascii=False).encode("utf-8")),
        "schema_errors": schema_errs,
        "recursion_guard_verified": rec_blocked,
    }
    print(json.dumps(out, ensure_ascii=False))
finally:
    proc.terminate()
    proc.wait(timeout=5)
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()
PY
)"
if echo "$MCP_CHECK" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)'; then
  ok "MCP stdio 握手 + RegisterDevice Schema 校验 + 防套娃熔断全部通过: $MCP_CHECK"
else
  fail "MCP 自检未通过: $MCP_CHECK"
fi

if [[ -f "$PLUGIN_DIR/gemini-app-bundle/gemini-local-mcp.json" && -f "$PLUGIN_DIR/gemini-app-bundle/gemini-subagent-orchestrator.skill" ]]; then
  ok "Gemini.app 导入资产已就绪（gemini-local-mcp.json + .skill）"
else
  warn "尚未生成 Gemini.app 导入包，请运行 bash $PLUGIN_DIR/scripts/setup.sh"
fi

echo "----------------------------------------------------------------------"
echo "体检汇总: PASS=$PASS WARN=$WARN FAIL=$FAIL"
echo "======================================================================"
[[ "$FAIL" -eq 0 ]]
