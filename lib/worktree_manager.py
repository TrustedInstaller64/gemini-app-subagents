"""并行 Task 子代理的 Git Worktree 读写隔离管理器。

设计要点：
- 只读调研/审查子代理直接共享原目录，零复制开销；
- 写代码子代理自动在已关联父目录内的 `<mount_root>/.gemini-subagents/worktrees/<run_id>/<agent_id>`
  创建独立 Git Worktree，自动继承 Gemini.app Connected Folder 授权（0 弹窗）；
- 支持采集含新增未追踪文件在内的完整 diff、由父会话按需合入，以及完结后自动清理 worktree 与分支。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


def _run_git(args: List[str], cwd: Path, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=check,
    )


def _safe_slug(raw: str, fallback: str = "agent") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:48] or fallback


def find_git_root(path: str) -> Optional[str]:
    p = Path(os.path.expanduser(path)).resolve()
    if p.is_file():
        p = p.parent
    if not p.exists():
        return None
    cp = _run_git(["rev-parse", "--show-toplevel"], cwd=p)
    if cp.returncode == 0:
        out = cp.stdout.strip()
        if out:
            return str(Path(out).resolve())
    return None


def create_isolated_worktree(
    repo_dir: str,
    mount_root: str,
    run_id: str,
    agent_id: str,
    base_ref: str = "HEAD",
) -> Dict[str, Any]:
    git_root = find_git_root(repo_dir)
    if not git_root:
        return {
            "ok": False,
            "is_git": False,
            "error": f"目录 {repo_dir} 不在 Git 仓库内，无法创建隔离 worktree（可退回独占文件边界或输出 .patch）",
        }

    root_p = Path(git_root)
    mount_p = Path(os.path.expanduser(mount_root)).resolve() if mount_root else root_p.parent
    safe_run = _safe_slug(run_id, "run")
    safe_agent = _safe_slug(agent_id, "agent")

    wt_base = mount_p / ".gemini-subagents" / "worktrees" / safe_run
    wt_base.mkdir(parents=True, exist_ok=True)
    wt_path = wt_base / safe_agent
    branch = f"subagent/{safe_run}/{safe_agent}"

    if wt_path.exists():
        cleanup_worktree(git_root, str(wt_path), branch)

    cp = _run_git(["worktree", "add", "-b", branch, str(wt_path), base_ref], cwd=root_p)
    if cp.returncode != 0:
        # 若分支名已存在则使用 --force 或带短后缀兜底
        branch = f"subagent/{safe_run}/{safe_agent}-w"
        cp2 = _run_git(["worktree", "add", "-b", branch, str(wt_path), base_ref], cwd=root_p)
        if cp2.returncode != 0:
            return {
                "ok": False,
                "is_git": True,
                "repo_root": git_root,
                "error": f"创建 git worktree 失败: {(cp2.stderr or cp.stderr).strip()}",
            }

    # 若原目标目录是仓库子目录，则映射子目录相对路径
    rel_sub = ""
    try:
        rel = Path(os.path.expanduser(repo_dir)).resolve().relative_to(root_p)
        rel_sub = "" if str(rel) == "." else str(rel)
    except ValueError:
        rel_sub = ""

    # 记录创建 worktree 时的基线 commit（兼容 40 位 SHA-1 与 64 位 SHA-256），
    # 确保即便子代理在 worktree 内自行执行了 git commit 也能提取完整增量 diff。
    base_cp = _run_git(["rev-parse", "HEAD"], cwd=wt_path)
    base_commit = base_cp.stdout.strip() if base_cp.returncode == 0 else ""

    effective_dir = str((wt_path / rel_sub).resolve()) if rel_sub else str(wt_path.resolve())
    return {
        "ok": True,
        "is_git": True,
        "repo_root": git_root,
        "mount_root": str(mount_p),
        "worktree_path": str(wt_path.resolve()),
        "effective_dir": effective_dir,
        "branch": branch,
        "base_commit": base_commit,
    }


def collect_worktree_diff(
    wt_path: str,
    max_diff_chars: int = 32000,
    base_commit: Optional[str] = None,
) -> Dict[str, Any]:
    wp = Path(os.path.expanduser(wt_path)).resolve()
    if not wp.is_dir():
        return {"ok": False, "error": f"worktree 目录不存在: {wp}"}

    # 使用 -c core.quotepath=false -z -uall 精确解析含中文/空格的新增未追踪文件，绝不因八进制转义丢文件
    st_cp = _run_git(["-c", "core.quotepath=false", "status", "--porcelain", "-z", "-uall"], cwd=wp)
    if st_cp.returncode != 0:
        return {"ok": False, "error": f"git status 失败: {st_cp.stderr.strip()}"}

    status_lines: List[str] = []
    untracked: List[str] = []
    raw_entries = st_cp.stdout.split("\0")
    i = 0
    while i < len(raw_entries):
        entry = raw_entries[i]
        i += 1
        if not entry:
            continue
        code = entry[:2]
        rel = entry[3:] if len(entry) >= 4 else ""
        # 重命名/复制在 -z 模式下会紧跟源路径条目，跳过该附加 token
        if ("R" in code or "C" in code) and i < len(raw_entries):
            i += 1
        if rel.startswith(".gemini-subagents/"):
            continue
        status_lines.append(f"{code} {rel}")
        if code == "??" and rel:
            untracked.append(rel)

    if untracked:
        add_cp = _run_git(["add", "-N", "--", *untracked], cwd=wp)
        if add_cp.returncode != 0:
            return {"ok": False, "error": f"git add -N 标记新增文件失败: {add_cp.stderr.strip()}"}

    diff_ref = (base_commit or "").strip() or "HEAD"
    if diff_ref != "HEAD":
        chk = _run_git(["cat-file", "-e", f"{diff_ref}^{{commit}}"], cwd=wp)
        if chk.returncode != 0:
            diff_ref = "HEAD"

    head_cp = _run_git(["rev-parse", "HEAD"], cwd=wp)
    head_commit = head_cp.stdout.strip() if head_cp.returncode == 0 else ""

    diff_cp = _run_git(["-c", "core.quotepath=false", "diff", diff_ref], cwd=wp)
    stat_cp = _run_git(["-c", "core.quotepath=false", "diff", "--stat", diff_ref], cwd=wp)
    diff_text = diff_cp.stdout or ""
    truncated = False
    if len(diff_text) > max_diff_chars:
        diff_text = diff_text[:max_diff_chars] + f"\n... [diff 已截断，原始长度 {len(diff_cp.stdout)} 字符]"
        truncated = True

    has_committed_delta = bool(diff_ref != "HEAD" and head_commit and head_commit != diff_ref)
    return {
        "ok": True,
        "worktree_path": str(wp),
        "base_commit": diff_ref,
        "head_commit": head_commit,
        "has_changes": bool(status_lines or diff_cp.stdout.strip() or has_committed_delta),
        "status_short": status_lines,
        "untracked_files": untracked,
        "diff_stat": stat_cp.stdout.strip(),
        "diff": diff_text,
        "truncated": truncated,
    }


def apply_worktree_changes(
    repo_root: str,
    wt_path: str,
    branch_name: Optional[str] = None,
    cleanup: bool = True,
    base_commit: Optional[str] = None,
) -> Dict[str, Any]:
    """将 worktree 的未提交/已提交 diff 生成补丁并安全应用到主仓库工作区，完成后可选回收 worktree。"""
    rp = Path(os.path.expanduser(repo_root)).resolve()
    wp = Path(os.path.expanduser(wt_path)).resolve()
    if not wp.is_dir():
        return {"ok": False, "error": f"worktree 不存在: {wp}"}

    diff_info = collect_worktree_diff(str(wp), max_diff_chars=2_000_000, base_commit=base_commit)
    if not diff_info.get("ok"):
        return diff_info

    if diff_info.get("truncated"):
        return {
            "ok": False,
            "applied": False,
            "error": "diff 体积超出自动补丁合入上限（2MB），已保留 worktree 供手工合并防数据截断",
            "worktree_path": str(wp),
        }

    patch_text = diff_info.get("diff", "")
    if diff_info.get("has_changes") and not patch_text.strip():
        return {
            "ok": False,
            "applied": False,
            "error": "检测到 worktree 存在变更但未能提取出有效补丁（如纯空目录/子模块/二进制变更），已保留 worktree 防数据丢失",
            "worktree_path": str(wp),
        }
    applied = False
    if patch_text.strip():
        check_cp = subprocess.run(
            ["git", "apply", "--check", "--whitespace=nowarn", "-"],
            input=patch_text,
            cwd=str(rp),
            text=True,
            capture_output=True,
        )
        if check_cp.returncode != 0:
            return {
                "ok": False,
                "applied": False,
                "error": f"补丁预检冲突，保留 worktree 供手工检查: {check_cp.stderr.strip()}",
                "worktree_path": str(wp),
            }
        apply_cp = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            input=patch_text,
            cwd=str(rp),
            text=True,
            capture_output=True,
        )
        if apply_cp.returncode != 0:
            return {
                "ok": False,
                "applied": False,
                "error": f"git apply 失败: {apply_cp.stderr.strip()}",
                "worktree_path": str(wp),
            }
        applied = True

    cleaned = None
    if cleanup:
        cleaned = cleanup_worktree(str(rp), str(wp), branch_name=branch_name)

    return {
        "ok": True,
        "applied": applied,
        "diff_stat": diff_info.get("diff_stat", ""),
        "cleaned": cleaned,
    }


def cleanup_worktree(
    repo_root: str,
    wt_path: str,
    branch_name: Optional[str] = None,
) -> Dict[str, Any]:
    rp = Path(os.path.expanduser(repo_root)).resolve()
    wp = Path(os.path.expanduser(wt_path)).resolve()

    rm_cp = _run_git(["worktree", "remove", "--force", str(wp)], cwd=rp)
    if wp.exists():
        shutil.rmtree(wp, ignore_errors=True)
    _run_git(["worktree", "prune"], cwd=rp)

    branch_deleted = False
    if branch_name:
        br_cp = _run_git(["branch", "-D", branch_name], cwd=rp)
        branch_deleted = br_cp.returncode == 0

    return {
        "ok": not wp.exists(),
        "worktree_removed": not wp.exists(),
        "worktree_remove_rc": rm_cp.returncode,
        "branch_deleted": branch_deleted,
    }
