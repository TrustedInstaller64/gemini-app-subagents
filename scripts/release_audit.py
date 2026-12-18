#!/usr/bin/env python3
"""开源发版前自动化隐私、路径、二进制产物与 MCP Schema 门禁审计脚本。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from lib.schema_cleaner import validate_gemini_register_device_compat  # noqa: E402

FORBIDDEN_FILES = {
    "bin/gemini-ax-subagent",
    "gemini-app-bundle/gemini-local-mcp.json",
    "mcp_config.json",
    "rules/AGENTS.md",
}

ALLOWED_PLACEHOLDER_USER_PATHS = {
    "/Users/YOUR_USERNAME",
    "/Users/demo",
    "/Users/me",
    "/Users/alice",
    "/Users/bob",
}

SECRET_PATTERNS: List[Tuple[str, str]] = [
    (r"AIza[0-9A-Za-z\-_]{35}", "Google API Key"),
    (r"ghp_[0-9A-Za-z]{36}", "GitHub Personal Access Token"),
    (r"sk-[0-9A-Za-z]{20,}", "Secret API Key (sk-*)"),
    (r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", "Private Key Material"),
]

# 允许的示例邮箱域名
ALLOWED_EMAIL_DOMAINS = {"example.com", "users.noreply.github.com"}


def _iter_repo_files() -> List[Path]:
    """枚举待发布文件（若在 git 仓库中则结合 git ls-files 尊重 .gitignore）。"""
    if (REPO_ROOT / ".git").exists():
        cp = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(REPO_ROOT),
            text=True,
            capture_output=True,
            check=True,
        )
        return sorted(REPO_ROOT / ln for ln in cp.stdout.splitlines() if ln.strip() and (REPO_ROOT / ln).is_file())

    out: List[Path] = []
    skip_dirs = {".git", "__pycache__", ".pytest_cache", ".gemini-subagents"}
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in files:
            if fname.endswith((".pyc", ".skill", ".bak", ".tmp", ".log")) or fname == ".DS_Store":
                continue
            p = Path(root) / fname
            rel = str(p.relative_to(REPO_ROOT))
            if rel in ("bin/gemini-ax-subagent", "gemini-app-bundle/gemini-local-mcp.json"):
                continue
            out.append(p)
    return sorted(out)


def main() -> int:
    errors: List[str] = []
    files = _iter_repo_files()

    for f in files:
        rel = str(f.relative_to(REPO_ROOT))
        if rel in FORBIDDEN_FILES or rel.endswith(".skill"):
            errors.append(f"[禁止提交本机产物] {rel}")
            continue

        raw = f.read_bytes()
        # 检查是否意外混入可执行 Mach-O / ELF 二进制
        if raw[:4] in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\x7fELF"):
            errors.append(f"[禁止提交二进制文件] {rel}")
            continue

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"[非 UTF-8 文件] {rel}")
            continue

        # 1. 硬编码本机真实 /Users/<name> 路径检测
        for m in re.finditer(r"/Users/([A-Za-z0-9._-]+)", text):
            full_prefix = f"/Users/{m.group(1)}"
            if full_prefix not in ALLOWED_PLACEHOLDER_USER_PATHS:
                errors.append(f"[疑似硬编码本机用户路径] {rel}: {full_prefix}")

        # 2. 个人邮箱泄露检测（排除 example.com、noreply 及 Git SSH 远程地址）
        for m in re.finditer(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})", text):
            full_match = m.group(0)
            domain = m.group(1).lower()
            if full_match.lower().startswith("git@") and m.end() < len(text) and text[m.end()] == ":":
                continue
            if domain not in ALLOWED_EMAIL_DOMAINS:
                errors.append(f"[疑似个人邮箱泄露] {rel}: {full_match}")

        # 3. 密钥/私钥特征检测
        for pat, label in SECRET_PATTERNS:
            if re.search(pat, text):
                errors.append(f"[疑似敏感密钥] {rel}: 命中 {label}")

    # 4. 校验 plugin.json 合法性（只允许标准顶层字段）
    pj_path = REPO_ROOT / "plugin.json"
    allowed_pj_keys = {
        "name",
        "displayName",
        "version",
        "description",
        "logo",
        "suggestedPrompts",
        "author",
        "homepage",
        "repository",
        "disabled",
    }
    pj = json.loads(pj_path.read_text(encoding="utf-8"))
    extra_keys = set(pj.keys()) - allowed_pj_keys
    if extra_keys:
        errors.append(f"[plugin.json 非标准字段] {sorted(extra_keys)}")

    # 5. 校验 MCP tools/list 对 Gemini.app RegisterDevice 100% 兼容
    mcp_path = REPO_ROOT / "bin" / "gemini-subagent-mcp"
    proc = subprocess.Popen(
        [sys.executable, str(mcp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        tools = resp.get("result", {}).get("tools", [])
        schema_errs = validate_gemini_register_device_compat(tools)
        for se in schema_errs:
            errors.append(f"[MCP Schema 违规] {se}")
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()

    summary = {
        "ok": len(errors) == 0,
        "scanned_files": len(files),
        "error_count": len(errors),
        "errors": errors,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
