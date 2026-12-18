import sys
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from lib.model_router import classify_task_type, infer_execution_mode, resolve_model_plan


class TestModelRouter(unittest.TestCase):
    def test_deep_research_fixed_carbon_high(self) -> None:
        plan = resolve_model_plan(task_type="deep-research", prompt="交叉核验 2026 年浏览器引擎安全机制")
        self.assertEqual(plan["task_type"], "deep-research")
        self.assertEqual(plan["primary"], "Carbon High")
        self.assertFalse(plan["requires_arch_advisor"])

    def test_code_fixed_neon_with_carbon_arch_advisor(self) -> None:
        plan = resolve_model_plan(task_type="code", prompt="实现异步连接池并补全单元测试")
        self.assertEqual(plan["task_type"], "code")
        self.assertEqual(plan["primary"], "Neon")
        self.assertTrue(plan["requires_arch_advisor"])
        self.assertEqual(plan["arch_advisor"], "Carbon High")

    def test_deep_review_fixed_carbon_high(self) -> None:
        plan = resolve_model_plan(task_type="deep-review", prompt="盲审支付网关状态机 PR")
        self.assertEqual(plan["task_type"], "deep-review")
        self.assertEqual(plan["primary"], "Carbon High")

    def test_writing_and_low_aigc_fixed_hydrogen(self) -> None:
        for prompt in [
            "帮我把这段论文摘要做降AI率改写，去掉AI味",
            "撰写一份面向普通用户的产品使用说明文档",
            "请优化这段自然语言表述，让语气更像真人",
        ]:
            plan = resolve_model_plan(task_type="auto", prompt=prompt)
            self.assertEqual(plan["task_type"], "writing", msg=f"failed prompt={prompt}")
            self.assertEqual(plan["primary"], "Hydrogen")

    def test_general_aggressive_high_tier_default(self) -> None:
        plan = resolve_model_plan(task_type="auto", prompt="帮我设计一个复杂分布式共识算法的数学直觉推导")
        self.assertEqual(plan["task_type"], "general")
        self.assertEqual(plan["primary"], "Neon")
        self.assertIn("Carbon High", plan["fallbacks"])

    def test_explicit_model_override(self) -> None:
        plan = resolve_model_plan(task_type="writing", prompt="润色", explicit_model="Carbon High")
        self.assertEqual(plan["primary"], "Carbon High")

    def test_classify_heuristics_and_mode_inference(self) -> None:
        self.assertEqual(classify_task_type("auto", "请对这次 diff 做深度审核和安全审计"), "deep-review")
        self.assertEqual(classify_task_type("auto", "多源深度调研 Gemini App 订阅配额"), "deep-research")
        self.assertEqual(infer_execution_mode("auto", "deep-research", "", False, "多源检索对比"), "chat")
        self.assertEqual(infer_execution_mode("auto", "writing", "", False, "降AI率润色"), "chat")
        self.assertEqual(infer_execution_mode("auto", "code", "/tmp/repo", False, "重构模块"), "task")
        self.assertEqual(infer_execution_mode("auto", "general", "/tmp/repo", True, "修改配置"), "task")


if __name__ == "__main__":
    unittest.main()
