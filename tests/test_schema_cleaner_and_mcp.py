import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from lib.schema_cleaner import clean_json_schema, validate_gemini_register_device_compat


class TestSchemaCleanerAndMcpServer(unittest.TestCase):
    def test_clean_json_schema_strips_forbidden_register_device_fields(self) -> None:
        dirty = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "opt": {
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "default": "x",
                    "description": "可选字段",
                },
                "empty_obj": {},
            },
            "required": ["opt", "nonexistent"],
        }
        cleaned = clean_json_schema(dirty)
        self.assertNotIn("$schema", cleaned)
        self.assertNotIn("additionalProperties", cleaned)
        self.assertEqual(cleaned["properties"]["opt"]["type"], "string")
        self.assertNotIn("default", cleaned["properties"]["opt"])
        self.assertEqual(cleaned["properties"]["empty_obj"]["type"], "string")
        self.assertEqual(cleaned["required"], ["opt"])

        errs = validate_gemini_register_device_compat([{"name": "demo", "inputSchema": cleaned}])
        self.assertEqual(errs, [])

    def test_real_stdio_mcp_handshake_schema_and_recursion_guard(self) -> None:
        mcp_script = str(PLUGIN_ROOT / "bin" / "gemini-subagent-mcp")
        with tempfile.TemporaryDirectory() as tmpdir:
            env = dict(os.environ)
            env["GEMINI_SUBAGENT_STATE_DIR"] = tmpdir
            env["GEMINI_SUBAGENT_DEPTH"] = "1"

            proc = subprocess.Popen(
                [sys.executable, mcp_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                def call_rpc(payload: dict) -> dict:
                    assert proc.stdin and proc.stdout
                    proc.stdin.write(json.dumps(payload) + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    self.assertTrue(line.strip(), "MCP server returned empty line")
                    return json.loads(line)

                init_resp = call_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "unittest", "version": "1.0"},
                        },
                    }
                )
                self.assertEqual(init_resp["result"]["serverInfo"]["name"], "gemini-app-subagents")

                ping_resp = call_rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
                self.assertEqual(ping_resp["result"], {})

                list_resp = call_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
                tools = list_resp["result"]["tools"]
                names = {t["name"] for t in tools}
                self.assertEqual(
                    names,
                    {
                        "spawn_subagent",
                        "spawn_parallel",
                        "spawn_code_pair",
                        "spawn_review_cluster",
                        "subagent_status",
                    },
                )
                self.assertEqual(validate_gemini_register_device_compat(tools), [])

                # 校验 depth=1 递归熔断拦截
                block_resp = call_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "spawn_subagent",
                            "arguments": {"prompt": "尝试套娃派生孙代理"},
                        },
                    }
                )
                self.assertTrue(block_resp["result"]["isError"])
                body = json.loads(block_resp["result"]["content"][0]["text"])
                self.assertEqual(body["code"], "RECURSION_BLOCKED")

                # 校验 subagent_status 正常返回空列表
                st_resp = call_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {"name": "subagent_status", "arguments": {}},
                    }
                )
                st_body = json.loads(st_resp["result"]["content"][0]["text"])
                self.assertTrue(st_body["ok"])
                self.assertIsInstance(st_body["runs"], list)

                # F-11: 校验工具 annotations 准确反映副作用
                tool_map = {t["name"]: t for t in tools}
                self.assertTrue(tool_map["subagent_status"]["annotations"]["readOnlyHint"])
                self.assertFalse(tool_map["spawn_code_pair"]["annotations"]["readOnlyHint"])

                # F-11: 非 dict params 不得令服务线程静默崩溃，应返回 -32602
                bad_params_resp = call_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": ["not-an-object"],
                    }
                )
                self.assertEqual(bad_params_resp["error"]["code"], -32602)

                # F-11: wait_seconds=null 应平滑使用默认值不触发 TypeError
                null_wait_resp = call_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {"name": "subagent_status", "arguments": {"wait_seconds": None}},
                    }
                )
                self.assertTrue(json.loads(null_wait_resp["result"]["content"][0]["text"])["ok"])
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()

    def test_skill_md_frontmatter_kebab_case_and_mandatory_policy(self) -> None:
        skill_md = PLUGIN_ROOT / "gemini-app-bundle" / "gemini-subagent-orchestrator" / "SKILL.md"
        self.assertTrue(skill_md.is_file(), "主文件夹内必须存在 SKILL.md")
        raw = skill_md.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n", raw, re.DOTALL)
        self.assertIsNotNone(m, "SKILL.md 缺少合法 YAML frontmatter")
        fm = m.group(1) if m else ""

        m_name = re.search(r"^name:\s*([a-z0-9-]+)\s*$", fm, re.MULTILINE)
        self.assertIsNotNone(m_name, f"SKILL.md name 必须为单行 kebab-case: {fm}")
        assert m_name is not None
        self.assertRegex(m_name.group(1), r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

        m_desc = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
        self.assertIsNotNone(m_desc, "SKILL.md 缺少单行 description")
        assert m_desc is not None
        self.assertNotIn(m_desc.group(1).strip(), (">-", ">", "|", "|-"))
        self.assertIn("MANDATORY", raw)
        self.assertIn("[GEMINI-SUBAGENT-LEAF", raw)


if __name__ == "__main__":
    unittest.main()
