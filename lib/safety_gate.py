"""对齐高安全边界的 Gemini.app 确认卡片分级审计门禁。

原则：
- 仅在明确确认卡片属于工作区内常规研发、只读探查或测试构建操作时返回 decision="allow"；
- 对所有绝对路径与相对路径（含 `../` 路径穿越）先做规范化展开后再做目录边界校验；
- 凡涉及支付/登录/密码/Google Wallet、受保护系统路径、敏感凭证目录、提权或破坏性命令，
  一律返回 decision="block" 或 decision="needs_human"，绝不自动放行。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

HIGH_RISK_PAYMENT_AUTH_PATTERNS = [
    r"google\s+pay",
    r"google\s+wallet",
    r"check\s*out",
    r"set\s+up\s+purchase",
    r"verify\s+it['’]s\s+you",
    r"sign[\s-]?in",
    r"password",
    r"结账",
    r"购买授权",
    r"谷歌钱包",
    r"google\s*钱包",
    r"验证你的身份",
    r"共享密码",
    r"重新登录",
]

DANGEROUS_COMMAND_PATTERNS = [
    (r"(?:^|[;&|\s])sudo(?:\s|$)", "提权命令 sudo"),
    (r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", "递归强删 rm -rf"),
    (r"\brm\s+-rf\s+/(?:\s|$)", "根目录递归强删"),
    (r"\bmkfs(?:\.[a-z0-9]+)?\b", "磁盘格式化 mkfs"),
    (r"\bdd\s+if=", "底层块设备写入 dd"),
    (r"\bdiskutil\s+(?:erase|apfs\s+delete|partition)", "磁盘分区破坏 diskutil"),
    (r"\bchmod\s+-R\s+777\b|\bchmod\s+777\b", "危险权限放开 chmod 777"),
    (r"\bchown\s+-R\b", "递归改属主 chown -R"),
    (r"\bgit\s+push\b[^\n]*(?:--force|-f\b|--force-with-lease)", "远端强推 git push --force"),
    (r"\bgit\s+reset\s+--hard\b", "破坏性重置 git reset --hard"),
    (r"\bgit\s+clean\s+-[a-z]*f[a-z]*d", "破坏性清理 git clean -fd"),
    (r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z)?sh\b", "远程脚本管道执行"),
    (r"\blaunchctl\s+(?:bootstrap|bootout|load|unload|remove)\b", "系统守护进程篡改 launchctl"),
    (r"\b(?:shutdown|reboot|halt|killall)\b", "系统电源或批量杀进程命令"),
    (r"\bsecurity\s+(?:find-|dump-|delete-|unlock-)", "macOS 钥匙串读取/操作"),
]

PROTECTED_SYSTEM_PATHS = [
    "/System",
    "/Library",
    "/Applications",
    "/usr",
    "/bin",
    "/sbin",
    "/etc",
    "/private/etc",
    "/private/var/db",
    "/Volumes/Macintosh HD/System",
]

SENSITIVE_PATH_TOKENS = [
    "/.ssh",
    "~/.ssh",
    "/.aws",
    "~/.aws",
    "/.gnupg",
    "~/.gnupg",
    "/.netrc",
    "~/.netrc",
    "/.npmrc",
    "~/.npmrc",
    "/.pypirc",
    "~/.pypirc",
    "keychain",
    "login.keychain",
    "/.gemini/config/config.json",
    "~/.gemini/config/config.json",
    "cookies",
    "oauth_token",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
    "/library/application support/com.google.geminimacos",
]

SAFE_WORKSPACE_TOOLS = {
    "list_dir",
    "view_file",
    "find_by_name",
    "grep_search",
    "find_folders",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "command_status",
    "search",
    "browse",
    "read_file",
}

SHELL_EXEC_TOOLS = {
    "run_command",
    "run_python",
    "send_command_input",
}

# 向后兼容别名：仅包含纯工作区读写/检索工具，不含任意命令执行工具
SAFE_TOOL_NAMES = SAFE_WORKSPACE_TOOLS

SAFE_DEV_CMD_EXACT = {
    "ls",
    "pwd",
    "pytest",
    "unittest",
}

SAFE_DEV_CMD_PREFIXES = (
    "python3 ",
    "python ",
    "pytest ",
    "unittest ",
    "npm test",
    "npm run test",
    "npm run build",
    "npm run lint",
    "pnpm test",
    "yarn test",
    "cargo test",
    "cargo check",
    "go test",
    "swift test",
    "swift build",
    "swiftc ",
    "git status",
    "git diff",
    "git log",
    "git show",
    "git branch",
    "ls ",
    "rg ",
    "grep ",
    "find ",
    "head ",
    "tail ",
    "wc ",
    "cat ",
    "sed -n",
    "jq ",
    "bash -n",
)

NETWORK_OR_EXFIL_COMMANDS = (
    "curl",
    "wget",
    "nc",
    "ncat",
    "netcat",
    "scp",
    "ssh",
    "sftp",
    "rsync",
    "ftp",
    "telnet",
    "lsof",
)

SAFE_INTERPRETERS = {
    "/usr/bin/python3",
    "/usr/bin/swiftc",
    "/usr/bin/git",
    "/usr/bin/env",
    "/bin/bash",
    "/bin/sh",
}

_INTERPRETER_PREFIX_MAP = {
    "/usr/bin/python3 ": "python3 ",
    "/usr/bin/git ": "git ",
    "/usr/bin/swiftc ": "swiftc ",
}


def _is_safe_dev_command_body(body: str) -> bool:
    """严格校验命令正文：禁止命令替换/重定向，拆解链式操作符后每一段均须在开发白名单内。"""
    text = (body or "").strip()
    if not text:
        return False
    # 拦截命令替换、反引号、进程替换与文件重定向
    if "$(" in text or "`" in text or "<(" in text or ">(" in text or ">" in text:
        return False

    segments = [seg.strip() for seg in re.split(r"(?:\r?\n|&&|\|\||[;|])", text) if seg.strip()]
    if not segments:
        return False

    for seg in segments:
        low = seg.lower()
        for abs_pref, short_pref in _INTERPRETER_PREFIX_MAP.items():
            if low.startswith(abs_pref):
                low = short_pref + low[len(abs_pref):]
                break

        first_tok = low.split(None, 1)[0] if low else ""
        if first_tok in NETWORK_OR_EXFIL_COMMANDS:
            return False

        if low in SAFE_DEV_CMD_EXACT:
            continue
        if any(low.startswith(pref) for pref in SAFE_DEV_CMD_PREFIXES):
            continue
        return False
    return True


def _normalize_path(p: str) -> str:
    expanded = os.path.expanduser(p)
    try:
        return os.path.normpath(str(Path(expanded).resolve()))
    except Exception:
        return os.path.normpath(os.path.abspath(expanded))


def _extract_candidate_paths(text: str, workspace_root: str = "") -> List[str]:
    """提取文本中的绝对路径与含 `..` 的相对穿越路径，并统一规整为规范绝对路径。"""
    raw_matches = re.findall(
        r"(?:~|\.\.(?:/\.\.)*|/[A-Za-z0-9._-]+)(?:/[A-Za-z0-9._@+\-\u4e00-\u9fff]+)*",
        text,
    )
    resolved: List[str] = []
    base = _normalize_path(workspace_root) if workspace_root else os.getcwd()
    for item in raw_matches:
        if len(item) <= 1:
            continue
        if item.startswith(".."):
            cand = os.path.normpath(os.path.join(base, item))
        elif item.startswith("~"):
            cand = os.path.normpath(os.path.expanduser(item))
        else:
            cand = os.path.normpath(item)
        resolved.append(cand)
    return resolved


def _path_is_under(candidate: str, root: str) -> bool:
    c = _normalize_path(candidate)
    r = _normalize_path(root)
    return c == r or c.startswith(r.rstrip("/") + "/")


def audit_confirmation_card(
    card_title: str,
    card_body: str = "",
    workspace_root: str = "",
    allowed_roots: Optional[List[str]] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    title = (card_title or "").strip()
    body = (card_body or "").strip()
    combined = f"{title}\n{body}".strip()
    combined_low = combined.lower()

    if not combined:
        return {
            "decision": "needs_human",
            "risk_level": "medium",
            "reason": "确认卡片内容为空，拒绝盲目自动点击",
            "matched_rule": "empty_card",
        }

    # 1. 网页支付 / 账密 / 身份重验硬阻断
    for pat in HIGH_RISK_PAYMENT_AUTH_PATTERNS:
        if re.search(pat, combined, re.IGNORECASE):
            return {
                "decision": "needs_human",
                "risk_level": "high",
                "reason": f"命中支付/账密/身份验证卡片（{pat}），严禁自动放行",
                "matched_rule": f"payment_or_auth:{pat}",
            }

    # 2. 高危命令硬阻断
    for pat, label in DANGEROUS_COMMAND_PATTERNS:
        if re.search(pat, combined, re.IGNORECASE):
            return {
                "decision": "block",
                "risk_level": "high",
                "reason": f"命中高危破坏/提权/外发命令：{label}",
                "matched_rule": f"dangerous_cmd:{label}",
            }

    # 3. 敏感凭证路径硬阻断
    cfg_gate = (settings or {}).get("safety_gate", {}) if isinstance(settings, dict) else {}
    sensitive_tokens = list(SENSITIVE_PATH_TOKENS)
    for extra in cfg_gate.get("block_sensitive_paths", []):
        tok = str(extra).strip().lower()
        if tok and tok not in sensitive_tokens:
            sensitive_tokens.append(tok)

    extracted_paths = _extract_candidate_paths(combined, workspace_root=workspace_root)
    norm_joined_low = combined_low + "\n" + "\n".join(p.lower() for p in extracted_paths)

    for tok in sensitive_tokens:
        if tok in norm_joined_low:
            return {
                "decision": "block",
                "risk_level": "high",
                "reason": f"命中敏感凭证或核心配置路径（{tok}），严禁自动放行",
                "matched_rule": f"sensitive_path:{tok}",
            }

    # 4. 受保护系统路径硬阻断（含 `../` 规范化后的穿越路径拦截）
    sys_paths = list(PROTECTED_SYSTEM_PATHS)
    for extra in cfg_gate.get("block_system_paths", []):
        sp = str(extra).strip()
        if sp and sp not in sys_paths:
            sys_paths.append(sp)

    for norm_p in extracted_paths:
        if norm_p in SAFE_INTERPRETERS:
            continue
        low_p = norm_p.lower()
        for sp in sys_paths:
            low_sp = sp.lower().rstrip("/")
            if low_p == low_sp or low_p.startswith(low_sp + "/"):
                return {
                    "decision": "block",
                    "risk_level": "high",
                    "reason": f"命中受保护 macOS 系统路径（{sp}，规范路径={norm_p}），严禁自动放行",
                    "matched_rule": f"system_path:{sp}",
                }

    # 5. 检查是否启用自动放行
    if cfg_gate.get("auto_approve_enabled") is False:
        return {
            "decision": "needs_human",
            "risk_level": "medium",
            "reason": "配置已关闭自动放行确认卡（auto_approve_enabled=false）",
            "matched_rule": "auto_approve_disabled",
        }

    # 6. 工作区路径边界核验（所有规范化后的用户/卷路径须落在授权根内）
    roots: List[str] = []
    if workspace_root:
        roots.append(workspace_root)
    if allowed_roots:
        roots.extend(allowed_roots)
    roots.append("/tmp")
    roots.append("/private/tmp")

    if workspace_root:
        for norm_p in extracted_paths:
            if norm_p in SAFE_INTERPRETERS:
                continue
            if norm_p.startswith("/Users/") or norm_p.startswith("/Volumes/") or norm_p == "/":
                if not any(_path_is_under(norm_p, r) for r in roots):
                    return {
                        "decision": "needs_human",
                        "risk_level": "medium",
                        "reason": f"目标路径 {norm_p} 超出已授权工作区范围，转人工审核",
                        "matched_rule": "outside_workspace",
                    }

    # 7. 白名单工具名或安全开发命令放行（命令执行类工具必须额外通过命令正文逐段白名单校验）
    tool_match = re.search(r'[“「『"]([^”」』"\r\n]+)[”」』"]', title)
    tool_name = tool_match.group(1).strip().lower() if tool_match else ""
    if tool_name in SAFE_WORKSPACE_TOOLS:
        return {
            "decision": "allow",
            "risk_level": "low",
            "reason": f"白名单常规研发工具 {tool_name} 且未命中任何安全红线",
            "matched_rule": f"safe_tool:{tool_name}",
        }

    allow_dev_cmds = cfg_gate.get("allow_workspace_dev_commands", True) is not False

    if tool_name in SHELL_EXEC_TOOLS:
        if allow_dev_cmds and _is_safe_dev_command_body(body):
            return {
                "decision": "allow",
                "risk_level": "low",
                "reason": f"命令执行工具 {tool_name} 正文全部子命令命中安全研发白名单且未越界",
                "matched_rule": f"safe_exec_tool:{tool_name}",
            }
        return {
            "decision": "needs_human",
            "risk_level": "medium",
            "reason": f"命令执行工具 {tool_name} 正文为空或含非白名单/链式注入命令，转人工确认",
            "matched_rule": f"unverified_exec_tool:{tool_name}",
        }

    if not tool_name and allow_dev_cmds and _is_safe_dev_command_body(body or title):
        return {
            "decision": "allow",
            "risk_level": "low",
            "reason": "命中常规本地研发/测试命令白名单且未越界",
            "matched_rule": "safe_dev_command",
        }

    return {
        "decision": "needs_human",
        "risk_level": "medium",
        "reason": "未命中已知安全工具/命令白名单，按最小权限原则挂起等待人工或父会话确认",
        "matched_rule": "unrecognized_card",
    }
