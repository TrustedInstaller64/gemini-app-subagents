"""五档激进模型选档路由器。

路由宪法：
1. deep-research（深度调研） -> 固定 Carbon High
2. code（代码实现/重构/修复） -> 固定 Neon，并默认搭配 Carbon High 做前置架构指导
3. deep-review（深度审核/盲审集群） -> 固定 Carbon High 子代理集群
4. writing / low-aigc / doc（文档、降 AIGC 率、自然语言表述） -> 固定 Hydrogen
5. general（其余未显式归类任务） -> 激进高配策略，默认 Neon（回退 Carbon High）
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = PLUGIN_ROOT / "config" / "settings.json"

DEFAULT_ROUTING: Dict[str, Dict[str, Any]] = {
    "deep-research": {
        "primary": "Carbon High",
        "fallbacks": ["Carbon", "Neon"],
        "description": "深度调研固定 Carbon High",
    },
    "code": {
        "primary": "Neon",
        "fallbacks": ["Carbon High", "Carbon"],
        "arch_advisor": "Carbon High",
        "arch_advisor_fallbacks": ["Carbon"],
        "description": "代码实现固定 Neon，配套 Carbon High 前置架构指导",
    },
    "deep-review": {
        "primary": "Carbon High",
        "fallbacks": ["Carbon"],
        "cluster_size": 3,
        "description": "深度审核固定 Carbon 子代理集群",
    },
    "writing": {
        "primary": "Hydrogen",
        "fallbacks": ["Carbon"],
        "description": "文档、降 AIGC 率、自然语言表述固定 Hydrogen",
    },
    "general": {
        "primary": "Neon",
        "fallbacks": ["Carbon High", "Carbon"],
        "description": "其余任务默认激进高思考深度（Neon / Carbon High）",
    },
}

TYPE_ALIASES: Dict[str, str] = {
    "deep-research": "deep-research",
    "deep_research": "deep-research",
    "research": "deep-research",
    "survey": "deep-research",
    "investigate": "deep-research",
    "调研": "deep-research",
    "深度调研": "deep-research",
    "检索": "deep-research",
    "code": "code",
    "coding": "code",
    "implement": "code",
    "implementation": "code",
    "refactor": "code",
    "fix": "code",
    "bugfix": "code",
    "debug": "code",
    "test": "code",
    "代码": "code",
    "编码": "code",
    "编程": "code",
    "开发": "code",
    "实现": "code",
    "修复": "code",
    "deep-review": "deep-review",
    "deep_review": "deep-review",
    "review": "deep-review",
    "audit": "deep-review",
    "verify": "deep-review",
    "critique": "deep-review",
    "审核": "deep-review",
    "深审": "deep-review",
    "深度审核": "deep-review",
    "审查": "deep-review",
    "代码审查": "deep-review",
    "评审": "deep-review",
    "writing": "writing",
    "doc": "writing",
    "docs": "writing",
    "documentation": "writing",
    "low-aigc": "writing",
    "low_aigc": "writing",
    "aigc": "writing",
    "humanize": "writing",
    "copywriting": "writing",
    "rewrite": "writing",
    "polish": "writing",
    "translate": "writing",
    "文档": "writing",
    "写作": "writing",
    "润色": "writing",
    "降ai": "writing",
    "降aigc": "writing",
    "去ai味": "writing",
    "文案": "writing",
    "表述": "writing",
    "语言表述": "writing",
    "general": "general",
    "auto": "general",
}

_WRITING_PATTERNS = [
    r"\blow[\s_-]?aigc\b",
    r"\baigc\b",
    r"\bhumaniz",
    r"\bcopywriting\b",
    r"\bparaphras",
    r"降\s*ai\s*率",
    r"低\s*aigc",
    r"去\s*ai\s*味",
    r"说人话",
    r"自然语言表述",
    r"语言表述",
    r"润色(?:文章|文案|段落|表述|文稿)?",
    r"撰写.*(?:文档|说明|手册|公告|邮件|文案|readme)",
    r"写(?:一份|篇|个)?.*(?:文档|说明|文案|readme|博客|介绍)",
]

_REVIEW_PATTERNS = [
    r"\bdeep[\s_-]?review\b",
    r"\bcode[\s_-]?review\b",
    r"\bsecurity[\s_-]?audit\b",
    r"\bred[\s_-]?team\b",
    r"深度审[核查]",
    r"深审",
    r"代码审[查核]",
    r"盲审",
    r"安全审计",
    r"对抗性?验收",
    r"评审(?:方案|架构|代码|pr|diff)",
]

_RESEARCH_PATTERNS = [
    r"\bdeep[\s_-]?research\b",
    r"\bliterature[\s_-]?review\b",
    r"\bcross[\s_-]?check\b",
    r"深度调研",
    r"多源.*(?:调研|核验|查证)",
    r"行业调研",
    r"竞品调研",
    r"资料检索",
    r"交叉核验",
]

_CODE_PATTERNS = [
    r"\bimplement\b",
    r"\brefactor\b",
    r"\bbugfix\b",
    r"\bunit\s+test",
    r"\bpytest\b",
    r"\btypescript\b",
    r"\bswiftc?\b",
    r"写代码",
    r"编写.*(?:代码|脚本|函数|模块|插件|单测|测试)",
    r"实现.*(?:功能|接口|类|模块|算法|服务)",
    r"重构",
    r"修复.*(?:bug|缺陷|报错|异常|崩溃)",
]


def load_settings(settings_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(settings_path) if settings_path else DEFAULT_SETTINGS_PATH
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "max_concurrency": 6,
        "max_depth": 1,
        "dispatch_jitter_sec": [1.0, 2.2],
        "rate_limit_backoff_sec": [5, 15, 45],
        "default_timeout_min": 15,
        "model_routing": DEFAULT_ROUTING,
    }


def classify_task_type(
    task_type: Optional[str] = None,
    prompt: str = "",
    role: str = "",
) -> str:
    raw = (task_type or "").strip().lower()
    if raw and raw != "auto":
        if raw in TYPE_ALIASES:
            return TYPE_ALIASES[raw]
        for alias, canonical in TYPE_ALIASES.items():
            if alias in raw:
                return canonical

    haystack = f"{role}\n{prompt}".lower()
    if any(re.search(pat, haystack, re.IGNORECASE) for pat in _REVIEW_PATTERNS):
        return "deep-review"
    if any(re.search(pat, haystack, re.IGNORECASE) for pat in _RESEARCH_PATTERNS):
        return "deep-research"
    if any(re.search(pat, haystack, re.IGNORECASE) for pat in _WRITING_PATTERNS):
        return "writing"
    if any(re.search(pat, haystack, re.IGNORECASE) for pat in _CODE_PATTERNS):
        return "code"
    return "general"


def resolve_model_plan(
    task_type: Optional[str] = None,
    prompt: str = "",
    role: str = "",
    explicit_model: str = "",
    with_arch_guide: Optional[bool] = None,
    settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = settings if isinstance(settings, dict) else load_settings()
    routing = cfg.get("model_routing") or DEFAULT_ROUTING
    canonical = classify_task_type(task_type=task_type, prompt=prompt, role=role)
    rule = routing.get(canonical) or DEFAULT_ROUTING.get(canonical) or DEFAULT_ROUTING["general"]

    override = (explicit_model or "").strip()
    if override:
        primary = override
        fallbacks: List[str] = [m for m in rule.get("fallbacks", []) if m.lower() != override.lower()]
        reason = f"显式指定模型 {override}（任务归类: {canonical}）"
    else:
        primary = str(rule.get("primary") or "Neon")
        fallbacks = [str(m) for m in rule.get("fallbacks", [])]
        reason = str(rule.get("description") or f"按 {canonical} 规则自动选择 {primary}")

    need_arch = (canonical == "code") if with_arch_guide is None else bool(with_arch_guide)
    arch_advisor = str(rule.get("arch_advisor") or "Carbon High") if need_arch else ""
    arch_fallbacks = [str(m) for m in rule.get("arch_advisor_fallbacks", ["Carbon"])] if need_arch else []

    return {
        "task_type": canonical,
        "primary": primary,
        "fallbacks": fallbacks,
        "candidate_chain": [primary] + [m for m in fallbacks if m.lower() != primary.lower()],
        "requires_arch_advisor": need_arch,
        "arch_advisor": arch_advisor,
        "arch_advisor_chain": (
            [arch_advisor] + [m for m in arch_fallbacks if m.lower() != arch_advisor.lower()]
            if need_arch
            else []
        ),
        "reason": reason,
    }


def infer_execution_mode(
    mode: Optional[str] = None,
    task_type: str = "general",
    dir_path: str = "",
    writable: bool = False,
    prompt: str = "",
) -> str:
    """双模自动判定：纯思考/联网调研/评审/文档默认走临时对话 chat，读写文件或跑命令走 task。"""
    m = (mode or "auto").strip().lower()
    if m in ("chat", "temp-chat", "temporary", "dialogue"):
        return "chat"
    if m in ("task", "spark", "remy", "agent"):
        return "task"

    if writable:
        return "task"
    if task_type == "code":
        return "task"
    low = (prompt or "").lower()
    task_signals = [
        "运行测试",
        "跑单测",
        "pytest",
        "unittest",
        "修改文件",
        "改代码",
        "读取项目",
        "扫描仓库",
        "写入文件",
        "run_command",
        "git diff",
        "编译",
    ]
    if dir_path and any(sig in low for sig in task_signals):
        return "task"
    return "chat"
