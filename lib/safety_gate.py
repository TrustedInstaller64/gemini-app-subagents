"""对齐高安全边界的 Gemini.app 确认卡片分级审计门禁。

原则：
- 仅在明确确认卡片属于工作区内常规研发、只读探查或测试构建操作时返回 decision="allow"；
- 对所有绝对路径与相对路径（含 `../` 路径穿越）先做规范化展开后再做目录边界校验；
- 凡涉及支付/登录/密码/Google Wallet、受保护系统路径、敏感凭证目录、提权或破坏性命令，
  一律返回 decision="block" 或 decision="needs_human"，绝不自动放行。
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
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

READ_WORKSPACE_TOOLS = {
    "list_dir",
    "view_file",
    "find_by_name",
    "grep_search",
    "find_folders",
    "command_status",
    "search",
    "browse",
    "read_file",
}

WRITE_WORKSPACE_TOOLS = {
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

PATH_SENSITIVE_TOOLS = {
    "list_dir",
    "view_file",
    "find_by_name",
    "grep_search",
    "find_folders",
    "read_file",
} | WRITE_WORKSPACE_TOOLS

SAFE_WORKSPACE_TOOLS = READ_WORKSPACE_TOOLS | WRITE_WORKSPACE_TOOLS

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

_INTERPRETER_BIN_MAP = {
    "/usr/bin/python3": "python3",
    "/usr/bin/python": "python",
    "/usr/bin/git": "git",
    "/usr/bin/swiftc": "swiftc",
    "/bin/bash": "bash",
}

_SAFE_PYTHON_MODULES = {"unittest", "pytest", "py_compile", "json.tool"}
_FIND_DANGEROUS_FLAGS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
_GIT_READONLY_SUBCMDS = {"status", "diff", "log", "show", "branch", "rev-parse"}
_GIT_BRANCH_MUTATE_FLAGS = {"-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move", "--copy"}
_SAFE_READONLY_CMDS = {"ls", "pwd", "pytest", "unittest", "grep", "head", "tail", "wc", "cat", "jq"}
_RG_EXEC_FLAGS = {"--pre", "--pre-glob"}


def compute_card_fingerprint(card_title: str, card_body: str = "") -> str:
    """计算确认卡标题与正文的稳定 SHA-256 指纹，用于点击前防 TOCTOU 复核。"""
    payload = f"{(card_title or '').strip()}\n---\n{(card_body or '').strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_safe_single_command(seg: str) -> bool:
    try:
        tokens = shlex.split(seg)
    except ValueError:
        return False
    if not tokens:
        return False

    cmd_raw = tokens[0]
    cmd = _INTERPRETER_BIN_MAP.get(cmd_raw, cmd_raw).lower()
    args = tokens[1:]

    if cmd in NETWORK_OR_EXFIL_COMMANDS:
        return False

    if cmd in _SAFE_READONLY_CMDS:
        return True

    if cmd == "rg":
        # 严格禁止 ripgrep --pre / --pre-glob 外部预处理器命令执行
        return not any(
            a in _RG_EXEC_FLAGS or a.startswith("--pre=") or a.startswith("--pre-glob=")
            for a in args
        )

    if cmd in ("python", "python3"):
        if not args:
            return False
        if args[0] in ("--version", "-V"):
            return True
        # 严格禁止 -c / - / --command 等任意内联代码执行
        for a in args:
            if a in ("-c", "-", "--command") or a.startswith("-c"):
                return False
        if args[0] == "-m":
            return len(args) >= 2 and args[1] in _SAFE_PYTHON_MODULES
        # 允许运行本地 .py 脚本文件（不含危险选项）
        return args[0].endswith(".py") and not args[0].startswith("-")

    if cmd == "find":
        return not any(a.lower() in _FIND_DANGEROUS_FLAGS for a in args)

    if cmd == "git":
        if not args:
            return False
        sub = args[0].lower()
        if sub not in _GIT_READONLY_SUBCMDS:
            return False
        if sub == "branch" and any(a in _GIT_BRANCH_MUTATE_FLAGS for a in args[1:]):
            return False
        return True

    if cmd in ("npm", "pnpm", "yarn"):
        if not args:
            return False
        if args[0] == "test":
            return True
        if args[0] == "run" and len(args) >= 2 and args[1] in ("test", "build", "lint"):
            return True
        return False

    if cmd == "cargo":
        return bool(args) and args[0] in ("test", "check", "build")

    if cmd == "go":
        return bool(args) and args[0] in ("test", "vet", "build")

    if cmd == "swift":
        return bool(args) and args[0] in ("test", "build")

    if cmd == "swiftc":
        return bool(args)

    if cmd == "sed":
        # 仅允许 -n 只读打印，严禁 -i 原地覆写
        return "-n" in args and not any(a == "-i" or a.startswith("-i") for a in args)

    if cmd == "bash":
        # 严格仅允许 `bash -n <script>...`，禁止 +n / -c / +o 等额外标志绕过 noexec
        return len(args) >= 2 and args[0] == "-n" and all(not a.startswith(("-", "+")) for a in args[1:])

    return False


def _is_safe_dev_command_body(body: str, card_title: str = "") -> bool:
    """严格校验命令正文：禁止单 & / 命令替换 / 重定向，拆解链式操作符并用 shlex 校验每一段。"""
    raw_lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    title_clean = (card_title or "").strip()
    if title_clean and raw_lines and raw_lines[0] == title_clean:
        raw_lines = raw_lines[1:]
    text = "\n".join(raw_lines).strip()
    if not text:
        return False

    # 拦截命令替换、环境变量展开（$HOME / ${HOME} / $VAR）、反引号、进程替换、输入输出重定向及单个后台符 &
    if re.search(r"\$(?:\(|[A-Za-z_{])", text):
        return False
    if "`" in text or "<(" in text or ">(" in text or ">" in text or "<" in text:
        return False
    if re.search(r"(?<!&)&(?!&)", text):
        return False

    segments = [seg.strip() for seg in re.split(r"(?:\r?\n|&&|\|\||[;|])", text) if seg.strip()]
    if not segments:
        return False

    return all(_is_safe_single_command(seg) for seg in segments)


def _normalize_path(p: str) -> str:
    expanded = os.path.expanduser(p)
    try:
        return os.path.normpath(str(Path(expanded).resolve()))
    except Exception:
        return os.path.normpath(os.path.abspath(expanded))


def _extract_candidate_paths(
    text: str,
    workspace_root: str = "",
    known_roots: Optional[List[str]] = None,
) -> List[str]:
    """提取文本中的绝对路径、波浪号路径、引号路径、含空格授权根路径及完整相对穿越路径。"""
    resolved: List[str] = []
    seen = set()
    base = _normalize_path(workspace_root) if workspace_root else os.getcwd()

    def _add(cand: str) -> None:
        norm = os.path.normpath(cand)
        if norm not in seen:
            seen.add(norm)
            resolved.append(norm)

    # 1. 先捕获含空格的已知授权根目录下的完整路径，并从残留文本中剥离避免被空格截断误判
    residual = text
    candidate_roots: List[str] = []
    if workspace_root:
        candidate_roots.append(os.path.expanduser(workspace_root).rstrip("/"))
    for kr in known_roots or []:
        if kr:
            candidate_roots.append(os.path.expanduser(kr).rstrip("/"))
    # 优先匹配更长根目录，增加结束边界断言防止兄弟目录（如 project-secret/）被误剥离前缀
    for root_raw in sorted(set(candidate_roots), key=len, reverse=True):
        if " " not in root_raw:
            continue
        pat = re.escape(root_raw) + r'(?:/[^\s"\'`<>|;&,\r\n]*)?(?=[\s"\'`<>|;&,\r\n]|$)'
        for m in re.finditer(pat, residual):
            _add(m.group(0))
        residual = re.sub(pat, " ", residual)

    # 2. 提取带引号的路径参数（兼容含空格路径以及单字符 "/"、"~"）
    for qm in re.finditer(r'["\']((?:/|~|\.\.?/)[^"\'\r\n]*)["\']', residual):
        item = qm.group(1).strip()
        if item.startswith("~"):
            _add(os.path.expanduser(item))
        elif item.startswith("/"):
            _add(item)
        elif ".." in item.split("/"):
            _add(os.path.join(base, item))

    # 3. 收集字面空白切分 token 以及经 shlex.split 还原引号/反斜杠后的命令行参数
    raw_tokens: List[str] = list(re.split(r'[\s,;"\'`<>|;&]+', residual))
    for line in residual.splitlines():
        try:
            for sh_tok in shlex.split(line):
                raw_tokens.append(sh_tok)
        except ValueError:
            pass

    base_exists = bool(workspace_root and os.path.isdir(base))

    def _inspect_token(tok: str) -> None:
        if not tok or (len(tok) <= 1 and tok not in ("/", "~")):
            return
        if "://" in tok:
            return
        # 剥离常见键值对（如 path=/etc/hosts、--dir=../other）及 @path / POSIX 短参粘连（-f/etc/hosts）
        if "=" in tok:
            rhs = tok.split("=", 1)[1].strip()
            if rhs:
                _inspect_token(rhs)
            if tok.startswith("-"):
                return
        if tok.startswith("@"):
            tok = tok[1:]
        m_short = re.match(r"^-[A-Za-z]((?:/|~|\.\.?/).+)$", tok)
        if m_short:
            _inspect_token(m_short.group(1))
            return
        if not tok or (len(tok) <= 1 and tok not in ("/", "~")):
            return

        if tok.startswith("~"):
            _add(os.path.expanduser(tok))
        elif tok.startswith("/"):
            _add(tok)
        elif ".." in tok.split("/"):
            _add(os.path.join(base, tok))
        elif base_exists and not tok.startswith("-"):
            rel_candidate = os.path.join(base, tok)
            if os.path.islink(rel_candidate) or os.path.lexists(rel_candidate):
                _add(_normalize_path(rel_candidate))
            elif "/" in tok:
                # 即使目标文件尚未创建，Path.resolve(strict=False) 仍可解开已存在的父级目录软链
                resolved_rel = _normalize_path(rel_candidate)
                if not _path_is_under(resolved_rel, base):
                    _add(resolved_rel)

    for raw_tok in raw_tokens:
        cleaned = raw_tok.strip("()[]{}<>\"'`,;")
        _inspect_token(cleaned)

    return resolved


def _matches_sensitive_token(text_low: str, tok: str) -> bool:
    t = (tok or "").strip().lower()
    if not t:
        return False
    # 已携带前导路径边界（/ 或 ~/）的 token 直接子串匹配；否则要求前界为非标识符字符防 tsconfig.json 误撞
    if t.startswith("/") or t.startswith("~/"):
        return t in text_low
    pat = r"(?<![a-z0-9._-])" + re.escape(t)
    return re.search(pat, text_low) is not None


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
    body_truncated: bool = False,
    writable: bool = True,
    write_allowed_roots: Optional[List[str]] = None,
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

    if body_truncated:
        return {
            "decision": "needs_human",
            "risk_level": "high",
            "reason": "确认卡片正文超长被截断，无法完整审计，拒绝自动放行",
            "matched_rule": "truncated_card_body",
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
        if tok == "config.json":
            tok = ".gemini/config/config.json"
        if tok and tok not in sensitive_tokens:
            sensitive_tokens.append(tok)

    extracted_paths = _extract_candidate_paths(
        combined,
        workspace_root=workspace_root,
        known_roots=allowed_roots,
    )
    norm_joined_low = combined_low + "\n" + "\n".join(p.lower() for p in extracted_paths)

    for tok in sensitive_tokens:
        if _matches_sensitive_token(norm_joined_low, tok):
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

    # 6. 工作区路径白名单边界核验（严格仅放行授权工作区与显式 allowed_roots，不再默认放行全局公共 /tmp）
    roots: List[str] = []
    if workspace_root:
        roots.append(workspace_root)
    if allowed_roots:
        roots.extend(allowed_roots)

    if workspace_root:
        for norm_p in extracted_paths:
            if norm_p in SAFE_INTERPRETERS:
                continue
            if norm_p.startswith("~"):
                return {
                    "decision": "needs_human",
                    "risk_level": "medium",
                    "reason": f"无法确认用户主目录路径 {norm_p} 归属工作区，转人工审核",
                    "matched_rule": "outside_workspace",
                }
            if norm_p.startswith("/"):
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
        # 路径敏感的文件读写/列目录工具禁止在空正文下盲批放行
        if tool_name in PATH_SENSITIVE_TOOLS and not body:
            return {
                "decision": "needs_human",
                "risk_level": "medium",
                "reason": f"文件操作工具 {tool_name} 确认卡片正文为空，无法核验目标路径，拒绝盲批",
                "matched_rule": f"missing_target_body:{tool_name}",
            }
        # 只读模式下禁止对主仓库自动放行写工具（仅当显式给出 write_allowed_roots 且目标路径明确落入其中时放行，如 result.md）
        if tool_name in WRITE_WORKSPACE_TOOLS and not writable:
            w_roots = [r for r in (write_allowed_roots or []) if r]
            abs_targets = [p for p in extracted_paths if p.startswith("/") and p not in SAFE_INTERPRETERS]
            if not w_roots or not abs_targets or not all(any(_path_is_under(p, wr) for wr in w_roots) for p in abs_targets):
                return {
                    "decision": "needs_human",
                    "risk_level": "high",
                    "reason": f"只读任务模式（writable=false）禁止自动放行写文件工具 {tool_name} 修改授权结果目录外的文件",
                    "matched_rule": f"readonly_write_blocked:{tool_name}",
                }
        return {
            "decision": "allow",
            "risk_level": "low",
            "reason": f"白名单常规研发工具 {tool_name} 且未命中任何安全红线",
            "matched_rule": f"safe_tool:{tool_name}",
        }

    allow_dev_cmds = cfg_gate.get("allow_workspace_dev_commands", True) is not False

    if tool_name in SHELL_EXEC_TOOLS:
        if allow_dev_cmds and _is_safe_dev_command_body(body, card_title=title):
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

    if not tool_name and allow_dev_cmds and _is_safe_dev_command_body(body or title, card_title=title):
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
