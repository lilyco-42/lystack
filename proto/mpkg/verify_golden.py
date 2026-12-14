#!/usr/bin/env python3
"""校验 lystack mpkg golden 契约自身：schema 接受全部用例 + 向量可由生成器逐字节复现。

不依赖第三方库：用 Python 标准库实现 draft 2020-12 中本 schema 实际使用的
关键字子集（type / required / additionalProperties / properties / $ref /
$defs / const / pattern / minLength / minItems / enum / propertyNames /
items）。若将来 schema 引入新关键字，本脚本会因未知关键字直接失败，
避免「校验器静默忽略新约束」造成的假绿。

用法：
    python3 proto/mpkg/verify_golden.py
退出码 0 = 契约自洽；非 0 = 契约漂移/损坏。
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "mpkg.schema.json")
CASES = os.path.join(HERE, "golden", "cases.json")

# 本 schema 使用到的关键字白名单；出现新关键字必须显式扩展本校验器。
SUPPORTED = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type",
    "required", "additionalProperties", "properties", "const", "pattern",
    "minLength", "minItems", "enum", "propertyNames", "items", "default",
}

TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
}


def validate(schema: dict, value, root: dict, path: str, errors: list[str]) -> None:
    unknown = set(schema) - SUPPORTED
    if unknown:
        errors.append(f"{path}: unsupported schema keywords {sorted(unknown)}")
        return

    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/"):
            errors.append(f"{path}: external $ref not allowed: {ref}")
            return
        target = root
        for part in ref[2:].split("/"):
            target = target[part]
        validate(target, value, root, path, errors)
        return

    expected = schema.get("type")
    if expected and not TYPE_CHECKS[expected](value):
        errors.append(f"{path}: expected {expected}, got {type(value).__name__}")
        return

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in enum {schema['enum']!r}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string shorter than minLength")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match pattern {schema['pattern']!r}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: array shorter than minItems")
        if "items" in schema:
            for i, item in enumerate(value):
                validate(schema["items"], item, root, f"{path}[{i}]", errors)

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required key {key!r}")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, sub in value.items():
            if key in properties:
                validate(properties[key], sub, root, f"{path}.{key}", errors)
            elif additional is False:
                errors.append(f"{path}: additional property {key!r} not allowed")
            elif isinstance(additional, dict):
                validate(additional, sub, root, f"{path}.{key}", errors)
        if "propertyNames" in schema:
            name_schema = schema["propertyNames"]
            for key in value:
                if "pattern" in name_schema and not re.search(name_schema["pattern"], key):
                    errors.append(f"{path}: property name {key!r} violates pattern")


def canon(obj) -> str:
    def sorted_value(v):
        if isinstance(v, dict):
            return {k: sorted_value(v[k]) for k in sorted(v.keys())}
        if isinstance(v, list):
            return [sorted_value(x) for x in v]
        return v

    return json.dumps(sorted_value(obj), sort_keys=False, separators=(",", ":"), ensure_ascii=False)


def main() -> int:
    schema = json.load(open(SCHEMA, encoding="utf-8"))
    doc = json.load(open(CASES, encoding="utf-8"))
    errors: list[str] = []

    # 1) schema 接受全部 golden 用例（即 mpkg 包 JSON 形态）
    for case in doc["cases"]:
        validate(schema, case["pack"], schema, f"cases[{case['name']}].pack", errors)

    # 2) 每个用例的 canon_json / content_id / blob_sha256 与声明的规则一致
    import hashlib

    for case in doc["cases"]:
        name = case["name"]
        actual_canon = canon(case["pack"])
        if actual_canon != case["canon_json"]:
            errors.append(f"{name}: canon_json mismatch (vector stale or algorithm drift)")
        digest = hashlib.sha256(actual_canon.encode("utf-8")).hexdigest()
        if case["content_id"] != f"sha256:{digest}":
            errors.append(f"{name}: content_id mismatch")
        if case["blob_sha256"] != digest:
            errors.append(f"{name}: blob_sha256 mismatch")

    # 3) 文件哈希引用可由 files_content 复算
    for path, content in doc["files_content"].items():
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        for case in doc["cases"]:
            ref = case["pack"].get("files", {}).get(os.path.basename(path))
            # basename 只能定位同名键；逐路径全量匹配更可靠
            if ref is None:
                ref = case["pack"].get("files", {}).get(path.removeprefix("multi-file-demo/").removeprefix("full-replay-suite/"))
            if ref is not None and ref != digest:
                errors.append(f"{name}: files hash mismatch for {path}")

    # 4) 生成器可复现：重跑 gen_golden.build_cases() 与提交向量逐字段一致
    sys.path.insert(0, HERE)
    import gen_golden

    regenerated = gen_golden.build_cases()
    if regenerated != doc["cases"]:
        errors.append("cases.json is not reproducible from gen_golden.py")

    if errors:
        print("golden contract verification FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"golden contract OK: {len(doc['cases'])} cases, schema + canon + hashes + reproducibility")
    return 0


if __name__ == "__main__":
    sys.exit(main())
