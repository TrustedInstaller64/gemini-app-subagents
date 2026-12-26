import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from lib.model_router import (
    classify_task_type,
    infer_execution_mode,
    model_matches_target,
    normalize_task_mode_candidates,
    parse_model_spec,
    resolve_model_plan,
)


class TestModelRouter(unittest.TestCase):
    def test_deep_research_fixed_carbon_high(self) -> None:
        plan = resolve_model_plan(task_type="deep-research", prompt="交叉核验 2026 年浏览器引擎安全机制")
        self.assertEqual(plan["task_type"], "deep-research")
        self.assertEqual(plan["primary"], "Carbon High")
        self.assertIn("Neon High", plan["fallbacks"])
        self.assertFalse(plan["requires_arch_advisor"])

    def test_code_fixed_neon_high_with_carbon_arch_advisor(self) -> None:
        plan = resolve_model_plan(task_type="code", prompt="实现异步连接池并补全单元测试")
        self.assertEqual(plan["task_type"], "code")
        self.assertEqual(plan["primary"], "Neon High")
        self.assertIn("Neon", plan["fallbacks"])
        self.assertIn("Carbon High", plan["fallbacks"])
        self.assertTrue(plan["requires_arch_advisor"])
        self.assertEqual(plan["arch_advisor"], "Carbon High")
        self.assertIn("Neon High", plan["arch_advisor_chain"])

    def test_deep_review_fixed_carbon_high(self) -> None:
        plan = resolve_model_plan(task_type="deep-review", prompt="盲审支付网关状态机 PR")
        self.assertEqual(plan["task_type"], "deep-review")
        self.assertEqual(plan["primary"], "Carbon High")
        self.assertIn("Neon High", plan["fallbacks"])

    def test_writing_and_low_aigc_fixed_hydrogen(self) -> None:
        for prompt in [
            "帮我把这段论文摘要做降AI率改写，去掉AI味",
            "撰写一份面向普通用户的产品使用说明文档",
            "请优化这段自然语言表述，让语气更像真人",
        ]:
            plan = resolve_model_plan(task_type="auto", prompt=prompt)
            self.assertEqual(plan["task_type"], "writing", msg=f"failed prompt={prompt}")
            self.assertEqual(plan["primary"], "Hydrogen")
            self.assertIn("Helium", plan["fallbacks"])

    def test_general_aggressive_high_tier_default(self) -> None:
        plan = resolve_model_plan(task_type="auto", prompt="帮我设计一个复杂分布式共识算法的数学直觉推导")
        self.assertEqual(plan["task_type"], "general")
        self.assertEqual(plan["primary"], "Neon High")
        self.assertIn("Carbon High", plan["fallbacks"])
        self.assertIn("Neon", plan["fallbacks"])

    def test_explicit_model_override(self) -> None:
        plan = resolve_model_plan(task_type="writing", prompt="润色", explicit_model="Carbon High")
        self.assertEqual(plan["primary"], "Carbon High")

    def test_task_mode_strips_thinking_tiers_and_dedups_families(self) -> None:
        self.assertEqual(
            normalize_task_mode_candidates(["Neon High", "Neon", "Carbon High", "Auto", "氦", "碳 高"]),
            ["Neon", "Carbon", "Helium"],
        )
        plan_code = resolve_model_plan(task_type="code", prompt="重构模块", execution_mode="task")
        self.assertEqual(plan_code["primary"], "Neon")
        self.assertEqual(plan_code["candidate_chain"], ["Neon", "Carbon"])

        plan_explicit = resolve_model_plan(
            task_type="deep-review",
            prompt="审查代码",
            explicit_model="Carbon High",
            execution_mode="task",
        )
        self.assertEqual(plan_explicit["primary"], "Carbon")
        self.assertEqual(plan_explicit["candidate_chain"], ["Carbon", "Neon"])
        for cand in plan_explicit["candidate_chain"]:
            self.assertNotIn("High", cand)
            self.assertNotIn("Medium", cand)
            self.assertNotIn("Low", cand)

        plan_writing_task = resolve_model_plan(task_type="writing", prompt="撰写文档", execution_mode="task")
        self.assertEqual(plan_writing_task["primary"], "Hydrogen")
        self.assertEqual(plan_writing_task["candidate_chain"], ["Hydrogen", "Helium", "Carbon", "Neon"])

    def test_classify_heuristics_and_mode_inference(self) -> None:
        self.assertEqual(classify_task_type("auto", "请对这次 diff 做深度审核和安全审计"), "deep-review")
        self.assertEqual(classify_task_type("auto", "多源深度调研 Gemini App 订阅配额"), "deep-research")
        self.assertEqual(infer_execution_mode("auto", "deep-research", "", False, "多源检索对比"), "chat")
        self.assertEqual(infer_execution_mode("auto", "writing", "", False, "降AI率润色"), "chat")
        self.assertEqual(infer_execution_mode("auto", "code", "/tmp/repo", False, "重构模块"), "task")
        self.assertEqual(infer_execution_mode("auto", "general", "/tmp/repo", True, "修改配置"), "task")

    def test_parse_model_spec_and_exact_tier_matching(self) -> None:
        self.assertEqual(parse_model_spec("Carbon 高"), ("carbon", "high"))
        self.assertEqual(parse_model_spec("Carbon High"), ("carbon", "high"))
        self.assertEqual(parse_model_spec("Carbon"), ("carbon", "default"))
        self.assertEqual(parse_model_spec("Carbon 标准"), ("carbon", "low"))
        self.assertEqual(parse_model_spec("Neon 极高"), ("neon", "xhigh"))
        self.assertEqual(parse_model_spec("Hydrogen"), ("hydrogen", "default"))
        self.assertEqual(parse_model_spec("碳 高"), ("carbon", "high"))
        self.assertEqual(parse_model_spec("氖 高"), ("neon", "high"))
        self.assertEqual(parse_model_spec("氢"), ("hydrogen", "default"))
        self.assertEqual(parse_model_spec("氦"), ("helium", "default"))
        self.assertEqual(parse_model_spec("自动"), ("auto", "default"))
        self.assertEqual(parse_model_spec(""), ("", "default"))

        # 对话模式：高思考档绝不误匹配标准/低档，标准档绝不误匹配高思考档
        self.assertFalse(model_matches_target("Carbon 高", "Carbon", is_task_mode=False))
        self.assertTrue(model_matches_target("Carbon 高", "Carbon High", is_task_mode=False))
        self.assertFalse(model_matches_target("Carbon", "Carbon High", is_task_mode=False))
        self.assertTrue(model_matches_target("Carbon 低", "Carbon", is_task_mode=False))
        self.assertTrue(model_matches_target("Carbon", "Carbon 低", is_task_mode=False))
        self.assertFalse(model_matches_target("Neon 高", "Neon", is_task_mode=False))
        self.assertTrue(model_matches_target("Neon 高", "Neon High", is_task_mode=False))
        self.assertFalse(model_matches_target("Neon 高", "Carbon High", is_task_mode=False))
        self.assertTrue(model_matches_target("Auto", "自动", is_task_mode=False))

        # 任务模式：服务端固定 think=1，family 一致即匹配
        self.assertTrue(model_matches_target("Carbon 高", "Carbon", is_task_mode=True))
        self.assertTrue(model_matches_target("Carbon", "Carbon High", is_task_mode=True))
        self.assertTrue(model_matches_target("Neon", "Neon High", is_task_mode=True))
        self.assertFalse(model_matches_target("Neon", "Carbon High", is_task_mode=True))

    def test_swift_helper_model_match_and_cli_surface(self) -> None:
        if not shutil.which("swiftc"):
            self.skipTest("当前环境未安装 swiftc")

        swift_src = PLUGIN_ROOT / "src" / "ax_subagent_helper.swift"
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "gemini-ax-subagent-ut"
            cp_build = subprocess.run(
                [
                    "swiftc",
                    "-O",
                    "-warnings-as-errors",
                    "-framework",
                    "Cocoa",
                    "-framework",
                    "ApplicationServices",
                    str(swift_src),
                    "-o",
                    str(bin_path),
                ],
                text=True,
                capture_output=True,
            )
            self.assertEqual(cp_build.returncode, 0, msg=cp_build.stderr)

            cp_ver = subprocess.run([str(bin_path), "--version"], text=True, capture_output=True, check=True)
            ver_data = json.loads(cp_ver.stdout)
            self.assertTrue(ver_data["ok"])
            self.assertEqual(ver_data["version"], "1.3.1")

            # 同步校验包版本、plugin.json、CI 与 MCP Server 版本一致为 1.3.1
            from lib import __version__ as pkg_version

            self.assertEqual(pkg_version, "1.3.1")
            plugin_meta = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(plugin_meta["version"], "1.3.1")
            mcp_src = (PLUGIN_ROOT / "bin" / "gemini-subagent-mcp").read_text(encoding="utf-8")
            self.assertIn('"version": "1.3.1"', mcp_src)
            ci_src = (PLUGIN_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
            self.assertIn('"version":"1.3.1"', ci_src)

            # 校验 v1.3.1 Deep Research 自动点击与跨 Space 窗口枚举关键契约
            swift_text = swift_src.read_text(encoding="utf-8")
            for required_symbol in (
                "kAXMainWindowAttribute, kAXFocusedWindowAttribute",
                "collectNonSidebarPanes",
                "hasCanvasEntryChip",
                "triggerStartResearchWithVerification",
                "ax_press_primary",
                "ax_press_focused_retry",
                "confirm_query_fallback",
                "maxDepth: 34",
                "axBool(el, kAXEnabledAttribute) != false",
            ):
                self.assertIn(required_symbol, swift_text)

            # CR-01 防回归：isDeepResearchStillRunning 禁止包含非进行时静态词，并在无 stop_button 时短路 Canvas 芯片
            running_fn_start = swift_text.index("func isDeepResearchStillRunning(")
            running_fn_end = swift_text.index("func extractDeepResearchPlanText(", running_fn_start)
            running_fn_body = swift_text[running_fn_start:running_fn_end]
            self.assertIn("if hasCanvasEntryChip(win) { return false }", running_fn_body)
            for forbidden_static_token in ('"个网站"', '"预计需要"', '"estimating time"'):
                self.assertNotIn(forbidden_static_token, running_fn_body)

            cp_help = subprocess.run([str(bin_path), "--help"], text=True, capture_output=True, check=True)
            help_data = json.loads(cp_help.stdout)
            self.assertTrue(help_data["ok"])
            self.assertEqual(help_data["version"], "1.3.1")
            for token in (
                "check",
                "ensure-worker-window",
                "run-temp-chat",
                "--standard-chat",
                "--delete-chat",
                "run-deep-research",
                "run-canvas",
                "prepare-task-pool",
                "dispatch-task-slot",
                "poll-task-slot",
                "--approve-verified-card",
                "--prefer-always-allow",
                "--deny-card",
                "--expected-card-sha256",
                "test-model-match",
            ):
                self.assertIn(token, help_data["message"])

            # 校验 poll-task-slot 前置 CLI 参数约束（零 GUI 依赖）
            cp_missing = subprocess.run([str(bin_path), "poll-task-slot"], text=True, capture_output=True)
            self.assertEqual(cp_missing.returncode, 2)
            missing_data = json.loads(cp_missing.stdout)
            self.assertFalse(missing_data["ok"])
            self.assertIn("--conv-id", missing_data["error"])

            cp_conflict = subprocess.run(
                [
                    str(bin_path),
                    "poll-task-slot",
                    "--conv-id",
                    "sidebar.conversation.demo",
                    "--approve-verified-card",
                    "--deny-card",
                ],
                text=True,
                capture_output=True,
            )
            self.assertEqual(cp_conflict.returncode, 2)
            conflict_data = json.loads(cp_conflict.stdout)
            self.assertFalse(conflict_data["ok"])
            self.assertIn("--approve-verified-card", conflict_data["error"])
            self.assertIn("--deny-card", conflict_data["error"])

            cases = [
                ("Carbon 高", "Carbon", False, False),
                ("Carbon 高", "Carbon High", False, True),
                ("Carbon 高", "Carbon", True, True),
                ("Carbon", "Carbon High", False, False),
                ("Carbon", "Carbon 低", False, True),
                ("Neon 高", "Neon", False, False),
                ("Neon 高", "Neon High", False, True),
                ("Neon", "Neon High", True, True),
                ("Neon 高", "Carbon High", True, False),
                ("碳 高", "Carbon High", False, True),
                ("碳 高", "Carbon", False, False),
                ("碳 高", "Carbon", True, True),
                ("氖 高", "Neon High", False, True),
                ("氖 高", "Neon", False, False),
                ("氢", "Hydrogen", False, True),
                ("氦", "Helium", False, True),
            ]
            for actual, target, task_mode, expected in cases:
                cmd = [str(bin_path), "test-model-match", "--actual", actual, "--target", target]
                if task_mode:
                    cmd.append("--task-mode")
                cp = subprocess.run(cmd, text=True, capture_output=True, check=True)
                data = json.loads(cp.stdout)
                self.assertTrue(data["ok"])
                self.assertEqual(
                    data["model_matched"],
                    expected,
                    msg=f"Swift mismatch for actual={actual!r} target={target!r} task_mode={task_mode}",
                )
                self.assertEqual(
                    data["model_matched"],
                    model_matches_target(actual, target, is_task_mode=task_mode),
                    msg=f"Python/Swift divergence for actual={actual!r} target={target!r} task_mode={task_mode}",
                )


if __name__ == "__main__":
    unittest.main()
