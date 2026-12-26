import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from lib.orchestrator import LEAF_MARKER, SubagentOrchestrator
from lib.safety_gate import compute_card_fingerprint
from lib.worktree_manager import apply_worktree_changes, collect_worktree_diff, create_isolated_worktree


class MockAxBackend:
    """可编程模拟 AX 后端：追踪并发峰值、限流重试、安全确认卡审批及 worktree 写入。"""

    def __init__(self, fail_rate_limit_times: int = 0, task_card_mode: str = "safe") -> None:
        self.lock = threading.Lock()
        self.active_chat = 0
        self.peak_chat = 0
        self.chat_calls: List[Dict[str, Any]] = []
        self.task_calls: List[Dict[str, Any]] = []
        self.approved_cards: List[str] = []
        self.fail_rate_limit_times = fail_rate_limit_times
        self.rl_failures_emitted = 0
        self.task_card_mode = task_card_mode
        self._slot_state: Dict[str, Dict[str, Any]] = {}

    def check(self) -> Dict[str, Any]:
        return {"ok": True, "code": 0, "app_installed": True, "ax_trusted": True, "current_model": "Carbon 高"}

    def run_temp_chat(
        self,
        prompt_file: str,
        model_candidates: List[str],
        timeout_sec: float,
        close_window: bool = True,
    ) -> Dict[str, Any]:
        prompt = Path(prompt_file).read_text(encoding="utf-8")
        with self.lock:
            if self.rl_failures_emitted < self.fail_rate_limit_times:
                self.rl_failures_emitted += 1
                return {"ok": False, "code": 19, "rate_limited": True, "error": "Too many requests"}
            self.active_chat += 1
            self.peak_chat = max(self.peak_chat, self.active_chat)
            self.chat_calls.append({"model_candidates": list(model_candidates), "prompt": prompt})

        try:
            time.sleep(0.06)
            return {
                "ok": True,
                "code": 0,
                "model_actual": model_candidates[0] if model_candidates else "Neon",
                "response": f"MOCK_CHAT_OK[{model_candidates[0] if model_candidates else 'default'}]",
            }
        finally:
            with self.lock:
                self.active_chat -= 1

    def dispatch_task_slot(
        self,
        conv_id: str,
        mount_dir: str,
        prompt_file: str,
        model_candidates: List[str],
    ) -> Dict[str, Any]:
        prompt = Path(prompt_file).read_text(encoding="utf-8")
        m_res = re.search(r"写入绝对路径 `([^`]+)`", prompt)
        m_dir = re.search(r"【工作目录】([^（\n]+)", prompt)
        result_path = m_res.group(1) if m_res else ""
        work_dir = m_dir.group(1).strip() if m_dir else ""
        with self.lock:
            self.task_calls.append({"conv_id": conv_id, "model_candidates": list(model_candidates), "work_dir": work_dir})
            self._slot_state[conv_id] = {
                "result_path": result_path,
                "work_dir": work_dir,
                "card_pending": self.task_card_mode in ("safe", "dangerous"),
                "card_mode": self.task_card_mode,
            }
        return {"ok": True, "code": 0, "model_actual": model_candidates[0] if model_candidates else "Neon"}

    def poll_task_slot(
        self,
        conv_id: str,
        approve_verified_card: bool = False,
        expected_card_sha256: str = "",
    ) -> Dict[str, Any]:
        with self.lock:
            st = self._slot_state.get(conv_id, {})
            safe_title = '要运行“run_command”吗？'
            safe_body = f"python3 -m unittest discover -s {st.get('work_dir', '')}"
            safe_sha = compute_card_fingerprint(safe_title, safe_body)

            if approve_verified_card:
                if expected_card_sha256 and expected_card_sha256 != safe_sha:
                    return {"ok": True, "in_progress": True, "needs_attention": True, "approved_tool": None}
                self.approved_cards.append(conv_id)
                st["card_pending"] = False
                work_dir = st.get("work_dir", "")
                if work_dir and Path(work_dir).is_dir():
                    (Path(work_dir) / "feature.py").write_text("def greet() -> str:\n    return 'hello from neon'\n", encoding="utf-8")
                rp = st.get("result_path", "")
                if rp:
                    # 刻意在 DONE 后保留多余尾空行以验证 F-12 精准剥离 DONE
                    Path(rp).write_text("实现完成并通过测试。\nDONE\n\n", encoding="utf-8")
                return {"ok": True, "in_progress": False, "needs_attention": False, "approved_tool": "run_command"}

            if st.get("card_pending"):
                if st["card_mode"] == "safe":
                    return {
                        "ok": True,
                        "in_progress": True,
                        "needs_attention": True,
                        "confirmation_title": safe_title,
                        "confirmation_body": safe_body,
                        "confirmation_sha256": safe_sha,
                    }
                if st["card_mode"] == "dangerous":
                    return {
                        "ok": True,
                        "in_progress": True,
                        "needs_attention": True,
                        "confirmation_title": '要运行“run_command”吗？',
                        "confirmation_body": "rm -rf /Applications/Gemini.app",
                    }
            return {"ok": True, "in_progress": False, "needs_attention": False}


def _init_temp_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)


class TestWorktreeAndOrchestrator(unittest.TestCase):
    def _make_settings(self, state_dir: str) -> Dict[str, Any]:
        return {
            "max_concurrency": 6,
            "max_depth": 1,
            "dispatch_jitter_sec": [0.0, 0.0],
            "rate_limit_backoff_sec": [0.01, 0.02, 0.03],
            "task_poll_interval_sec": 0.02,
            "default_timeout_min": 1,
            "mcp_wait_seconds_max": 30,
            "state_dir": state_dir,
            "safety_gate": {"auto_approve_enabled": True},
        }

    def test_6_way_parallel_and_queue_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = MockAxBackend()
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=backend, sleep_fn=lambda _: None)
            tasks = [{"role": f"researcher-{i}", "task_type": "deep-research", "mode": "chat", "prompt": f"调研主题 {i}"} for i in range(8)]
            res = orch.spawn_parallel(tasks=tasks, max_concurrency=6, wait_seconds=10)
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["completed_count"], 8)
            # v1.2.0 单主窗口架构下，多线程 chat 任务通过进程内主窗口锁严格串行排队无重叠
            self.assertEqual(backend.peak_chat, 1)
            for call in backend.chat_calls:
                self.assertEqual(call["model_candidates"][0], "Carbon High")
                self.assertIn(LEAF_MARKER, call["prompt"])

    def test_rate_limit_exponential_backoff_recovers(self) -> None:
        slept: List[float] = []
        with tempfile.TemporaryDirectory() as tmp:
            backend = MockAxBackend(fail_rate_limit_times=2)
            orch = SubagentOrchestrator(
                settings=self._make_settings(tmp),
                backend=backend,
                sleep_fn=lambda s: slept.append(s),
            )
            res = orch.spawn_subagent(prompt="润色文案降AI率", task_type="writing", mode="chat", wait_seconds=10)
            self.assertTrue(res["ok"])
            self.assertEqual(res["agents"][0]["model_target"], "Hydrogen")
            self.assertEqual(res["agents"][0]["retry_count"], 2)
            self.assertEqual(len(slept), 2)
            self.assertLess(slept[0], slept[1])

    def test_recursion_guard_blocks_leaf_marker_and_depth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=MockAxBackend())
            r1 = orch.spawn_subagent(prompt=f"{LEAF_MARKER} depth=1/1] 试图嵌套派生", wait_seconds=5)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["code"], "RECURSION_BLOCKED")

            r2 = orch.spawn_subagent(prompt="正常任务", explicit_depth=1, wait_seconds=5)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["code"], "RECURSION_BLOCKED")

    def test_code_pair_worktree_isolation_safe_card_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            repo_dir = mount_root / "demo-repo"
            state_dir = Path(tmp) / "state"
            _init_temp_git_repo(repo_dir)

            backend = MockAxBackend(task_card_mode="safe")
            orch = SubagentOrchestrator(
                settings=self._make_settings(str(state_dir)),
                backend=backend,
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(str(mount_root), [f"sidebar.conversation.slot-{i}" for i in range(6)])

            res = orch.spawn_code_pair(prompt="新增 feature.py 打招呼函数", dir_path=str(repo_dir), wait_seconds=15)
            self.assertTrue(res["ok"], msg=str(res))
            self.assertEqual(len(res["agents"]), 2)
            arch_ag, code_ag = res["agents"][0], res["agents"][1]

            self.assertEqual(arch_ag["model_target"], "Carbon High")
            self.assertEqual(code_ag["model_target"], "Neon")
            self.assertEqual(code_ag["model_candidates"], ["Neon", "Carbon"])
            self.assertEqual(code_ag["result"], "实现完成并通过测试。")
            self.assertEqual(len(backend.approved_cards), 1)
            self.assertFalse((repo_dir / "feature.py").exists())
            self.assertTrue(code_ag["git_diff"]["has_changes"])
            self.assertIn("hello from neon", code_ag["git_diff"]["diff"])
            wt_path = code_ag["worktree"]["worktree_path"]
            self.assertTrue(wt_path.startswith(str(mount_root.resolve())))

            applied = orch.apply_agent_worktree(res["run_id"], "neon-coder", cleanup=True)
            self.assertTrue(applied["ok"], msg=str(applied))
            self.assertTrue(applied["applied"])
            self.assertTrue((repo_dir / "feature.py").is_file())
            self.assertFalse(Path(wt_path).exists())

    def test_dangerous_confirmation_card_is_blocked_never_approved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            repo_dir = mount_root / "demo-repo"
            state_dir = Path(tmp) / "state"
            _init_temp_git_repo(repo_dir)

            backend = MockAxBackend(task_card_mode="dangerous")
            orch = SubagentOrchestrator(
                settings=self._make_settings(str(state_dir)),
                backend=backend,
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(str(mount_root), ["sidebar.conversation.slot-0"])

            res = orch.spawn_subagent(
                prompt="清理系统目录",
                task_type="code",
                mode="task",
                dir_path=str(repo_dir),
                writable=False,
                wait_seconds=10,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["agents"][0]["status"], "needs_human_review")
            self.assertEqual(backend.approved_cards, [])
            self.assertEqual(res["agents"][0]["safety_block"]["decision"], "block")

    def test_review_cluster_uses_carbon_high_cluster(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backend = MockAxBackend()
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=backend, sleep_fn=lambda _: None)
            res = orch.spawn_review_cluster(target="审查 PR #42 的鉴权与并发实现", wait_seconds=10)
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["agents"]), 3)
            for ag in res["agents"]:
                self.assertEqual(ag["model_target"], "Carbon High")

    def test_cross_process_slot_lease_recovers_dead_pid_orphan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount_dir = str((Path(tmp) / "mount").resolve())
            Path(mount_dir).mkdir(parents=True, exist_ok=True)
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=MockAxBackend(), sleep_fn=lambda _: None)
            orch.register_pool_slots(mount_dir, ["sidebar.conversation.only-slot"])

            # 写入一个不存在的死进程 PID 占用唯一槽位，验证自动回收
            leases_path = Path(tmp) / "slot_leases.json"
            leases_path.write_text(
                json.dumps({"sidebar.conversation.only-slot": {"pid": 99999999, "run_id": "dead-run", "agent_id": "dead-ag"}}),
                encoding="utf-8",
            )
            leased = orch._lease_task_slot(mount_dir, "run-live", "ag-live", wait_timeout=2.0)
            self.assertEqual(leased, "sidebar.conversation.only-slot")
            orch._release_task_slot(leased, run_id="run-live", agent_id="ag-live")

    def test_stale_running_status_recovers_when_worker_pid_dead(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=MockAxBackend())
            run_file = Path(tmp) / "runs" / "gsub-stale-001.json"
            run_file.write_text(
                json.dumps({"ok": True, "run_id": "gsub-stale-001", "status": "running", "worker_pid": 99999999, "agents": []}),
                encoding="utf-8",
            )
            st = orch.get_run_status("gsub-stale-001")
            self.assertFalse(st["ok"])
            self.assertEqual(st["status"], "failed")
            self.assertIn("已退出", st["error"])

    def test_cli_detached_background_worker_completes_after_parent_exits(self) -> None:
        cli_bin = str(PLUGIN_ROOT / "bin" / "gemini-subagent")
        with tempfile.TemporaryDirectory() as tmp:
            fake_ax = Path(tmp) / "fake_ax.py"
            fake_ax.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys, time\n"
                "time.sleep(0.15)\n"
                "print(json.dumps({'ok': True, 'code': 0, 'model_actual': 'Hydrogen', 'response': 'BG_WORKER_DONE'}))\n",
                encoding="utf-8",
            )
            fake_ax.chmod(fake_ax.stat().st_mode | stat.S_IEXEC)

            env = dict(os.environ)
            env["GEMINI_SUBAGENT_STATE_DIR"] = tmp
            env["GEMINI_SUBAGENT_AX_BIN"] = str(fake_ax)

            cp = subprocess.run(
                [sys.executable, cli_bin, "dispatch", "--task-type", "writing", "--mode", "chat", "--prompt", "润色短句", "--background"],
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            init_data = json.loads(cp.stdout)
            self.assertEqual(init_data["status"], "running")
            self.assertTrue(init_data.get("worker_pid"))
            run_id = init_data["run_id"]

            # 轮询等待脱离会话的后台子进程完成后落盘
            final_data: Dict[str, Any] = {}
            for _ in range(40):
                cp2 = subprocess.run(
                    [sys.executable, cli_bin, "status", "--run-id", run_id],
                    text=True,
                    capture_output=True,
                    env=env,
                    check=True,
                )
                final_data = json.loads(cp2.stdout)
                if final_data.get("status") != "running":
                    break
                time.sleep(0.1)

            self.assertEqual(final_data.get("status"), "completed", msg=str(final_data))
            self.assertEqual(final_data["agents"][0]["result"], "BG_WORKER_DONE")

    def test_sha256_repo_worktree_captures_committed_and_untracked_changes(self) -> None:
        # 检查当前 git 是否支持 SHA-256 对象格式
        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            repo_dir = mount_root / "sha256-repo"
            repo_dir.mkdir(parents=True, exist_ok=True)
            init_cp = subprocess.run(
                ["git", "init", "--object-format=sha256", "-b", "main", "-q"],
                cwd=str(repo_dir),
                text=True,
                capture_output=True,
            )
            if init_cp.returncode != 0:
                self.skipTest(f"当前 git 不支持 --object-format=sha256: {init_cp.stderr}")

            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_dir), check=True)
            (repo_dir / "README.md").write_text("# SHA256 Repo\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo_dir), check=True)

            wt = create_isolated_worktree(str(repo_dir), str(mount_root), "run-sha256", "ag-1")
            self.assertTrue(wt["ok"], msg=str(wt))
            self.assertEqual(len(wt["base_commit"]), 64)

            wt_path = Path(wt["worktree_path"])
            # 模拟子代理在 worktree 内自行 commit 了一项改动，并额外新增了未追踪文件
            (wt_path / "committed.py").write_text("VALUE = 42\n", encoding="utf-8")
            subprocess.run(["git", "add", "committed.py"], cwd=str(wt_path), check=True)
            subprocess.run(["git", "commit", "-q", "-m", "subagent self commit"], cwd=str(wt_path), check=True)
            (wt_path / "untracked.py").write_text("EXTRA = True\n", encoding="utf-8")

            diff = collect_worktree_diff(str(wt_path), base_commit=wt["base_commit"])
            self.assertTrue(diff["ok"])
            self.assertTrue(diff["has_changes"])
            self.assertIn("VALUE = 42", diff["diff"])
            self.assertIn("EXTRA = True", diff["diff"])

            applied = apply_worktree_changes(
                repo_root=wt["repo_root"],
                wt_path=wt["worktree_path"],
                branch_name=wt["branch"],
                cleanup=True,
                base_commit=wt["base_commit"],
            )
            self.assertTrue(applied["ok"], msg=str(applied))
            self.assertTrue(applied["applied"])
            self.assertTrue((repo_dir / "committed.py").is_file())
            self.assertTrue((repo_dir / "untracked.py").is_file())
            self.assertFalse(wt_path.exists())

    def test_empty_prompt_rejected_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=MockAxBackend())
            r1 = orch.spawn_subagent(prompt="   ")
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["code"], "INVALID_ARGUMENT")
            r2 = orch.spawn_parallel(tasks=[{"prompt": ""}])
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["code"], "INVALID_ARGUMENT")
            r3 = orch.spawn_code_pair(prompt="hi", dir_path="")
            self.assertFalse(r3["ok"])
            self.assertEqual(r3["code"], "INVALID_ARGUMENT")
            r4 = orch.spawn_review_cluster(target="  ")
            self.assertFalse(r4["ok"])
            self.assertEqual(r4["code"], "INVALID_ARGUMENT")
            # F-11: perspectives 为字符串而非数组时应直接拒绝
            r5 = orch.spawn_review_cluster(target="审查", perspectives="security")  # type: ignore[arg-type]
            self.assertFalse(r5["ok"])
            self.assertEqual(r5["code"], "INVALID_ARGUMENT")

    def test_f01_run_id_and_agent_id_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret_creds.json"
            secret.write_text(json.dumps({"token": "TOP_SECRET_VALUE"}), encoding="utf-8")
            state_dir = Path(tmp) / "state"
            orch = SubagentOrchestrator(settings=self._make_settings(str(state_dir)), backend=MockAxBackend())

            # 绝对路径与 ../ 穿越均不可读取外部任意 JSON 文件
            r_abs = orch.get_run_status(str(secret.with_suffix("")))
            self.assertFalse(r_abs["ok"])
            self.assertEqual(r_abs.get("code"), "INVALID_ARGUMENT")
            self.assertNotIn("TOP_SECRET_VALUE", json.dumps(r_abs))

            r_rel = orch.get_run_status("../../secret_creds")
            self.assertFalse(r_rel["ok"])
            self.assertEqual(r_rel.get("code"), "INVALID_ARGUMENT")

            # 非法 agent_id 禁止用于路径拼接
            r_aid = orch.spawn_parallel(tasks=[{"agent_id": "../escape", "prompt": "测试"}])
            self.assertFalse(r_aid["ok"])
            self.assertEqual(r_aid.get("code"), "INVALID_ARGUMENT")

    def test_f07_chinese_untracked_file_preserved_under_default_quotepath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            repo_dir = mount_root / "cn-repo"
            _init_temp_git_repo(repo_dir)
            # 显式强制 Git 默认 core.quotepath=true 复现原始缺陷场景
            subprocess.run(["git", "config", "core.quotepath", "true"], cwd=str(repo_dir), check=True)

            wt = create_isolated_worktree(str(repo_dir), str(mount_root), "run-cn", "ag-1")
            self.assertTrue(wt["ok"], msg=str(wt))
            wt_path = Path(wt["worktree_path"])
            (wt_path / "中文模块.py").write_text("MSG = '你好世界'\n", encoding="utf-8")

            diff = collect_worktree_diff(str(wt_path), base_commit=wt["base_commit"])
            self.assertTrue(diff["ok"], msg=str(diff))
            self.assertTrue(diff["has_changes"])
            self.assertIn("中文模块.py", diff["untracked_files"])
            self.assertIn("你好世界", diff["diff"])

            applied = apply_worktree_changes(
                repo_root=wt["repo_root"],
                wt_path=wt["worktree_path"],
                branch_name=wt["branch"],
                cleanup=True,
                base_commit=wt["base_commit"],
            )
            self.assertTrue(applied["ok"], msg=str(applied))
            self.assertTrue(applied["applied"])
            self.assertTrue((repo_dir / "中文模块.py").is_file())
            self.assertIn("你好世界", (repo_dir / "中文模块.py").read_text(encoding="utf-8"))

    def test_f06_task_poll_ignores_stale_baseline_and_fails_fast_on_missing_slot(self) -> None:
        class StaleThenLostBackend(MockAxBackend):
            def __init__(self) -> None:
                super().__init__(task_card_mode="none")
                self.polls = 0

            def dispatch_task_slot(self, conv_id: str, mount_dir: str, prompt_file: str, model_candidates: List[str]) -> Dict[str, Any]:
                return {"ok": True, "code": 0, "model_actual": "Neon", "last_assistant_text": "OK"}

            def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False, expected_card_sha256: str = "") -> Dict[str, Any]:
                self.polls += 1
                if self.polls == 1:
                    # 首次轮询返回上一轮残留的 "OK"，不应被误收为本次结果
                    return {"ok": True, "conv_found": True, "in_progress": False, "needs_attention": False, "last_assistant_text": "OK"}
                # 第二次槽位丢失，应立刻失败早退，不可空转超时
                return {"ok": True, "conv_found": False, "in_progress": False, "needs_attention": False}

        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            repo_dir = mount_root / "repo"
            _init_temp_git_repo(repo_dir)
            backend = StaleThenLostBackend()
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=backend, sleep_fn=lambda _: None)
            orch.register_pool_slots(str(mount_root), ["sidebar.conversation.slot-0"])

            res = orch.spawn_subagent(
                prompt="修改功能",
                task_type="code",
                mode="task",
                dir_path=str(repo_dir),
                writable=True,
                wait_seconds=10,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["agents"][0]["status"], "failed")
            self.assertIn("已丢失", res["agents"][0]["error"])
            self.assertEqual(backend.polls, 2)
            # F-12: 失败且无改动的临时 worktree 必须已自动回收
            self.assertTrue(res["agents"][0].get("worktree_cleanup", {}).get("worktree_removed"))

    def test_f08_cli_review_cluster_background_enforces_recursion_guard(self) -> None:
        cli_bin = str(PLUGIN_ROOT / "bin" / "gemini-subagent")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["GEMINI_SUBAGENT_STATE_DIR"] = tmp
            env["GEMINI_SUBAGENT_DEPTH"] = "1"
            cp = subprocess.run(
                [sys.executable, cli_bin, "review-cluster", "--target", "审查目标", "--background"],
                text=True,
                capture_output=True,
                env=env,
            )
            self.assertNotEqual(cp.returncode, 0)
            body = json.loads(cp.stdout)
            self.assertFalse(body["ok"])
            self.assertEqual(body["code"], "RECURSION_BLOCKED")

    def test_r02_worktree_agent_cannot_auto_approve_writes_to_origin_or_sibling_repo(self) -> None:
        class CrossRepoWriteBackend(MockAxBackend):
            def __init__(self, target_file: str) -> None:
                super().__init__(task_card_mode="custom")
                self.target_file = target_file

            def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False, expected_card_sha256: str = "") -> Dict[str, Any]:
                return {
                    "ok": True,
                    "conv_found": True,
                    "in_progress": True,
                    "needs_attention": True,
                    "confirmation_title": '要运行“write_to_file”吗？',
                    "confirmation_body": f"Target: {self.target_file}",
                }

        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "Projects"
            repo_dir = mount_root / "demo-repo"
            sibling_dir = mount_root / "sibling-repo"
            sibling_dir.mkdir(parents=True, exist_ok=True)
            _init_temp_git_repo(repo_dir)

            for escape_target in (str(repo_dir / "prod.py"), str(sibling_dir / "secret.py")):
                backend = CrossRepoWriteBackend(escape_target)
                orch = SubagentOrchestrator(
                    settings=self._make_settings(str(Path(tmp) / "state")),
                    backend=backend,
                    sleep_fn=lambda _: None,
                )
                orch.register_pool_slots(str(mount_root), ["sidebar.conversation.slot-0"])
                res = orch.spawn_subagent(
                    prompt="修改文件",
                    task_type="code",
                    mode="task",
                    dir_path=str(repo_dir),
                    writable=True,
                    wait_seconds=10,
                )
                self.assertFalse(res["ok"], msg=f"should block cross-repo/origin write: {escape_target}")
                self.assertEqual(res["agents"][0]["status"], "needs_human_review")
                self.assertEqual(res["agents"][0]["safety_block"]["matched_rule"], "outside_workspace")
                self.assertEqual(backend.approved_cards, [])

    def test_audit_f04_cli_non_background_timeout_keeps_worker_alive_until_done(self) -> None:
        cli_bin = str(PLUGIN_ROOT / "bin" / "gemini-subagent")
        with tempfile.TemporaryDirectory() as tmp:
            fake_ax = Path(tmp) / "fake_slow_ax.py"
            fake_ax.write_text(
                "#!/usr/bin/env python3\n"
                "import json, time\n"
                "time.sleep(1.4)\n"
                "print(json.dumps({'ok': True, 'code': 0, 'model_actual': 'Hydrogen', 'response': 'SURVIVED_AFTER_CLI_WAIT'}))\n",
                encoding="utf-8",
            )
            fake_ax.chmod(fake_ax.stat().st_mode | stat.S_IEXEC)

            env = dict(os.environ)
            env["GEMINI_SUBAGENT_STATE_DIR"] = tmp
            env["GEMINI_SUBAGENT_AX_BIN"] = str(fake_ax)

            # 非 --background 模式但 --wait-seconds=1 小于 1.4s 耗时：应平滑返回 running 且后台进程继续完成
            cp = subprocess.run(
                [sys.executable, cli_bin, "dispatch", "--task-type", "writing", "--mode", "chat", "--prompt", "润色", "--wait-seconds", "1"],
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            first_data = json.loads(cp.stdout)
            self.assertEqual(first_data["status"], "running")
            run_id = first_data["run_id"]

            cp2 = subprocess.run(
                [sys.executable, cli_bin, "status", "--run-id", run_id, "--wait-seconds", "5"],
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            final_data = json.loads(cp2.stdout)
            self.assertEqual(final_data["status"], "completed", msg=str(final_data))
            self.assertEqual(final_data["agents"][0]["result"], "SURVIVED_AFTER_CLI_WAIT")

    def test_audit_f06_successful_response_discussing_quota_not_misclassified_and_task_rate_limit_handled(self) -> None:
        class QuotaMentionBackend(MockAxBackend):
            def run_temp_chat(self, prompt_file: str, model_candidates: List[str], timeout_sec: float, close_window: bool = True) -> Dict[str, Any]:
                return {
                    "ok": True,
                    "code": 0,
                    "model_actual": "Carbon High",
                    "response": "分析结论：当客户端命中 over quota 或 已达到用量限额 时应停止重试。",
                }

            def dispatch_task_slot(self, conv_id: str, mount_dir: str, prompt_file: str, model_candidates: List[str]) -> Dict[str, Any]:
                return {"ok": True, "code": 0, "model_actual": "Neon"}

            def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False, expected_card_sha256: str = "") -> Dict[str, Any]:
                return {
                    "ok": True,
                    "conv_found": True,
                    "in_progress": False,
                    "needs_attention": False,
                    "rate_limited": True,
                    "last_assistant_text": "Too many requests",
                }

        with tempfile.TemporaryDirectory() as tmp:
            backend = QuotaMentionBackend()
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=backend, sleep_fn=lambda _: None)
            r_chat = orch.spawn_subagent(prompt="分析配额机制", task_type="deep-research", mode="chat", wait_seconds=10)
            self.assertTrue(r_chat["ok"], msg=str(r_chat))
            self.assertEqual(r_chat["agents"][0]["status"], "completed")
            self.assertIn("over quota", r_chat["agents"][0]["result"])

            mount_root = Path(tmp) / "workspace"
            mount_root.mkdir()
            orch.register_pool_slots(str(mount_root), ["sidebar.conversation.slot-0"])
            r_task = orch.spawn_subagent(prompt="检查仓库", mode="task", dir_path=str(mount_root), writable=False, wait_seconds=10)
            self.assertFalse(r_task["ok"], msg=str(r_task))
            self.assertEqual(r_task["agents"][0]["status"], "failed")
            self.assertTrue(r_task["agents"][0].get("rate_limited"))

    def test_subprocess_ax_backend_new_subcommands_and_offload_compat(self) -> None:
        from lib.orchestrator import SubprocessAxBackend
        from lib.safety_gate import audit_confirmation_card

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "shared_state"
            state_dir.mkdir(parents=True, exist_ok=True)
            fake_ax = Path(tmp) / "fake_ax.py"
            fake_ax.write_text(
                "\n".join(
                    [
                        f"#!{sys.executable}",
                        "import json, sys",
                        "print(json.dumps({'ok': True, 'code': 0, 'argv': sys.argv[1:]}))",
                    ]
                ),
                encoding="utf-8",
            )
            fake_ax.chmod(fake_ax.stat().st_mode | stat.S_IEXEC)

            backend = SubprocessAxBackend(ax_bin=fake_ax, state_dir=state_dir)

            r_chk = backend.check(ensure_running=True)
            self.assertEqual(r_chk["argv"], ["check", "--ensure-running"])

            r_mm = backend.test_model_match("Carbon 高", "Carbon", task_mode=True)
            self.assertEqual(
                r_mm["argv"],
                ["test-model-match", "--actual", "Carbon 高", "--target", "Carbon", "--task-mode"],
            )

            r_tc = backend.run_temp_chat("/tmp/p.txt", ["Neon High", "Carbon High"], 60, close_window=True, no_auto_launch=True)
            self.assertIn("--no-auto-launch", r_tc["argv"])
            self.assertIn("--close-window", r_tc["argv"])

            r_dr_plan = backend.run_deep_research(
                phase="plan",
                prompt_file="/tmp/dr.txt",
                model_candidates=["Carbon High", "Neon High"],
                timeout_sec=180,
                close_window=False,
                no_auto_launch=True,
            )
            self.assertEqual(
                r_dr_plan["argv"],
                [
                    "run-deep-research",
                    "--phase",
                    "plan",
                    "--timeout-sec",
                    "180",
                    "--prompt-file",
                    "/tmp/dr.txt",
                    "--model",
                    "Carbon High,Neon High",
                    "--no-auto-launch",
                ],
            )

            r_dr_confirm = backend.run_deep_research(
                phase="confirm",
                conv_id="sidebar.conversation.dr-1",
                edit_prompt_file="/tmp/edit.txt",
                timeout_sec=600,
                close_window=True,
            )
            self.assertEqual(
                r_dr_confirm["argv"],
                [
                    "run-deep-research",
                    "--phase",
                    "confirm",
                    "--timeout-sec",
                    "600",
                    "--conv-id",
                    "sidebar.conversation.dr-1",
                    "--edit-prompt-file",
                    "/tmp/edit.txt",
                    "--close-window",
                ],
            )

            r_cv = backend.run_canvas(
                prompt_file="/tmp/cv.txt",
                model_candidates=["Carbon High"],
                prefer_code=False,
                timeout_sec=120,
                close_window=True,
                no_auto_launch=True,
            )
            self.assertEqual(
                r_cv["argv"],
                [
                    "run-canvas",
                    "--prompt-file",
                    "/tmp/cv.txt",
                    "--timeout-sec",
                    "120",
                    "--model",
                    "Carbon High",
                    "--no-prefer-code",
                    "--close-window",
                    "--no-auto-launch",
                ],
            )

            r_pool = backend.prepare_task_pool("/tmp/ws", count=4, model_candidates=["Carbon", "Neon"])
            self.assertEqual(
                r_pool["argv"],
                ["prepare-task-pool", "--dir", "/tmp/ws", "--count", "4", "--model", "Carbon,Neon"],
            )

            r_poll_always = backend.poll_task_slot(
                "sidebar.conversation.slot-0",
                approve_verified_card=True,
                expected_card_sha256="abc123",
                prefer_always_allow=True,
            )
            self.assertEqual(
                r_poll_always["argv"],
                [
                    "poll-task-slot",
                    "--conv-id",
                    "sidebar.conversation.slot-0",
                    "--approve-verified-card",
                    "--prefer-always-allow",
                    "--expected-card-sha256",
                    "abc123",
                ],
            )
            r_poll_deny = backend.poll_task_slot(
                "sidebar.conversation.slot-0",
                deny_card=True,
                expected_card_sha256="def456",
            )
            self.assertEqual(
                r_poll_deny["argv"],
                [
                    "poll-task-slot",
                    "--conv-id",
                    "sidebar.conversation.slot-0",
                    "--deny-card",
                    "--expected-card-sha256",
                    "def456",
                ],
            )
            with self.assertRaises(ValueError):
                backend.poll_task_slot(
                    "sidebar.conversation.slot-0",
                    approve_verified_card=True,
                    deny_card=True,
                )

            # 跨插件共享状态协议兼容性验证：task_pool.json / slot_leases.json / safety_gate
            mount_dir = Path(tmp) / "shared_mount"
            mount_dir.mkdir(parents=True, exist_ok=True)
            orch = SubagentOrchestrator(
                settings=self._make_settings(str(state_dir)),
                backend=MockAxBackend(),
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(str(mount_dir), ["sidebar.conversation.slot-0", "sidebar.conversation.slot-1"])

            # 模拟兄弟插件（gemini-app-offload）以同构格式持有 slot-0 租约
            leases_path = state_dir / "slot_leases.json"
            leases_path.write_text(
                json.dumps(
                    {
                        "sidebar.conversation.slot-0": {
                            "pid": os.getpid(),
                            "run_id": "offload-run-external",
                            "agent_id": "offload-slot-worker",
                            "token": "ext-tok-1",
                            "leased_at": time.time(),
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            acquired = orch._lease_task_slot(str(mount_dir.resolve()), "subagent-run-1", "ag-1", wait_timeout=1.0)
            self.assertEqual(acquired, "sidebar.conversation.slot-1")
            orch._release_task_slot(acquired, "subagent-run-1", "ag-1")
            leases_after = json.loads(leases_path.read_text(encoding="utf-8"))
            self.assertIn("sidebar.conversation.slot-0", leases_after)
            self.assertNotIn("sidebar.conversation.slot-1", leases_after)

            # 校验 safety_gate.audit_confirmation_card 对兄弟插件只读桥接关键字参数签名 100% 兼容
            result_dir = state_dir / "results"
            result_dir.mkdir(parents=True, exist_ok=True)
            result_out = result_dir / "offload_out.md"
            v_allow = audit_confirmation_card(
                card_title="要运行“write_to_file”吗？",
                card_body=f"Target: {result_out}",
                workspace_root=str(mount_dir),
                allowed_roots=[str(result_dir)],
                body_truncated=False,
                writable=False,
                write_allowed_roots=[str(result_dir)],
            )
            self.assertEqual(v_allow["decision"], "allow", msg=str(v_allow))

            v_deny = audit_confirmation_card(
                card_title="要运行“write_to_file”吗？",
                card_body=f"Target: {mount_dir / 'src.py'}",
                workspace_root=str(mount_dir),
                body_truncated=False,
                writable=False,
                write_allowed_roots=[str(result_dir)],
            )
            self.assertIn(v_deny["decision"], ("needs_human", "block"), msg=str(v_deny))

    def test_failed_turn_error_code_18_aborts_immediately_without_safety_false_positive(self) -> None:
        class FailedTurnBackend(MockAxBackend):
            def __init__(self) -> None:
                super().__init__()
                self.poll_calls = 0

            def dispatch_task_slot(self, conv_id: str, mount_dir: str, prompt_file: str, model_candidates: List[str]) -> Dict[str, Any]:
                return {"ok": True, "code": 0, "model_actual": "Neon", "last_assistant_text": "上一轮旧回答"}

            def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False, expected_card_sha256: str = "") -> Dict[str, Any]:
                self.poll_calls += 1
                return {
                    "ok": False,
                    "code": 18,
                    "error": "Gemini.app 服务端回合错误: 发生了错误（1076）",
                    "conv_id": conv_id,
                    "conv_found": True,
                    "in_progress": False,
                    "needs_attention": False,
                }

        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            mount_root.mkdir()
            backend = FailedTurnBackend()
            orch = SubagentOrchestrator(
                settings=self._make_settings(tmp),
                backend=backend,
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(str(mount_root), ["sidebar.conversation.slot-0"])
            res = orch.spawn_subagent(prompt="检查仓库状态", mode="task", dir_path=str(mount_root), writable=False, wait_seconds=10)
            self.assertFalse(res["ok"], msg=str(res))
            ag = res["agents"][0]
            self.assertEqual(ag["status"], "failed")
            self.assertEqual(ag.get("code"), 18)
            self.assertIn("1076", ag.get("error", ""))
            self.assertNotIn("safety_block", ag)
            self.assertEqual(backend.poll_calls, 1)
            self.assertTrue(ag.get("slot_evicted"))
            self.assertEqual(orch.load_task_pool(), {})

    def test_task_mode_evicts_lost_and_dispatch_code_13_slots(self) -> None:
        class LostSlotBackend(MockAxBackend):
            def dispatch_task_slot(self, conv_id: str, mount_dir: str, prompt_file: str, model_candidates: List[str]) -> Dict[str, Any]:
                self.task_calls.append({"conv_id": conv_id, "mount_dir": mount_dir, "model_candidates": list(model_candidates)})
                if conv_id == "sidebar.conversation.bad-13":
                    return {"ok": False, "code": 13, "conv_found": False, "error": "侧边栏未找到预建任务槽位"}
                return {"ok": True, "code": 0, "model_actual": "Neon", "last_assistant_text": ""}

            def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False, expected_card_sha256: str = "") -> Dict[str, Any]:
                return {"ok": True, "code": 0, "conv_id": conv_id, "conv_found": False, "in_progress": False, "needs_attention": False}

        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            mount_root.mkdir()
            backend = LostSlotBackend()
            orch = SubagentOrchestrator(
                settings=self._make_settings(tmp),
                backend=backend,
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(
                str(mount_root),
                ["sidebar.conversation.bad-13", "sidebar.conversation.lost-poll", "sidebar.conversation.healthy"],
            )

            # 1) dispatch 返回 code=13 自动驱逐 bad-13，且任务模式候选模型不含 High 后缀
            r1 = orch.spawn_subagent(prompt="检查仓库", task_type="code", mode="task", dir_path=str(mount_root), writable=False, wait_seconds=10)
            self.assertFalse(r1["ok"])
            self.assertTrue(r1["agents"][0].get("slot_evicted"))
            self.assertEqual(backend.task_calls[0]["model_candidates"], ["Neon", "Carbon"])
            self.assertEqual(backend.task_calls[0]["mount_dir"], str(mount_root.resolve()))
            remaining1 = orch.load_task_pool().get(str(mount_root.resolve()), [])
            self.assertNotIn("sidebar.conversation.bad-13", remaining1)
            self.assertIn("sidebar.conversation.lost-poll", remaining1)

            # 2) poll 返回 conv_found=False 自动驱逐 lost-poll，保留 healthy
            r2 = orch.spawn_subagent(prompt="检查仓库", task_type="code", mode="task", dir_path=str(mount_root), writable=False, wait_seconds=10)
            self.assertFalse(r2["ok"])
            self.assertTrue(r2["agents"][0].get("slot_evicted"))
            remaining2 = orch.load_task_pool().get(str(mount_root.resolve()), [])
            self.assertEqual(remaining2, ["sidebar.conversation.healthy"])

    def test_dispatch_code_13_preserves_healthy_slot_on_busy_card_or_folder_bind_error(self) -> None:
        class TransientCode13Backend(MockAxBackend):
            def __init__(self, responses: List[Dict[str, Any]]) -> None:
                super().__init__()
                self._responses = list(responses)

            def dispatch_task_slot(self, conv_id: str, mount_dir: str, prompt_file: str, model_candidates: List[str]) -> Dict[str, Any]:
                return self._responses.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            mount_root = Path(tmp) / "workspace"
            mount_root.mkdir()
            backend = TransientCode13Backend(
                [
                    {"ok": False, "code": 13, "conv_id": "sidebar.conversation.healthy", "in_progress": True, "error": "任务槽位正处于运行中"},
                    {"ok": False, "code": 13, "conv_id": "sidebar.conversation.healthy", "confirmation_title": "要运行“run_command”吗？", "needs_attention": True, "error": "存在待确认安全卡片"},
                    {"ok": False, "code": 13, "conv_id": "sidebar.conversation.healthy", "folder_bind_failed": True, "error": "目标目录未在 Gemini.app 任务模式中关联"},
                ]
            )
            orch = SubagentOrchestrator(
                settings=self._make_settings(tmp),
                backend=backend,
                sleep_fn=lambda _: None,
            )
            orch.register_pool_slots(str(mount_root), ["sidebar.conversation.healthy"])

            for _ in range(3):
                res = orch.spawn_subagent(prompt="检查仓库", task_type="code", mode="task", dir_path=str(mount_root), writable=False, wait_seconds=10)
                self.assertFalse(res["ok"])
                self.assertFalse(res["agents"][0].get("slot_evicted", False))
                self.assertEqual(
                    orch.load_task_pool().get(str(mount_root.resolve()), []),
                    ["sidebar.conversation.healthy"],
                )

    def test_parallel_chat_strictly_serialized_on_single_main_window_without_overlap(self) -> None:
        class TimedChatBackend(MockAxBackend):
            def __init__(self) -> None:
                super().__init__()
                self.intervals: List[tuple] = []

            def run_temp_chat(
                self,
                prompt_file: str,
                model_candidates: List[str],
                timeout_sec: float,
                close_window: bool = True,
            ) -> Dict[str, Any]:
                enter_ts = time.monotonic()
                with self.lock:
                    self.active_chat += 1
                    self.peak_chat = max(self.peak_chat, self.active_chat)
                try:
                    time.sleep(0.05)
                    exit_ts = time.monotonic()
                    with self.lock:
                        self.intervals.append((enter_ts, exit_ts))
                    return {
                        "ok": True,
                        "code": 0,
                        "model_actual": model_candidates[0] if model_candidates else "Carbon High",
                        "response": "SERIALIZED_OK",
                    }
                finally:
                    with self.lock:
                        self.active_chat -= 1

        with tempfile.TemporaryDirectory() as tmp:
            backend = TimedChatBackend()
            orch = SubagentOrchestrator(settings=self._make_settings(tmp), backend=backend, sleep_fn=lambda _: None)
            tasks = [
                {"role": f"reviewer-{i}", "task_type": "deep-review", "mode": "chat", "prompt": f"盲审切片 {i}"}
                for i in range(3)
            ]
            res = orch.spawn_parallel(tasks=tasks, max_concurrency=3, wait_seconds=10)
            self.assertTrue(res["ok"], msg=str(res))
            self.assertEqual(res["completed_count"], 3)
            self.assertEqual(backend.peak_chat, 1)
            ordered = sorted(backend.intervals, key=lambda x: x[0])
            self.assertEqual(len(ordered), 3)
            for i in range(len(ordered) - 1):
                self.assertLessEqual(
                    ordered[i][1],
                    ordered[i + 1][0],
                    msg=f"检测到单主窗口并发重叠: {ordered}",
                )

    def test_doctor_sh_missing_binary_does_not_fail_unbound_variable_under_bash32(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp) / "fake_plugin"
            (fake_root / "scripts").mkdir(parents=True, exist_ok=True)
            (fake_root / "bin").mkdir(parents=True, exist_ok=True)
            (fake_root / "lib").mkdir(parents=True, exist_ok=True)
            (fake_root / "scripts" / "doctor.sh").write_text(
                (PLUGIN_ROOT / "scripts" / "doctor.sh").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            cp = subprocess.run(
                ["/bin/bash", str(fake_root / "scripts" / "doctor.sh")],
                text=True,
                capture_output=True,
            )
            combined = (cp.stdout or "") + "\n" + (cp.stderr or "")
            self.assertNotIn("unbound variable", combined, msg=combined)
            self.assertIn("缺少可执行 Swift 二进制", combined)


if __name__ == "__main__":
    unittest.main()
