"""生成 Rust 契约类型 + JSON Schema（单一事实来源 → crates/wuxing-contracts）。

契约源（与 gen_protocol_ts 同源）：
  - wuxing/shell/web/version.py（API_VERSION / API_PREFIX / SHELL_VERSION / CONTRACT_VERSION）
  - wuxing/events.py（引擎事件载荷 dataclass）
  - wuxing/shell/web/contracts.py（事件类型映射 + 壳事件载荷 + REST DTO）

用法：
  python -m scripts.gen_protocol_rs            # 写入产物
  python -m scripts.gen_protocol_rs --check    # 对拍（CI/本地门禁；不一致 → 1）
"""
from __future__ import annotations

import dataclasses
import json
import pathlib
import sys
import types as pytypes
import typing

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
CRATE = REPO_ROOT / "crates" / "wuxing-contracts"
RS_OUT = CRATE / "src" / "generated.rs"
EVENTS_SCHEMA_OUT = CRATE / "schema" / "events.schema.json"
REST_SCHEMA_OUT = CRATE / "schema" / "rest.schema.json"

_HEADER = """// 本文件由脚本生成——禁止手改。
//
// 契约源：
//   - wuxing/shell/web/version.py
//   - wuxing/events.py
//   - wuxing/shell/web/contracts.py
// 生成命令：python -m scripts.gen_protocol_rs
// 对拍检查：python -m scripts.gen_protocol_rs --check
"""

_RS_KEYWORDS = {
    "type", "match", "ref", "move", "in", "fn", "let", "loop", "mod", "use",
    "impl", "struct", "enum", "trait", "for", "if", "else", "while", "return",
    "pub", "crate", "self", "super", "as", "const", "static", "mut", "dyn",
    "where", "unsafe", "extern", "async", "await", "break", "continue", "box",
    "do", "final", "macro", "override", "priv", "typeof", "unsized",
    "virtual", "yield", "try",
}


def rs_ident(name: str) -> str:
    """字段名 → Rust 标识符（关键字用 raw identifier）。"""
    return f"r#{name}" if name in _RS_KEYWORDS else name


def rs_type(annotation: object) -> str:
    """Python 注解 → Rust 类型（覆盖契约中实际使用的形态）。"""
    if annotation is str:
        return "String"
    if annotation is int:
        return "i64"
    if annotation is float:
        return "f64"
    if annotation is bool:
        return "bool"
    if annotation is type(None):
        return "()"
    if annotation is dict:
        return "serde_json::Value"
    if annotation is list:
        return "Vec<serde_json::Value>"
    if isinstance(annotation, type) and dataclasses.is_dataclass(annotation):
        return annotation.__name__
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (typing.Union, pytypes.UnionType):
        non_none = [a for a in args if a is not type(None)]
        optional = type(None) in args
        if len(non_none) == 1:
            inner = rs_type(non_none[0])
            return f"Option<{inner}>" if optional else inner
        return "Option<serde_json::Value>" if optional \
            else "serde_json::Value"
    if origin in (list, tuple):
        return f"Vec<{rs_type(args[0])}>" if args else "Vec<serde_json::Value>"
    if origin is dict:
        return "serde_json::Value"
    return "serde_json::Value"


def json_schema(annotation: object) -> dict:
    """Python 注解 → JSON Schema 片段。"""
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is type(None):
        return {"type": "null"}
    if isinstance(annotation, type) and dataclasses.is_dataclass(annotation):
        return {"$ref": f"#/$defs/{annotation.__name__}"}
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if annotation is dict or origin is dict:
        return {"type": "object"}
    if annotation is list:
        return {"type": "array"}
    if origin in (typing.Union, pytypes.UnionType):
        parts = [json_schema(a) for a in args]
        return {"anyOf": parts} if len(parts) > 1 else parts[0]
    if origin in (list, tuple):
        if args:
            return {"type": "array", "items": json_schema(args[0])}
        return {"type": "array"}
    return {}


def _collect() -> tuple[list[tuple[str, type]], list[tuple[str, type]]]:
    """(事件 (event_type, cls) 列表, REST DTO (name, cls) 列表)——确定性顺序。"""
    from wuxing import events as engine_events
    from wuxing.shell.web import contracts

    event_items: list[tuple[str, type]] = []
    for cls_name, event_type in contracts.ENGINE_EVENT_TYPE_MAP.items():
        event_items.append((event_type, getattr(engine_events, cls_name)))
    for event_type, payload in contracts.SHELL_EVENT_PAYLOADS.items():
        event_items.append((event_type, payload))
    rest_items = list(contracts.REST_DTOS.items())
    names = ([c.__name__ for _t, c in event_items]
             + [n for n, _c in rest_items])
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"契约类型重名（Rust 扁平模块不可用）：{dup}")
    return event_items, rest_items


def _struct_rs(cls: type) -> list[str]:
    hints = typing.get_type_hints(cls)
    lines = ["#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]",
             f"pub struct {cls.__name__} {{"]
    for f in dataclasses.fields(cls):
        lines.append(f"    pub {rs_ident(f.name)}: "
                     f"{rs_type(hints.get(f.name, str))},")
    lines.append("}")
    return lines


def generate_rs() -> str:
    from wuxing.shell.web import version

    event_items, rest_items = _collect()
    parts: list[str] = [_HEADER, "use serde::{Deserialize, Serialize};\n"]
    parts.append(f"\npub const API_VERSION: i64 = {int(version.API_VERSION)};\n")
    parts.append(f'pub const API_PREFIX: &str = "{version.API_PREFIX}";\n')
    parts.append(
        f'pub const SHELL_VERSION: &str = "{version.SHELL_VERSION}";\n')
    parts.append("pub const CONTRACT_VERSION: i64 = "
                 f"{int(version.CONTRACT_VERSION)};\n")
    parts.append("\n#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]\n"
                 "pub struct EventEnvelope {\n"
                 "    pub v: i64,\n"
                 "    pub epoch: String,\n"
                 "    pub seq: i64,\n"
                 "    pub ts: f64,\n"
                 "    pub workspace_id: String,\n"
                 "    pub run_id: String,\n"
                 '    #[serde(rename = "type")]\n'
                 "    pub event_type: String,\n"
                 "    pub data: serde_json::Value,\n"
                 "}\n")
    parts.append("\n#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, "
                 "Serialize, Deserialize)]\npub enum EventType {\n")
    for event_type, cls in event_items:
        parts.append(f'    #[serde(rename = "{event_type}")]\n'
                     f"    {cls.__name__},\n")
    parts.append("}\n")
    for _etype, cls in event_items:
        parts.append("\n" + "\n".join(_struct_rs(cls)) + "\n")
    for _name, cls in rest_items:
        parts.append("\n" + "\n".join(_struct_rs(cls)) + "\n")
    return "".join(parts)


def _schema_doc(title: str, items: list[tuple[str, type]]) -> dict:
    defs: dict = {}
    for _name, cls in items:
        hints = typing.get_type_hints(cls)
        props = {}
        required = []
        for f in dataclasses.fields(cls):
            props[f.name] = json_schema(hints.get(f.name, str))
            required.append(f.name)
        defs[cls.__name__] = {"type": "object", "properties": props,
                              "required": required,
                              "additionalProperties": True}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": title, "type": "object", "$defs": defs}


def generate_events_schema() -> str:
    event_items, _rest = _collect()
    doc = _schema_doc("WUXING events contract (generated)", event_items)
    return json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def generate_rest_schema() -> str:
    _events, rest_items = _collect()
    doc = _schema_doc("WUXING REST DTO contract (generated)", rest_items)
    return json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _targets() -> list[tuple[pathlib.Path, str]]:
    return [(RS_OUT, generate_rs()),
            (EVENTS_SCHEMA_OUT, generate_events_schema()),
            (REST_SCHEMA_OUT, generate_rest_schema())]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--check" in args:
        for path, expected in _targets():
            if not path.is_file():
                print(f"[protocol-rs] 产物缺失：{path}")
                return 1
            actual = path.read_text(encoding="utf-8").replace("\r\n", "\n")
            if actual != expected:
                print(f"[protocol-rs] 对拍失败：{path}")
                print("[protocol-rs] 修复：python -m scripts.gen_protocol_rs")
                return 1
        print("[protocol-rs] 对拍通过")
        return 0
    for path, expected in _targets():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8", newline="\n")
        print(f"[protocol-rs] 已生成 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
