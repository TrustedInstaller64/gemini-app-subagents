"""Gemini.app RegisterDevice code=13 防护用 JSON Schema 清洗与校验器。

Gemini.app 在注册自定义本地 MCP 服务器时，若工具 inputSchema 包含
`$schema` / `additionalProperties` / `anyOf` / `oneOf` / `allOf` / `not` / `default`
或空的 properties 对象，可能触发服务端 `RegisterDevice code=13` 拒绝。
本模块确保所有工具 Schema 极简、扁平、严格合规且总体积远小于上限。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

FORBIDDEN_SCHEMA_KEYS = {
    "$schema",
    "additionalProperties",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "default",
    "examples",
    "title",
    "$defs",
    "definitions",
    "$ref",
}

ALLOWED_SCHEMA_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


def clean_json_schema(node: Any, is_prop: bool = False) -> Dict[str, Any]:
    if not isinstance(node, dict):
        return {"type": "string"} if is_prop else {"type": "object", "properties": {}}

    src = node
    for union_key in ("anyOf", "oneOf"):
        if isinstance(src.get(union_key), list) and src[union_key]:
            picked = next(
                (x for x in src[union_key] if isinstance(x, dict) and x.get("type") and x.get("type") != "null"),
                src[union_key][0],
            )
            if isinstance(picked, dict):
                merged = dict(picked)
                if src.get("description") and not merged.get("description"):
                    merged["description"] = src["description"]
                src = merged
            else:
                src = {"type": "string", "description": src.get("description", "")}
            break

    out: Dict[str, Any] = {}
    t = src.get("type")
    if isinstance(t, str) and t in ALLOWED_SCHEMA_TYPES:
        out["type"] = t
    elif isinstance(src.get("properties"), dict):
        out["type"] = "object"
    elif isinstance(src.get("items"), dict):
        out["type"] = "array"
    elif is_prop:
        out["type"] = "string"
    else:
        out["type"] = "object"

    desc = src.get("description")
    if isinstance(desc, str) and desc.strip():
        out["description"] = desc.strip()[:200]

    enum_vals = src.get("enum")
    if isinstance(enum_vals, list) and enum_vals and all(isinstance(x, str) for x in enum_vals):
        out["enum"] = list(enum_vals)
        if out.get("type") not in ("string",):
            out["type"] = "string"

    if out["type"] == "object":
        raw_props = src.get("properties")
        props: Dict[str, Any] = {}
        if isinstance(raw_props, dict):
            for pk, pv in raw_props.items():
                props[str(pk)] = clean_json_schema(pv, is_prop=True)
        out["properties"] = props
        req = src.get("required")
        if isinstance(req, list):
            clean_req = [str(r) for r in req if str(r) in props]
            if clean_req:
                out["required"] = clean_req
    elif out["type"] == "array":
        out["items"] = clean_json_schema(src.get("items") or {"type": "string"}, is_prop=True)

    return out


def sanitize_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for tool in tools:
        name = str(tool.get("name") or "").strip()
        if not name:
            continue
        desc = str(tool.get("description") or name).strip()[:240]
        schema = clean_json_schema(tool.get("inputSchema") or {}, is_prop=False)
        raw_ann = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
        annotations = {
            "readOnlyHint": bool(raw_ann.get("readOnlyHint", False)),
            "destructiveHint": bool(raw_ann.get("destructiveHint", False)),
        }
        cleaned.append(
            {
                "name": name,
                "description": desc,
                "inputSchema": schema,
                "annotations": annotations,
            }
        )
    return cleaned


def _check_node(node: Any, path: str, errors: List[str]) -> None:
    if not isinstance(node, dict):
        errors.append(f"{path}: 非对象节点")
        return
    if not node:
        errors.append(f"{path}: 存在空 schema {{}}")
        return
    for bad_key in FORBIDDEN_SCHEMA_KEYS:
        if bad_key in node:
            errors.append(f"{path}: 包含违禁字段 {bad_key}")
    t = node.get("type")
    if t not in ALLOWED_SCHEMA_TYPES:
        errors.append(f"{path}: 缺少合法扁平 type（当前={t!r}）")
    if t == "object":
        props = node.get("properties")
        if not isinstance(props, dict):
            errors.append(f"{path}: object 缺少 properties 字典")
        else:
            for pk, pv in props.items():
                _check_node(pv, f"{path}.properties.{pk}", errors)
    elif t == "array":
        if "items" not in node:
            errors.append(f"{path}: array 缺少 items")
        else:
            _check_node(node["items"], f"{path}.items", errors)


def validate_gemini_register_device_compat(
    tools: List[Dict[str, Any]],
    max_total_bytes: int = 8192,
) -> List[str]:
    """校验工具列表是否 100% 兼容 Gemini.app RegisterDevice，返回错误清单（空即通过）。"""
    errors: List[str] = []
    if not tools:
        return ["tools 列表为空"]
    for idx, t in enumerate(tools):
        tname = t.get("name") or f"tool[{idx}]"
        if "inputSchema" not in t:
            errors.append(f"{tname}: 缺少 inputSchema")
            continue
        _check_node(t["inputSchema"], f"{tname}.inputSchema", errors)

    payload_bytes = len(json.dumps({"tools": tools}, ensure_ascii=False).encode("utf-8"))
    if payload_bytes > max_total_bytes:
        errors.append(f"tools/list 总体积 {payload_bytes}B 超过安全上限 {max_total_bytes}B")
    return errors
