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

    def poll_task_slot(self, conv_id: str, approve_verified_card: bool = False) -> Dict[str, Any]:
        with self.lock:
            st = self._slot_state.get(conv_id, {})
            if approve_verified_card:
                self.approved_cards.append(conv_id)
                st["card_pending"] = False
                work_dir = st.get("work_dir", "")
                if work_dir and Path(work_dir).is_dir():
                    (Path(work_dir) / "feature.py").write_text("def greet() -> str:\n    return 'hello from neon'\n", encoding="utf-8")
                rp = st.get("result_path", "")
                if rp:
                    Path(rp).write_text("实现完成并通过测试。\nDONE\n", encoding="utf-8")
                return {"ok": True, "in_progress": False, "needs_attention": False, "approved_tool": "run_command"}

            if st.get("card_pending"):
                if st["card_mode"] == "safe":
                    return {
                        "ok": True,
                        "in_progress": True,
                        "needs_attention": True,
                        "confirmation_title": '要运行“run_command”吗？',
                        "confirmation_body": f"python3 -m unittest discover -s {st.get('work_dir', '')}",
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
            self.assertLessEqual(backend.peak_chat, 6)
            self.assertGreaterEqual(backend.peak_chat, 2)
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


if __name__ == "__main__":
    unittest.main()
