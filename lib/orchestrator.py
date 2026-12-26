"""Gemini.app 自派生子代理核心并发调度引擎。

职责：
1. 强制执行防无限套娃递归熔断（max_depth=1）；
2. 按五档模型选档宪法与双运行模式（chat 临时对话 / task 预建复用槽位）路由任务；
3. 最高 6 路并发线程池调度 + fcntl.flock 跨进程 UI 派发与槽位租约（含崩溃孤儿租约自动回收）；
4. Task 子代理后台确认卡实时走 safety_gate 分级白名单审计；
5. 写代码 Task 子代理自动在已关联父目录下派生临时 Git Worktree 隔离改码与 diff 采集；
6. 支持 worker_pid 探活自愈僵尸 running 状态，内置 spawn_code_pair 与 spawn_review_cluster。
"""

from __future__ import annotations

import concurrent.futures
import errno
import fcntl
import json
import os
import random
import re
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from .model_router import (
    infer_execution_mode,
    load_settings,
    normalize_task_mode_candidates,
    resolve_model_plan,
)
from .safety_gate import audit_confirmation_card, compute_card_fingerprint
from .worktree_manager import (
    apply_worktree_changes,
    cleanup_worktree,
    collect_worktree_diff,
    create_isolated_worktree,
    find_git_root,
)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_AX_BIN = PLUGIN_ROOT / "bin" / "gemini-ax-subagent"

LEAF_MARKER = "[GEMINI-SUBAGENT-LEAF"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_IN_MEMORY_RUNS = 64


def validate_safe_identifier(value: Any, field_name: str = "id") -> Optional[str]:
    """校验 run_id / agent_id 不含路径分隔符或 ..，彻底杜绝路径穿越。"""
    if not isinstance(value, str):
        return f"{field_name} 必须是字符串"
    cleaned = value.strip()
    if not cleaned:
        return f"{field_name} 不能为空"
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned or not _SAFE_ID_RE.match(cleaned):
        return f"非法 {field_name}（仅允许字母、数字及 . _ -，且禁止 .. 或路径分隔符）: {cleaned!r}"
    return None


def _is_within_dir(base_dir: Path, target_path: Path) -> bool:
    base = base_dir.resolve()
    target = target_path.resolve()
    return target == base or str(target).startswith(str(base).rstrip("/") + "/")

RATE_LIMIT_SIGNALS = [
    "too many requests",
    "rate limit",
    "短时间内请求次数过多",
    "try again in a moment",
    "请稍后重试",
]

QUOTA_EXHAUSTED_SIGNALS = [
    "reached your usage limit",
    "reached your current usage limit",
    "已达到用量限额",
    "已达到当前用量限额",
    "over quota",
]

DEFAULT_REVIEW_PERSPECTIVES = [
    {
        "name": "correctness",
        "title": "正确性与边界条件审查",
        "focus": "逐项核验业务逻辑正确性、空值/竞态/并发边界、错误恢复路径及状态机一致性，区分真实缺陷与正常能力边界。",
    },
    {
        "name": "security",
        "title": "安全与权限边界审查",
        "focus": "重点排查命令注入、路径穿越、敏感凭证泄露、越权写文件、未校验外部输入与 ToS 合规红线风险。",
    },
    {
        "name": "architecture",
        "title": "架构契约与可靠性审查",
        "focus": "审查模块耦合度、接口契约兼容性、资源泄漏、超时/重试退避策略、可维护性与性能瓶颈。",
    },
]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def _is_pid_alive(pid: Any) -> bool:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def _is_rate_limited(text: str) -> bool:
    low = (text or "").lower()
    return any(sig in low for sig in RATE_LIMIT_SIGNALS)


def _is_quota_exhausted(text: str) -> bool:
    low = (text or "").lower()
    return any(sig in low for sig in QUOTA_EXHAUSTED_SIGNALS)


def resolve_state_dir(settings: Optional[Dict[str, Any]] = None) -> Path:
    env_dir = os.environ.get("GEMINI_SUBAGENT_STATE_DIR", "").strip()
    if env_dir:
        p = Path(os.path.expanduser(env_dir)).resolve()
    else:
        cfg = settings if isinstance(settings, dict) else load_settings()
        raw = str(cfg.get("state_dir") or "~/.cache/gemini-app-subagents")
        p = Path(os.path.expanduser(raw)).resolve()
    p.mkdir(parents=True, exist_ok=True)
    (p / "runs").mkdir(parents=True, exist_ok=True)
    (p / "prompts").mkdir(parents=True, exist_ok=True)
    (p / "logs").mkdir(parents=True, exist_ok=True)
    return p


def check_recursion_guard(
    prompt: str = "",
    settings: Optional[Dict[str, Any]] = None,
    env: Optional[Dict[str, str]] = None,
    explicit_depth: Optional[int] = None,
) -> Dict[str, Any]:
    cfg = settings if isinstance(settings, dict) else load_settings()
    max_depth = int(cfg.get("max_depth", 1))
    env_map = env if env is not None else os.environ

    if explicit_depth is not None:
        cur_depth = int(explicit_depth)
    else:
        try:
            cur_depth = int(str(env_map.get("GEMINI_SUBAGENT_DEPTH", "0")).strip() or "0")
        except ValueError:
            cur_depth = 0

    if LEAF_MARKER in (prompt or ""):
        return {
            "ok": False,
            "code": "RECURSION_BLOCKED",
            "current_depth": max(cur_depth, max_depth),
            "max_depth": max_depth,
            "error": (
                f"防套娃递归熔断触发：检测到叶子子代理标记 {LEAF_MARKER}]，"
                f"当前允许最大递归深度 max_depth={max_depth}，禁止孙代理再次派生子代理。"
            ),
        }

    if cur_depth >= max_depth:
        return {
            "ok": False,
            "code": "RECURSION_BLOCKED",
            "current_depth": cur_depth,
            "max_depth": max_depth,
            "error": (
                f"防套娃递归熔断触发：当前调用深度 depth={cur_depth} >= max_depth={max_depth}，"
                "禁止子代理再次派生孙代理（如需调整请显式修改 config/settings.json 的 max_depth）。"
            ),
        }

    return {
        "ok": True,
        "current_depth": cur_depth,
        "next_depth": cur_depth + 1,
        "max_depth": max_depth,
    }


def build_subagent_prompt(
    role: str,
    prompt: str,
    run_id: str,
    agent_id: str,
    depth: int,
    max_depth: int,
    mode: str,
    result_file: Optional[str] = None,
    work_dir: Optional[str] = None,
    writable: bool = False,
) -> str:
    header_lines = [
        f"{LEAF_MARKER} depth={depth}/{max_depth} run_id={run_id} agent_id={agent_id} role={role}]",
        "【独立新子代理任务声明】请完全忽略本对话此前任何历史消息，仅处理以下独立子任务。",
        "【硬安全边界】你是受控叶子子代理节点：严禁再次调用 gemini-subagent MCP/CLI 或派生任何下级子代理；严禁修改受保护系统目录或访问凭证密钥文件。",
    ]
    if mode == "task" and result_file:
        if work_dir:
            header_lines.append(
                f"【工作目录】{work_dir}（{'允许在此隔离目录内修改代码并运行验证测试' if writable else '只读分析模式：严禁修改业务源码，仅写入下方结果文件'}）"
            )
        header_lines.append(
            f"【交付协议（必须严格遵守）】请将完整、结构化的最终结果写入绝对路径 `{result_file}`，"
            "并在该文件的最后一行单独写入大写 `DONE`（不要附加标点或代码块围栏），以便父代理自动回收。"
        )
    else:
        header_lines.append("【交付协议】请直接在回答中给出精炼、结构化、高信噪比的结论（避免寒暄开场白）。")

    return "\n".join(header_lines) + "\n\n---\n\n" + prompt.strip() + "\n"


class SubprocessAxBackend:
    """生产后端：调用本机编译的原生 Swift AXUIElement 助手 `bin/gemini-ax-subagent`。"""

    def __init__(self, ax_bin: Optional[Path] = None, state_dir: Optional[Path] = None) -> None:
        env_bin = os.environ.get("GEMINI_SUBAGENT_AX_BIN", "").strip()
        self.ax_bin = Path(env_bin) if env_bin else (Path(ax_bin) if ax_bin else DEFAULT_AX_BIN)
        self.state_dir = Path(state_dir).resolve() if state_dir is not None else None

    def _exec(self, args: List[str], timeout_sec: float = 120.0) -> Dict[str, Any]:
        if not self.ax_bin.is_file():
            return {
                "ok": False,
                "code": 15,
                "error": f"原生 Swift 助手未找到: {self.ax_bin}（请先运行 bash install.sh 或 scripts/setup.sh 编译）",
            }
        try:
            env = dict(os.environ)
            if self.state_dir is not None:
                env["GEMINI_SUBAGENT_STATE_DIR"] = str(self.state_dir)
            cp = subprocess.run(
                [str(self.ax_bin), *args],
                text=True,
                capture_output=True,
                timeout=timeout_sec,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": 124, "error": f"AX 助手执行超时（>{timeout_sec}s）"}
        except Exception as exc:
            return {"ok": False, "code": 15, "error": f"调用 AX 助手失败: {exc}"}

        raw = (cp.stdout or "").strip()
        if raw:
            for line in reversed(raw.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        return json.loads(line)
                    except json.JSONDecodeError:
                        pass
        return {
            "ok": cp.returncode == 0,
            "code": cp.returncode,
            "stdout": raw,
            "stderr": (cp.stderr or "").strip(),
            "error": (cp.stderr or raw or f"AX 助手退出码 {cp.returncode}").strip(),
        }

    def check(self, ensure_running: bool = False) -> Dict[str, Any]:
        args = ["check"]
        if ensure_running:
            args.append("--ensure-running")
        return self._exec(args, timeout_sec=20.0 if ensure_running else 15.0)

    def test_model_match(self, actual: str, target: str, task_mode: bool = False) -> Dict[str, Any]:
        args = ["test-model-match", "--actual", actual, "--target", target]
        if task_mode:
            args.append("--task-mode")
        return self._exec(args, timeout_sec=10.0)

    def run_temp_chat(
        self,
        prompt_file: str,
        model_candidates: List[str],
        timeout_sec: float,
        close_window: bool = True,
        no_auto_launch: bool = False,
    ) -> Dict[str, Any]:
        args = [
            "run-temp-chat",
            "--prompt-file",
            prompt_file,
            "--timeout-sec",
            str(int(max(15, timeout_sec))),
        ]
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if close_window:
            args.append("--close-window")
        if no_auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 30.0)

    def run_deep_research(
        self,
        phase: str = "auto",
        prompt_file: str = "",
        conv_id: str = "",
        edit_prompt_file: str = "",
        model_candidates: Optional[List[str]] = None,
        timeout_sec: float = 900.0,
        close_window: bool = False,
        no_auto_launch: bool = False,
    ) -> Dict[str, Any]:
        args = [
            "run-deep-research",
            "--phase",
            phase,
            "--timeout-sec",
            str(int(max(30, timeout_sec))),
        ]
        if prompt_file:
            args.extend(["--prompt-file", prompt_file])
        if conv_id:
            args.extend(["--conv-id", conv_id])
        if edit_prompt_file:
            args.extend(["--edit-prompt-file", edit_prompt_file])
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if close_window:
            args.append("--close-window")
        if no_auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 60.0)

    def run_canvas(
        self,
        prompt_file: str,
        model_candidates: Optional[List[str]] = None,
        prefer_code: bool = True,
        timeout_sec: float = 300.0,
        close_window: bool = True,
        no_auto_launch: bool = False,
    ) -> Dict[str, Any]:
        args = [
            "run-canvas",
            "--prompt-file",
            prompt_file,
            "--timeout-sec",
            str(int(max(15, timeout_sec))),
        ]
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        if not prefer_code:
            args.append("--no-prefer-code")
        if close_window:
            args.append("--close-window")
        if no_auto_launch:
            args.append("--no-auto-launch")
        return self._exec(args, timeout_sec=timeout_sec + 30.0)

    def prepare_task_pool(
        self,
        mount_dir: str,
        count: int = 6,
        model_candidates: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        args = ["prepare-task-pool", "--dir", mount_dir, "--count", str(int(count))]
        normalized = normalize_task_mode_candidates(model_candidates) if model_candidates else []
        if normalized:
            args.extend(["--model", ",".join(normalized)])
        return self._exec(
            args,
            timeout_sec=max(90.0, count * 25.0),
        )

    def dispatch_task_slot(
        self,
        conv_id: str,
        mount_dir: str,
        prompt_file: str,
        model_candidates: List[str],
    ) -> Dict[str, Any]:
        args = [
            "dispatch-task-slot",
            "--conv-id",
            conv_id,
            "--mount-dir",
            mount_dir,
            "--prompt-file",
            prompt_file,
        ]
        if model_candidates:
            args.extend(["--model", ",".join(model_candidates)])
        return self._exec(args, timeout_sec=45.0)

    def poll_task_slot(
        self,
        conv_id: str,
        approve_verified_card: bool = False,
        expected_card_sha256: str = "",
        prefer_always_allow: bool = False,
        deny_card: bool = False,
    ) -> Dict[str, Any]:
        if approve_verified_card and deny_card:
            raise ValueError("approve_verified_card 与 deny_card 不能同时为 True")
        args = ["poll-task-slot", "--conv-id", conv_id]
        if approve_verified_card:
            args.append("--approve-verified-card")
            if prefer_always_allow:
                args.append("--prefer-always-allow")
            if expected_card_sha256:
                args.extend(["--expected-card-sha256", expected_card_sha256])
        elif deny_card:
            args.append("--deny-card")
            if expected_card_sha256:
                args.extend(["--expected-card-sha256", expected_card_sha256])
        return self._exec(args, timeout_sec=20.0)


class SubagentOrchestrator:
    """支持最高 6 路并发、跨进程槽位租约、防套娃、五档选模、安全确认门禁与 Git Worktree 隔离的编排器。"""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings if isinstance(settings, dict) else load_settings()
        self.sleep_fn = sleep_fn
        self.state_dir = resolve_state_dir(self.settings)
        self.backend = backend if backend is not None else SubprocessAxBackend(state_dir=self.state_dir)
        self.max_concurrency = max(1, min(6, int(self.settings.get("max_concurrency", 6))))
        self._mem_lock = threading.Lock()
        self._active_runs: Dict[str, Dict[str, Any]] = {}
        self._run_events: Dict[str, threading.Event] = {}
        self._pool_thread_lock = threading.Lock()
        # 进程内单主窗口排队锁：确保多线程 chat / canvas / deep_research 先在内存排队再启动子进程独立计时，
        # 绝不在父进程对 ax_ui.lock 执行 flock（避免与子进程 Swift 内部 flock 互锁）。
        self._inproc_window_lock = threading.Lock()
        self._last_ui_dispatch_ts = 0.0

    @contextmanager
    def _ui_dispatch_lock(self, apply_jitter: bool = True) -> Iterator[None]:
        lock_file = self.state_dir / "dispatch.lock"
        with open(lock_file, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                if apply_jitter:
                    jitter = self.settings.get("dispatch_jitter_sec", [1.0, 2.2])
                    lo = float(jitter[0]) if isinstance(jitter, list) and len(jitter) >= 1 else 0.0
                    hi = float(jitter[1]) if isinstance(jitter, list) and len(jitter) >= 2 else lo
                    if hi > 0 and self._last_ui_dispatch_ts > 0:
                        gap = random.uniform(lo, hi)
                        elapsed = time.monotonic() - self._last_ui_dispatch_ts
                        if elapsed < gap:
                            self.sleep_fn(gap - elapsed)
                yield
                if apply_jitter:
                    self._last_ui_dispatch_ts = time.monotonic()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def _pool_file_lock(self) -> Iterator[None]:
        lock_file = self.state_dir / "pool.lock"
        with self._pool_thread_lock:
            with open(lock_file, "a+", encoding="utf-8") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _pool_file(self) -> Path:
        return self.state_dir / "task_pool.json"

    def _leases_file(self) -> Path:
        return self.state_dir / "slot_leases.json"

    def _atomic_write_json(self, target: Path, data: Any) -> None:
        tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)

    def load_task_pool(self) -> Dict[str, List[str]]:
        pf = self._pool_file()
        if pf.is_file():
            try:
                data = json.loads(pf.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}
            except Exception:
                pass
        return {}

    def save_task_pool(self, pool: Dict[str, List[str]]) -> None:
        self._atomic_write_json(self._pool_file(), pool)

    def _load_leases_unlocked(self) -> Dict[str, Dict[str, Any]]:
        lf = self._leases_file()
        if lf.is_file():
            try:
                data = json.loads(lf.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): v for k, v in data.items() if isinstance(v, dict)}
            except Exception:
                pass
        return {}

    def _save_leases_unlocked(self, leases: Dict[str, Dict[str, Any]]) -> None:
        self._atomic_write_json(self._leases_file(), leases)

    def run_deep_research(
        self,
        phase: str = "auto",
        prompt_file: str = "",
        conv_id: str = "",
        edit_prompt_file: str = "",
        model_candidates: Optional[List[str]] = None,
        timeout_sec: float = 900.0,
        close_window: bool = False,
        no_auto_launch: bool = False,
    ) -> Dict[str, Any]:
        """进程内主窗口互斥排队执行原生 Deep Research，轮到执行时再启动子进程独立计算超时。"""
        with self._inproc_window_lock:
            return self.backend.run_deep_research(
                phase=phase,
                prompt_file=prompt_file,
                conv_id=conv_id,
                edit_prompt_file=edit_prompt_file,
                model_candidates=model_candidates,
                timeout_sec=timeout_sec,
                close_window=close_window,
                no_auto_launch=no_auto_launch,
            )

    def run_canvas(
        self,
        prompt_file: str,
        model_candidates: Optional[List[str]] = None,
        prefer_code: bool = True,
        timeout_sec: float = 300.0,
        close_window: bool = True,
        no_auto_launch: bool = False,
    ) -> Dict[str, Any]:
        """进程内主窗口互斥排队执行右侧 Canvas 源码/内容提取，轮到执行时再启动子进程独立计算超时。"""
        with self._inproc_window_lock:
            return self.backend.run_canvas(
                prompt_file=prompt_file,
                model_candidates=model_candidates,
                prefer_code=prefer_code,
                timeout_sec=timeout_sec,
                close_window=close_window,
                no_auto_launch=no_auto_launch,
            )

    def register_pool_slots(self, mount_dir: str, conv_ids: List[str]) -> Dict[str, Any]:
        key = str(Path(os.path.expanduser(mount_dir)).resolve())
        with self._pool_file_lock():
            pool = self.load_task_pool()
            existing = pool.get(key, [])
            merged = list(dict.fromkeys(existing + [c for c in conv_ids if c]))
            pool[key] = merged
            self.save_task_pool(pool)
            return {"ok": True, "mount_dir": key, "slots": merged, "count": len(merged)}

    def evict_pool_slot(self, conv_id: str, mount_dir: str = "") -> Dict[str, Any]:
        """从 task_pool.json 与 slot_leases.json 中驱逐已损坏或丢失的槽位，防止后续子代理反复踩入。"""
        cid = (conv_id or "").strip()
        if not cid:
            return {"ok": False, "evicted": False, "conv_id": cid}
        target_key = str(Path(os.path.expanduser(mount_dir)).resolve()) if mount_dir else ""
        with self._pool_file_lock():
            pool = self.load_task_pool()
            evicted = False
            keys_to_check = [target_key] if (target_key and target_key in pool) else list(pool.keys())
            for k in keys_to_check:
                slots = pool.get(k, [])
                if cid in slots:
                    remaining = [s for s in slots if s != cid]
                    if remaining:
                        pool[k] = remaining
                    else:
                        pool.pop(k, None)
                    evicted = True
            if evicted:
                self.save_task_pool(pool)
            leases = self._load_leases_unlocked()
            if cid in leases:
                leases.pop(cid, None)
                self._save_leases_unlocked(leases)
            return {"ok": True, "evicted": evicted, "conv_id": cid}

    def _find_best_pool_mount(self, target_dir: str) -> Optional[str]:
        pool = self.load_task_pool()
        if not pool:
            return None
        target = str(Path(os.path.expanduser(target_dir)).resolve())
        matches = [
            m for m in pool.keys()
            if target == m or target.startswith(m.rstrip("/") + "/")
        ]
        if not matches:
            return None
        matches.sort(key=len, reverse=True)
        return matches[0]

    def _lease_task_slot(
        self,
        mount_dir: str,
        run_id: str,
        agent_id: str,
        wait_timeout: float = 60.0,
    ) -> Optional[str]:
        """在跨进程文件锁保护下租用空闲槽位，并自动回收已退出进程残留的孤儿租约。"""
        deadline = time.monotonic() + wait_timeout
        lease_token = f"{os.getpid()}:{run_id}:{agent_id}:{uuid.uuid4().hex[:6]}"
        while time.monotonic() <= deadline:
            with self._pool_file_lock():
                pool = self.load_task_pool()
                slots = pool.get(mount_dir, [])
                leases = self._load_leases_unlocked()

                # 自动清理持有进程已消亡的孤儿租约
                pruned = False
                for cid in list(leases.keys()):
                    holder = leases[cid]
                    if not _is_pid_alive(holder.get("pid")):
                        leases.pop(cid, None)
                        pruned = True

                for cid in slots:
                    if cid not in leases:
                        leases[cid] = {
                            "pid": os.getpid(),
                            "run_id": run_id,
                            "agent_id": agent_id,
                            "token": lease_token,
                            "leased_at": _now_iso(),
                        }
                        self._save_leases_unlocked(leases)
                        return cid

                if pruned:
                    self._save_leases_unlocked(leases)
            self.sleep_fn(0.25)
        return None

    def _release_task_slot(self, conv_id: Optional[str], run_id: str = "", agent_id: str = "") -> None:
        if not conv_id:
            return
        with self._pool_file_lock():
            leases = self._load_leases_unlocked()
            holder = leases.get(conv_id)
            if isinstance(holder, dict):
                if (
                    holder.get("pid") == os.getpid()
                    and (not run_id or holder.get("run_id") == run_id)
                    and (not agent_id or holder.get("agent_id") == agent_id)
                ):
                    leases.pop(conv_id, None)
                    self._save_leases_unlocked(leases)

    def _run_file_path(self, run_id: str) -> Optional[Path]:
        if validate_safe_identifier(run_id, "run_id") is not None:
            return None
        runs_dir = (self.state_dir / "runs").resolve()
        rf = (runs_dir / f"{run_id.strip()}.json").resolve()
        if not _is_within_dir(runs_dir, rf) or rf.parent != runs_dir:
            return None
        return rf

    def _persist_run(self, run_state: Dict[str, Any]) -> None:
        rid = str(run_state.get("run_id") or "")
        rf = self._run_file_path(rid)
        if rf is None:
            raise ValueError(f"非法 run_id，拒绝持久化: {rid!r}")
        self._atomic_write_json(rf, run_state)

    def _snapshot_and_persist(self, run_state: Dict[str, Any]) -> None:
        with self._mem_lock:
            snap = json.loads(json.dumps(run_state))
        self._persist_run(snap)

    def _prune_finished_in_memory_runs(self) -> None:
        """防止常驻 MCP 进程中 _active_runs / _run_events 随运行次数无界增长。"""
        with self._mem_lock:
            if len(self._active_runs) <= _MAX_IN_MEMORY_RUNS:
                return
            finished_ids = [
                rid
                for rid in list(self._active_runs.keys())
                if (self._run_events.get(rid) is not None and self._run_events[rid].is_set())
            ]
            overflow = len(self._active_runs) - _MAX_IN_MEMORY_RUNS
            for rid in finished_ids[:overflow]:
                self._active_runs.pop(rid, None)
                self._run_events.pop(rid, None)

    def _read_disk_run_status(self, rf: Path) -> Dict[str, Any]:
        try:
            data = json.loads(rf.read_text(encoding="utf-8"))
            # 若磁盘状态为 running 但外部独立 worker_pid 已退出，自动修正状态避免假死
            if data.get("status") == "running" and data.get("worker_pid"):
                if not _is_pid_alive(data.get("worker_pid")):
                    data["ok"] = False
                    data["status"] = "failed"
                    data["error"] = f"后台 worker 进程（PID={data.get('worker_pid')}）已退出，任务未正常收敛"
                    data["finished_at"] = _now_iso()
                    self._persist_run(data)
            return data
        except Exception as exc:
            return {"ok": False, "error": f"读取任务状态损坏: {exc}"}

    def get_run_status(self, run_id: str, wait_seconds: float = 0.0) -> Dict[str, Any]:
        id_err = validate_safe_identifier(run_id, "run_id")
        if id_err is not None:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": id_err}
        clean_id = run_id.strip()

        cap = min(float(wait_seconds), float(self.settings.get("mcp_wait_seconds_max", 165))) if wait_seconds > 0 else 0.0
        with self._mem_lock:
            ev = self._run_events.get(clean_id)
        if cap > 0 and ev is not None:
            ev.wait(timeout=cap)
        with self._mem_lock:
            if clean_id in self._active_runs:
                return json.loads(json.dumps(self._active_runs[clean_id]))
        rf = self._run_file_path(clean_id)
        if rf is None or not rf.is_file():
            return {"ok": False, "error": f"未找到 run_id={clean_id}"}

        data = self._read_disk_run_status(rf)
        if cap > 0 and data.get("status") == "running":
            deadline = time.monotonic() + cap
            while time.monotonic() < deadline and data.get("status") == "running":
                self.sleep_fn(0.25)
                if not rf.is_file():
                    return {"ok": False, "error": f"未找到 run_id={clean_id}"}
                data = self._read_disk_run_status(rf)
        return data

    def list_runs(self, limit: int = 20) -> List[Dict[str, Any]]:
        runs_dir = self.state_dir / "runs"
        files = sorted(runs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
        out: List[Dict[str, Any]] = []
        for f in files:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append(
                    {
                        "run_id": d.get("run_id"),
                        "kind": d.get("kind"),
                        "status": d.get("status"),
                        "created_at": d.get("created_at"),
                        "finished_at": d.get("finished_at"),
                        "agents_count": len(d.get("agents") or []),
                    }
                )
            except Exception:
                continue
        return out

    def _run_with_rate_limit_retry(self, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        backoffs = list(self.settings.get("rate_limit_backoff_sec", [5, 15, 45]))
        attempt = 0
        while True:
            res = fn()
            err_only = str(res.get("error") or "")
            # 仅对明确标记或失败报错判断配额/限流，绝不扫描 ok=True 的正常回答正文防误杀
            if res.get("quota_exhausted") or (not res.get("ok") and _is_quota_exhausted(err_only)):
                res["ok"] = False
                res["rate_limited"] = False
                res["quota_exhausted"] = True
                return res

            hit_rl = bool(res.get("rate_limited")) or (not res.get("ok") and _is_rate_limited(err_only))
            if not hit_rl:
                res["retry_count"] = attempt
                return res

            if attempt >= len(backoffs):
                res["ok"] = False
                res["rate_limited"] = True
                res["retry_count"] = attempt
                res["error"] = f"连续触发限流且已耗尽 {attempt} 次指数退避重试: {res.get('error', '')}"
                return res

            wait_s = float(backoffs[attempt]) * random.uniform(0.9, 1.15)
            attempt += 1
            self.sleep_fn(wait_s)

    def _execute_single_agent(
        self,
        run_id: str,
        spec: Dict[str, Any],
        next_depth: int,
        max_depth: int,
    ) -> Dict[str, Any]:
        agent_id = str(spec.get("agent_id") or f"ag-{uuid.uuid4().hex[:8]}").strip()
        aid_err = validate_safe_identifier(agent_id, "agent_id")
        if aid_err is not None:
            return {
                "agent_id": agent_id,
                "role": str(spec.get("role") or "subagent"),
                "status": "failed",
                "error": aid_err,
                "finished_at": _now_iso(),
            }
        rid_err = validate_safe_identifier(run_id, "run_id")
        if rid_err is not None:
            return {
                "agent_id": agent_id,
                "role": str(spec.get("role") or "subagent"),
                "status": "failed",
                "error": rid_err,
                "finished_at": _now_iso(),
            }
        role = str(spec.get("role") or "subagent")
        raw_prompt = str(spec.get("prompt") or "").strip()
        dir_path = str(spec.get("dir") or "").strip()
        writable = bool(spec.get("writable", False))
        timeout_min = float(spec.get("timeout_min") or self.settings.get("default_timeout_min", 15))
        timeout_sec = max(30.0, timeout_min * 60.0)

        model_plan = resolve_model_plan(
            task_type=spec.get("task_type"),
            prompt=raw_prompt,
            role=role,
            explicit_model=str(spec.get("model") or ""),
            with_arch_guide=False,
            settings=self.settings,
            execution_mode="chat",
        )
        exec_mode = infer_execution_mode(
            mode=spec.get("mode"),
            task_type=model_plan["task_type"],
            dir_path=dir_path,
            writable=writable,
            prompt=raw_prompt,
        )
        if exec_mode == "task":
            model_plan = resolve_model_plan(
                task_type=spec.get("task_type"),
                prompt=raw_prompt,
                role=role,
                explicit_model=str(spec.get("model") or ""),
                with_arch_guide=False,
                settings=self.settings,
                execution_mode="task",
            )

        record: Dict[str, Any] = {
            "agent_id": agent_id,
            "role": role,
            "task_type": model_plan["task_type"],
            "mode": exec_mode,
            "model_target": model_plan["primary"],
            "model_candidates": model_plan["candidate_chain"],
            "model_reason": model_plan["reason"],
            "writable": writable,
            "status": "running",
            "started_at": _now_iso(),
        }

        if exec_mode == "chat":
            prompt_text = build_subagent_prompt(
                role=role,
                prompt=raw_prompt,
                run_id=run_id,
                agent_id=agent_id,
                depth=next_depth,
                max_depth=max_depth,
                mode="chat",
            )
            pfile = self.state_dir / "prompts" / f"{run_id}_{agent_id}.txt"
            pfile.write_text(prompt_text, encoding="utf-8")

            def _call_chat() -> Dict[str, Any]:
                with self._inproc_window_lock:
                    with self._ui_dispatch_lock():
                        pass
                    return self.backend.run_temp_chat(
                        prompt_file=str(pfile),
                        model_candidates=model_plan["candidate_chain"],
                        timeout_sec=timeout_sec,
                        close_window=bool(self.settings.get("close_temp_chat_window_on_done", True)),
                    )

            res = self._run_with_rate_limit_retry(_call_chat)
            record["finished_at"] = _now_iso()
            record["retry_count"] = res.get("retry_count", 0)
            record["model_actual"] = res.get("model_actual") or model_plan["primary"]
            if res.get("ok"):
                record["status"] = "completed"
                record["result"] = str(res.get("response") or "").strip()
            else:
                record["status"] = "quota_exhausted" if res.get("quota_exhausted") else "failed"
                record["error"] = str(res.get("error") or "临时对话子代理执行失败")
            return record

        # -------- Task 模式子代理（跨进程复用槽位 + 安全门禁 + 可选 Git Worktree 隔离） --------
        target_dir = dir_path or os.getcwd()
        abs_target = str(Path(os.path.expanduser(target_dir)).resolve())
        mount_dir = str(spec.get("mount_dir") or "").strip()
        if not mount_dir:
            mount_dir = self._find_best_pool_mount(abs_target) or abs_target

        wt_info: Optional[Dict[str, Any]] = None
        effective_dir = abs_target
        if writable:
            git_root = find_git_root(abs_target)
            if git_root:
                wt_info = create_isolated_worktree(
                    repo_dir=abs_target,
                    mount_root=mount_dir,
                    run_id=run_id,
                    agent_id=agent_id,
                )
                if not wt_info.get("ok"):
                    record["status"] = "failed"
                    record["error"] = wt_info.get("error", "创建临时 git worktree 失败")
                    record["finished_at"] = _now_iso()
                    return record
                effective_dir = wt_info["effective_dir"]
                record["worktree"] = wt_info

        runs_base = (Path(mount_dir) / ".gemini-subagents" / "runs").resolve()
        result_dir = (runs_base / run_id / agent_id).resolve()
        if not _is_within_dir(runs_base, result_dir):
            record["status"] = "failed"
            record["error"] = "result_dir 超出允许的运行结果目录边界"
            record["finished_at"] = _now_iso()
            return record
        result_dir.mkdir(parents=True, exist_ok=True)
        result_file = result_dir / "result.md"
        if result_file.exists():
            result_file.unlink()

        prompt_text = build_subagent_prompt(
            role=role,
            prompt=raw_prompt,
            run_id=run_id,
            agent_id=agent_id,
            depth=next_depth,
            max_depth=max_depth,
            mode="task",
            result_file=str(result_file),
            work_dir=effective_dir,
            writable=writable,
        )
        pfile = self.state_dir / "prompts" / f"{run_id}_{agent_id}.txt"
        pfile.write_text(prompt_text, encoding="utf-8")

        conv_id = self._lease_task_slot(mount_dir, run_id, agent_id, wait_timeout=min(120.0, timeout_sec))
        if not conv_id:
            if wt_info and wt_info.get("ok"):
                record["worktree_cleanup"] = cleanup_worktree(
                    wt_info["repo_root"],
                    wt_info["worktree_path"],
                    branch_name=wt_info.get("branch"),
                )
            record["status"] = "failed"
            record["error"] = (
                f"目录 {mount_dir} 下没有可用任务槽位（请先运行 `gemini-subagent prepare-pool --dir {mount_dir} --count 6` 预建 6 槽位）"
            )
            record["finished_at"] = _now_iso()
            return record

        record["conv_id"] = conv_id
        record["result_path"] = str(result_file)

        try:
            def _dispatch_slot() -> Dict[str, Any]:
                with self._ui_dispatch_lock():
                    return self.backend.dispatch_task_slot(
                        conv_id=conv_id,
                        mount_dir=effective_dir,
                        prompt_file=str(pfile),
                        model_candidates=model_plan["candidate_chain"],
                    )

            disp = self._run_with_rate_limit_retry(_dispatch_slot)
            if not disp.get("ok"):
                should_evict = (
                    disp.get("conv_found") is False
                    or disp.get("code") == 18
                    or (
                        disp.get("code") == 13
                        and not disp.get("in_progress")
                        and not disp.get("confirmation_title")
                        and not disp.get("folder_bind_failed")
                    )
                )
                if should_evict:
                    ev_res = self.evict_pool_slot(conv_id, mount_dir=mount_dir)
                    record["slot_evicted"] = bool(ev_res.get("evicted"))
                if wt_info and wt_info.get("ok"):
                    record["worktree_cleanup"] = cleanup_worktree(
                        wt_info["repo_root"],
                        wt_info["worktree_path"],
                        branch_name=wt_info.get("branch"),
                    )
                if disp.get("code") is not None:
                    record["code"] = disp.get("code")
                record["status"] = "quota_exhausted" if disp.get("quota_exhausted") else "failed"
                record["error"] = str(disp.get("error") or "任务槽位派发失败")
                record["finished_at"] = _now_iso()
                return record

            record["model_actual"] = disp.get("model_actual") or model_plan["primary"]
            baseline_text = str(disp.get("last_assistant_text") or "").strip()

            poll_interval = float(self.settings.get("task_poll_interval_sec", 2.0))
            deadline = time.monotonic() + timeout_sec
            safety_events: List[Dict[str, Any]] = []
            blocked_by_safety: Optional[Dict[str, Any]] = None
            saw_in_progress = False
            consecutive_poll_errors = 0

            while time.monotonic() < deadline:
                if result_file.is_file():
                    content = result_file.read_text(encoding="utf-8", errors="replace")
                    raw_lines = content.splitlines()
                    last_non_empty_idx = -1
                    for idx_ln in range(len(raw_lines) - 1, -1, -1):
                        if raw_lines[idx_ln].strip():
                            last_non_empty_idx = idx_ln
                            break
                    if last_non_empty_idx >= 0 and raw_lines[last_non_empty_idx].strip() == "DONE":
                        body = "\n".join(raw_lines[:last_non_empty_idx]).strip()
                        record["status"] = "completed"
                        record["result"] = body
                        break

                with self._ui_dispatch_lock(apply_jitter=False):
                    poll_res = self.backend.poll_task_slot(conv_id=conv_id, approve_verified_card=False)

                if not poll_res.get("ok"):
                    consecutive_poll_errors += 1
                    err_code = poll_res.get("code")
                    if err_code in (10, 11, 12, 13, 15, 18) or consecutive_poll_errors >= 3:
                        record["status"] = "failed"
                        if err_code in (13, 18):
                            ev_res = self.evict_pool_slot(conv_id, mount_dir=mount_dir)
                            record["slot_evicted"] = bool(ev_res.get("evicted"))
                        if err_code == 18:
                            record["code"] = 18
                            record["error"] = str(poll_res.get("error") or "Gemini.app 服务端回合错误 (code=18)")
                        else:
                            if err_code is not None:
                                record["code"] = err_code
                            record["error"] = f"任务槽位轮询失败: {poll_res.get('error') or f'code={err_code}'}"
                        break
                    self.sleep_fn(poll_interval)
                    continue

                consecutive_poll_errors = 0
                if poll_res.get("conv_found") is False:
                    ev_res = self.evict_pool_slot(conv_id, mount_dir=mount_dir)
                    record["slot_evicted"] = bool(ev_res.get("evicted"))
                    record["status"] = "failed"
                    record["error"] = f"任务槽位 {conv_id} 在侧边栏中已丢失，提前终止轮询"
                    break

                if poll_res.get("quota_exhausted"):
                    record["status"] = "quota_exhausted"
                    record["error"] = "Gemini App 已触发用量限额横幅"
                    break

                if poll_res.get("rate_limited"):
                    record["status"] = "failed"
                    record["rate_limited"] = True
                    record["error"] = "Gemini App 任务槽位触发短时间限流（Too many requests）"
                    break

                if poll_res.get("in_progress") or poll_res.get("needs_attention"):
                    saw_in_progress = True

                if poll_res.get("needs_attention"):
                    card_title = str(poll_res.get("confirmation_title") or "")
                    card_body = str(poll_res.get("confirmation_body") or "")
                    card_truncated = bool(poll_res.get("confirmation_truncated", False))
                    card_sha = str(
                        poll_res.get("confirmation_sha256")
                        or compute_card_fingerprint(card_title, card_body)
                    )
                    card_allowed_roots = [str(result_dir)]
                    if wt_info and wt_info.get("worktree_path"):
                        card_allowed_roots.append(str(wt_info["worktree_path"]))
                    verdict = audit_confirmation_card(
                        card_title=card_title,
                        card_body=card_body,
                        workspace_root=effective_dir,
                        allowed_roots=card_allowed_roots,
                        settings=self.settings,
                        body_truncated=card_truncated,
                        writable=writable,
                        write_allowed_roots=[str(result_dir)] if not writable else None,
                    )
                    safety_events.append(
                        {
                            "at": _now_iso(),
                            "card_title": card_title,
                            "card_sha256": card_sha,
                            "decision": verdict["decision"],
                            "risk_level": verdict["risk_level"],
                            "reason": verdict["reason"],
                        }
                    )
                    if verdict["decision"] == "allow":
                        with self._ui_dispatch_lock(apply_jitter=False):
                            try:
                                approve_res = self.backend.poll_task_slot(
                                    conv_id=conv_id,
                                    approve_verified_card=True,
                                    expected_card_sha256=card_sha,
                                )
                            except TypeError:
                                approve_res = self.backend.poll_task_slot(conv_id=conv_id, approve_verified_card=True)
                        if isinstance(approve_res, dict):
                            safety_events[-1]["approved_tool"] = approve_res.get("approved_tool")
                    else:
                        blocked_by_safety = verdict
                        record["status"] = "needs_human_review"
                        record["error"] = f"安全门禁拦截确认卡（{verdict['decision']}）: {verdict['reason']}"
                        break

                if poll_res.get("ok") and not poll_res.get("in_progress") and not poll_res.get("needs_attention"):
                    if result_file.is_file():
                        content = result_file.read_text(encoding="utf-8", errors="replace").strip()
                        if content:
                            record["status"] = "completed_without_done_marker"
                            record["result"] = content
                            break
                    fallback_txt = str(poll_res.get("last_assistant_text") or "").strip()
                    if fallback_txt and (saw_in_progress or fallback_txt != baseline_text):
                        record["status"] = "completed_from_ax_fallback"
                        record["result"] = fallback_txt
                        break

                self.sleep_fn(poll_interval)
            else:
                record["status"] = "timeout"
                record["error"] = f"子代理运行超过 {timeout_min} 分钟未完成"
                if result_file.is_file():
                    record["partial_result"] = result_file.read_text(encoding="utf-8", errors="replace")

            if safety_events:
                record["safety_events"] = safety_events
            if blocked_by_safety:
                record["safety_block"] = blocked_by_safety

            if wt_info and wt_info.get("ok"):
                diff_data = collect_worktree_diff(
                    wt_info["worktree_path"],
                    base_commit=wt_info.get("base_commit"),
                )
                record["git_diff"] = diff_data
                if diff_data.get("ok") and not diff_data.get("has_changes"):
                    record["worktree_cleanup"] = cleanup_worktree(
                        wt_info["repo_root"],
                        wt_info["worktree_path"],
                        branch_name=wt_info.get("branch"),
                    )

            record["finished_at"] = _now_iso()
            return record
        finally:
            self._release_task_slot(conv_id, run_id=run_id, agent_id=agent_id)

    def _launch_async_run(
        self,
        kind: str,
        worker_fn: Callable[[str, Dict[str, Any]], None],
        wait_seconds: float,
        background: bool,
        meta: Optional[Dict[str, Any]] = None,
        run_id_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        run_id = run_id_override or f"gsub-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        rid_err = validate_safe_identifier(run_id, "run_id")
        if rid_err is not None:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": rid_err}
        run_state: Dict[str, Any] = {
            "ok": True,
            "run_id": run_id,
            "kind": kind,
            "status": "running",
            "worker_pid": os.getpid(),
            "created_at": _now_iso(),
            "finished_at": None,
            "agents": [],
            **(meta or {}),
        }
        ev = threading.Event()
        with self._mem_lock:
            self._active_runs[run_id] = run_state
            self._run_events[run_id] = ev
        self._snapshot_and_persist(run_state)

        def _runner() -> None:
            try:
                worker_fn(run_id, run_state)
            except Exception as exc:
                with self._mem_lock:
                    run_state["ok"] = False
                    run_state["status"] = "failed"
                    run_state["error"] = f"调度异常: {exc}"
            finally:
                with self._mem_lock:
                    run_state["finished_at"] = _now_iso()
                self._snapshot_and_persist(run_state)
                ev.set()
                self._prune_finished_in_memory_runs()

        th = threading.Thread(target=_runner, name=f"run-{run_id}", daemon=True)
        th.start()

        if not background and wait_seconds > 0:
            cap = min(float(wait_seconds), float(self.settings.get("mcp_wait_seconds_max", 165)))
            ev.wait(timeout=cap)

        return self.get_run_status(run_id, wait_seconds=0.0)

    def spawn_subagent(
        self,
        prompt: str,
        role: str = "subagent",
        task_type: str = "auto",
        mode: str = "auto",
        model: str = "",
        dir_path: str = "",
        writable: bool = False,
        timeout_min: Optional[float] = None,
        wait_seconds: float = 145.0,
        background: bool = False,
        explicit_depth: Optional[int] = None,
        run_id_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not (prompt or "").strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "prompt 不能为空"}

        guard = check_recursion_guard(prompt=prompt, settings=self.settings, explicit_depth=explicit_depth)
        if not guard["ok"]:
            return guard

        spec = {
            "agent_id": "ag-1",
            "role": role,
            "prompt": prompt,
            "task_type": task_type,
            "mode": mode,
            "model": model,
            "dir": dir_path,
            "writable": writable,
            "timeout_min": timeout_min or self.settings.get("default_timeout_min", 15),
        }

        def _work(run_id: str, state: Dict[str, Any]) -> None:
            res = self._execute_single_agent(run_id, spec, guard["next_depth"], guard["max_depth"])
            with self._mem_lock:
                state["agents"] = [res]
                state["status"] = res["status"]
                state["ok"] = res["status"] in ("completed", "completed_without_done_marker", "completed_from_ax_fallback")

        return self._launch_async_run(
            "single",
            _work,
            wait_seconds=wait_seconds,
            background=background,
            run_id_override=run_id_override,
        )

    def spawn_parallel(
        self,
        tasks: List[Dict[str, Any]],
        max_concurrency: Optional[int] = None,
        wait_seconds: float = 145.0,
        background: bool = False,
        explicit_depth: Optional[int] = None,
        run_id_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(tasks, list) or not tasks:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "tasks 列表不能为空"}

        for idx, t in enumerate(tasks, start=1):
            if not isinstance(t, dict) or not str(t.get("prompt") or "").strip():
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"第 {idx} 个并行子任务的 prompt 不能为空"}
            if t.get("agent_id") is not None:
                aid_err = validate_safe_identifier(t.get("agent_id"), f"tasks[{idx}].agent_id")
                if aid_err is not None:
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": aid_err}
            guard = check_recursion_guard(
                prompt=str(t.get("prompt") or ""),
                settings=self.settings,
                explicit_depth=explicit_depth,
            )
            if not guard["ok"]:
                return guard

        guard = check_recursion_guard(settings=self.settings, explicit_depth=explicit_depth)
        workers = max(1, min(self.max_concurrency, int(max_concurrency or self.max_concurrency)))

        normalized: List[Dict[str, Any]] = []
        for idx, t in enumerate(tasks, start=1):
            item = dict(t)
            item.setdefault("agent_id", f"ag-{idx}")
            item.setdefault("role", f"worker-{idx}")
            normalized.append(item)

        def _work(run_id: str, state: Dict[str, Any]) -> None:
            results: List[Optional[Dict[str, Any]]] = [None] * len(normalized)
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                fut_map = {
                    ex.submit(self._execute_single_agent, run_id, item, guard["next_depth"], guard["max_depth"]): i
                    for i, item in enumerate(normalized)
                }
                for fut in concurrent.futures.as_completed(fut_map):
                    idx = fut_map[fut]
                    try:
                        results[idx] = fut.result()
                    except Exception as exc:
                        results[idx] = {
                            "agent_id": normalized[idx]["agent_id"],
                            "role": normalized[idx]["role"],
                            "status": "failed",
                            "error": str(exc),
                        }
                    with self._mem_lock:
                        state["agents"] = [r for r in results if r is not None]
                    self._snapshot_and_persist(state)

            final_agents = [r for r in results if r is not None]
            ok_states = {"completed", "completed_without_done_marker", "completed_from_ax_fallback"}
            ok_cnt = sum(1 for a in final_agents if a.get("status") in ok_states)
            with self._mem_lock:
                state["agents"] = final_agents
                state["completed_count"] = ok_cnt
                state["total_count"] = len(final_agents)
                if ok_cnt == len(final_agents):
                    state["status"] = "completed"
                    state["ok"] = True
                elif ok_cnt > 0:
                    state["status"] = "partial_completed"
                    state["ok"] = True
                else:
                    state["status"] = "failed"
                    state["ok"] = False

        return self._launch_async_run(
            "parallel",
            _work,
            wait_seconds=wait_seconds,
            background=background,
            meta={"max_concurrency": workers, "total_count": len(normalized)},
            run_id_override=run_id_override,
        )

    def spawn_code_pair(
        self,
        prompt: str,
        dir_path: str,
        writable: bool = True,
        timeout_min: Optional[float] = None,
        wait_seconds: float = 145.0,
        background: bool = False,
        explicit_depth: Optional[int] = None,
        run_id_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """代码专项双阶流水线：Carbon High 前置架构指导 -> Neon 独立 worktree 编码落地与自测。"""
        if not (prompt or "").strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "prompt 不能为空"}
        if not (dir_path or "").strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "dir 不能为空"}

        guard = check_recursion_guard(prompt=prompt, settings=self.settings, explicit_depth=explicit_depth)
        if not guard["ok"]:
            return guard

        plan = resolve_model_plan(task_type="code", prompt=prompt, with_arch_guide=True, settings=self.settings)

        def _work(run_id: str, state: Dict[str, Any]) -> None:
            arch_spec = {
                "agent_id": "arch-advisor",
                "role": "Carbon 架构指导官",
                "task_type": "deep-review",
                "mode": "chat",
                "model": plan["arch_advisor"],
                "prompt": (
                    "你正在为即将执行的 Neon 编码子代理提供前置架构指导。\n"
                    f"目标工程目录：{dir_path}\n"
                    "请输出精炼可执行的架构蓝图，包含：\n"
                    "1. 模块与文件改动边界（避免过度设计）；\n"
                    "2. 核心接口签名与数据结构契约；\n"
                    "3. 关键边界条件与必须覆盖的验证测试点。\n\n"
                    f"【原始开发任务】\n{prompt}"
                ),
                "timeout_min": min(10.0, float(timeout_min or 15.0)),
            }
            arch_res = self._execute_single_agent(run_id, arch_spec, guard["next_depth"], guard["max_depth"])
            with self._mem_lock:
                state["agents"] = [arch_res]
            self._snapshot_and_persist(state)

            arch_text = str(arch_res.get("result") or "")
            coder_prompt = (
                "请严格参考以下由 Carbon 架构指导官输出的架构蓝图，在分配给你的工作目录中完成代码实现与自动化测试验证：\n\n"
                f"=== Carbon 架构指导 ===\n{arch_text or '(架构阶段未产出正文，请按最佳实践稳健实现)'}\n\n"
                f"=== 原始开发任务 ===\n{prompt}"
            )
            code_spec = {
                "agent_id": "neon-coder",
                "role": "Neon 代码实现专员",
                "task_type": "code",
                "mode": "task",
                "model": plan["primary"],
                "dir": dir_path,
                "writable": writable,
                "prompt": coder_prompt,
                "timeout_min": timeout_min or self.settings.get("default_timeout_min", 15),
            }
            code_res = self._execute_single_agent(run_id, code_spec, guard["next_depth"], guard["max_depth"])
            ok_states = {"completed", "completed_without_done_marker", "completed_from_ax_fallback"}
            with self._mem_lock:
                state["agents"] = [arch_res, code_res]
                state["status"] = code_res["status"]
                state["ok"] = code_res["status"] in ok_states

        return self._launch_async_run(
            "code_pair",
            _work,
            wait_seconds=wait_seconds,
            background=background,
            meta={"arch_model": plan["arch_advisor"], "coder_model": plan["primary"]},
            run_id_override=run_id_override,
        )

    def spawn_review_cluster(
        self,
        target: str,
        dir_path: str = "",
        perspectives: Optional[List[str]] = None,
        mode: str = "auto",
        timeout_min: Optional[float] = None,
        wait_seconds: float = 145.0,
        background: bool = False,
        explicit_depth: Optional[int] = None,
        run_id_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """深审专项：固定 Carbon High 多视角并行盲审子代理集群（最多 6 路）。"""
        if not (target or "").strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "target 不能为空"}
        if perspectives is not None:
            if not isinstance(perspectives, list) or not all(isinstance(p, str) for p in perspectives):
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": "perspectives 必须是字符串数组"}
            perspectives = [p.strip() for p in perspectives if p.strip()]
        plan = resolve_model_plan(task_type="deep-review", prompt=target, settings=self.settings)

        tasks: List[Dict[str, Any]] = []
        if perspectives:
            for idx, p in enumerate(perspectives[: self.max_concurrency], start=1):
                tasks.append(
                    {
                        "agent_id": f"reviewer-{idx}",
                        "role": f"Carbon 审校官({p})",
                        "task_type": "deep-review",
                        "mode": "task" if (mode == "task" or (mode == "auto" and bool(dir_path))) else "chat",
                        "model": plan["primary"],
                        "dir": dir_path,
                        "writable": False,
                        "timeout_min": timeout_min or self.settings.get("default_timeout_min", 15),
                        "prompt": (
                            f"请仅从【{p}】视角对以下目标执行独立深度盲审。"
                            "只报告真实可复现的缺陷或契约风险，禁止将正常能力边界误报为 Bug。\n\n"
                            f"审查目标：\n{target}"
                        ),
                    }
                )
        else:
            for preset in DEFAULT_REVIEW_PERSPECTIVES:
                tasks.append(
                    {
                        "agent_id": f"reviewer-{preset['name']}",
                        "role": f"Carbon {preset['title']}",
                        "task_type": "deep-review",
                        "mode": "task" if (mode == "task" or (mode == "auto" and bool(dir_path))) else "chat",
                        "model": plan["primary"],
                        "dir": dir_path,
                        "writable": False,
                        "timeout_min": timeout_min or self.settings.get("default_timeout_min", 15),
                        "prompt": (
                            f"角色：{preset['title']}\n关注焦点：{preset['focus']}\n"
                            "请给出结构化结论（VERDICT: APPROVE / REQUEST_CHANGES + 分级缺陷清单与具体证据）。\n\n"
                            f"审查目标：\n{target}"
                        ),
                    }
                )

        return self.spawn_parallel(
            tasks=tasks,
            max_concurrency=min(len(tasks), self.max_concurrency),
            wait_seconds=wait_seconds,
            background=background,
            explicit_depth=explicit_depth,
            run_id_override=run_id_override,
        )

    def apply_agent_worktree(self, run_id: str, agent_id: str, cleanup: bool = True) -> Dict[str, Any]:
        for val, fname in ((run_id, "run_id"), (agent_id, "agent_id")):
            err = validate_safe_identifier(val, fname)
            if err is not None:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": err}
        run_data = self.get_run_status(run_id)
        if not run_data.get("ok") and not run_data.get("agents"):
            return run_data
        for ag in run_data.get("agents", []):
            if ag.get("agent_id") == agent_id:
                wt = ag.get("worktree")
                if not isinstance(wt, dict) or not wt.get("worktree_path"):
                    return {"ok": False, "error": f"子代理 {agent_id} 未关联临时 worktree"}
                if "/.gemini-subagents/worktrees/" not in str(wt["worktree_path"]).replace("\\", "/"):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "worktree 路径不符合受管隔离目录规范"}
                return apply_worktree_changes(
                    repo_root=wt["repo_root"],
                    wt_path=wt["worktree_path"],
                    branch_name=wt.get("branch"),
                    cleanup=cleanup,
                    base_commit=wt.get("base_commit"),
                )
        return {"ok": False, "error": f"在 run_id={run_id} 中未找到 agent_id={agent_id}"}

    def clean_agent_worktree(self, run_id: str, agent_id: str) -> Dict[str, Any]:
        for val, fname in ((run_id, "run_id"), (agent_id, "agent_id")):
            err = validate_safe_identifier(val, fname)
            if err is not None:
                return {"ok": False, "code": "INVALID_ARGUMENT", "error": err}
        run_data = self.get_run_status(run_id)
        if not run_data.get("ok") and not run_data.get("agents"):
            return run_data
        for ag in run_data.get("agents", []):
            if ag.get("agent_id") == agent_id:
                wt = ag.get("worktree")
                if not isinstance(wt, dict) or not wt.get("worktree_path"):
                    return {"ok": True, "message": "无待清理 worktree"}
                if "/.gemini-subagents/worktrees/" not in str(wt["worktree_path"]).replace("\\", "/"):
                    return {"ok": False, "code": "INVALID_ARGUMENT", "error": "worktree 路径不符合受管隔离目录规范"}
                return cleanup_worktree(
                    repo_root=wt["repo_root"],
                    wt_path=wt["worktree_path"],
                    branch_name=wt.get("branch"),
                )
        return {"ok": False, "error": f"在 run_id={run_id} 中未找到 agent_id={agent_id}"}
