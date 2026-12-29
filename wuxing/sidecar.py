"""Rust 迁移 Phase 0：Python sidecar（B2=A）——JSON-RPC 2.0 over stdio JSONL。

只暴露算法（golden_ratio）与契约（校验/版本）；import 守卫：
不得 import 引擎执行层（engine/runner/orchestrator/tools/llm/壳服务端/config/state）。

协议：每行一个 JSON 对象（请求/响应）；stdout 仅协议，stderr 日志。
方法：handshake / shape.plan / shape.route / score / contract.validate
"""
from __future__ import annotations

import dataclasses
import json
import sys
import types as pytypes
import typing

SIDECAR_PROTOCOL = "wuxing-sidecar/1"
SIDECAR_METHODS = ("handshake", "shape.plan", "shape.route", "score",
                   "contract.validate")


def _ok(req_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": code, "message": message}}


def _shape_to_json(shape) -> dict:
    return {
        "domain_dist": {str(k): float(v) for k, v in
                        dict(getattr(shape, "domain_dist", {}) or {}).items()},
        "trades": sorted(str(t) for t in
                         (getattr(shape, "trades", ()) or ())),
        "difficulty": int(getattr(shape, "difficulty", 0) or 0),
        "ds": float(getattr(shape, "ds", 0.0) or 0.0),
        "struct": float(getattr(shape, "struct", 0.0) or 0.0),
        "coord_index": float(getattr(shape, "coord_index", 0.0) or 0.0),
        "total_size": float(getattr(shape, "total_size", 0.0) or 0.0),
        "fast_path": bool(getattr(shape, "fast_path", False)),
        "total_effort": float(getattr(shape, "total_effort", 0.0) or 0.0),
        "entropy": float(getattr(shape, "entropy", 0.0) or 0.0),
    }


def _dag_to_json(dag) -> dict:
    nodes = []
    for n in dag.nodes:
        nodes.append({
            "id": str(n.id), "text": str(n.text),
            "domain_dist": {str(k): float(v) for k, v in
                            dict(n.domain_dist).items()},
            "trades": [str(t) for t in list(n.trades)],
            "complexity": str(n.complexity),
            "deliverable": str(n.deliverable),
            "color_weight": float(n.color_weight),
            "weight_pts": float(getattr(n, "weight_pts", 0.0) or 0.0),
        })
    return {"nodes": nodes,
            "edges": [[str(a), str(b)] for a, b in dag.edges]}


def op_handshake(params=None) -> dict:
    import golden_ratio
    from wuxing.shell.web import version

    return {"protocol": SIDECAR_PROTOCOL,
            "contract_version": int(version.CONTRACT_VERSION),
            "api_version": int(version.API_VERSION),
            "shell_version": str(version.SHELL_VERSION),
            "algorithm_version": str(getattr(golden_ratio, "__version__", "0")),
            "methods": list(SIDECAR_METHODS)}


def op_shape_plan(params=None) -> dict:
    params = dict(params or {})
    task_text = str(params.get("task_text") or "")
    if not task_text.strip():
        raise ValueError("shape.plan: task_text 必填")
    llm_mode = str((params.get("llm") or {}).get("mode", "mock"))
    if llm_mode != "mock":
        raise ValueError(
            f"shape.plan: 不支持的 llm.mode={llm_mode!r}（Phase 0 仅 mock）")
    from golden_ratio.llm import MockLLM
    from golden_ratio.shape import shape_task

    dag, shape = shape_task(task_text, MockLLM())
    return {"dag": _dag_to_json(dag), "shape": _shape_to_json(shape)}


def op_shape_route(params=None) -> dict:
    params = dict(params or {})
    text = str(params.get("text") or "")
    if not text.strip():
        raise ValueError("shape.route: text 必填")
    from wuxing.domain_table import route_domain

    out = route_domain(
        text, open_dist=params.get("open_dist"),
        deliverable=str(params.get("deliverable") or ""),
        trades=tuple(params.get("trades") or ()),
        prior_weight=float(params.get("prior_weight", 0.25) or 0.25),
        margin=float(params.get("margin", 0.08) or 0.08),
        active=params.get("active"))
    return {"domain": out["domain"], "profile": out["profile"],
            "margin": out["margin"], "source": out["source"]}


def op_score(params=None) -> dict:
    params = dict(params or {})
    nodes = params.get("nodes") or []
    edges = params.get("edges") or []
    if not nodes:
        raise ValueError("score: nodes 必填")
    from golden_ratio.calibrate import build_dag
    from golden_ratio.config import AlgorithmConfig
    from golden_ratio.difficulty import compute_shape
    from golden_ratio.path_weight import path_weights

    spec_nodes = []
    for nd in nodes:
        nd = dict(nd)
        if "domain" not in nd and "domain_dist" in nd:
            nd["domain"] = nd.get("domain_dist")
        if "weight" not in nd and "color_weight" in nd:
            nd["weight"] = nd.get("color_weight")
        spec_nodes.append(nd)
    dag = build_dag({"nodes": spec_nodes,
                     "edges": [[str(a), str(b)] for a, b in edges]})
    shape = compute_shape(dag, AlgorithmConfig())
    return {"path_weights": {str(k): float(v) for k, v in
                             path_weights(dag).items()},
            "shape": _shape_to_json(shape)}


def _check_value(tp, value, path: str, errors: list) -> None:
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if tp is type(None):
        if value is not None:
            errors.append(f"{path}: 期望 null")
        return
    if origin in (typing.Union, pytypes.UnionType):
        for a in args:
            sub: list = []
            _check_value(a, value, path, sub)
            if not sub:
                return
        errors.append(f"{path}: 类型不匹配 {tp}")
        return
    if tp is str:
        if not isinstance(value, str):
            errors.append(f"{path}: 期望 string")
        return
    if tp is bool:
        if not isinstance(value, bool):
            errors.append(f"{path}: 期望 boolean")
        return
    if tp is int:
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"{path}: 期望 integer")
        return
    if tp is float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            errors.append(f"{path}: 期望 number")
        return
    if tp is dict or origin is dict:
        if not isinstance(value, dict):
            errors.append(f"{path}: 期望 object")
        return
    if tp is list:
        if not isinstance(value, list):
            errors.append(f"{path}: 期望 array")
        return
    if origin in (list, tuple):
        if not isinstance(value, list):
            errors.append(f"{path}: 期望 array")
            return
        if args:
            for i, item in enumerate(value):
                _check_value(args[0], item, f"{path}[{i}]", errors)
        return
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        if not isinstance(value, dict):
            errors.append(f"{path}: 期望 object")
            return
        hints = typing.get_type_hints(tp)
        for f in dataclasses.fields(tp):
            if f.name not in value:
                has_default = (f.default is not dataclasses.MISSING
                               or f.default_factory is not dataclasses.MISSING)
                if not has_default:
                    errors.append(f"{path}.{f.name}: 缺失")
                continue
            _check_value(hints.get(f.name, str), value[f.name],
                         f"{path}.{f.name}", errors)
        return


def _resolve_contract(kind: str, typ: str):
    from wuxing import events as engine_events
    from wuxing.shell.web import contracts

    kind = str(kind or "").strip().lower()
    typ = str(typ or "").strip()
    if kind == "event":
        for cls_name, event_type in contracts.ENGINE_EVENT_TYPE_MAP.items():
            if event_type == typ:
                return getattr(engine_events, cls_name)
        if typ in contracts.SHELL_EVENT_PAYLOADS:
            return contracts.SHELL_EVENT_PAYLOADS[typ]
        return None
    if kind == "rest":
        return contracts.REST_DTOS.get(typ)
    return None


def op_contract_validate(params=None) -> dict:
    params = dict(params or {})
    kind = str(params.get("kind") or "")
    typ = str(params.get("type") or "")
    payload = params.get("payload")
    cls = _resolve_contract(kind, typ)
    if cls is None:
        return {"valid": False,
                "errors": [f"未知契约：kind={kind!r} type={typ!r}"]}
    errors: list = []
    _check_value(cls, payload, "payload", errors)
    return {"valid": not errors, "errors": errors}


_OPS = {"handshake": op_handshake, "shape.plan": op_shape_plan,
        "shape.route": op_shape_route, "score": op_score,
        "contract.validate": op_contract_validate}


def handle_request(req) -> dict:
    """单请求处理（纯函数；不读写 stdio/磁盘）。"""
    if not isinstance(req, dict):
        return _err(None, -32600, "invalid request")
    req_id = req.get("id")
    method = str(req.get("method") or "")
    fn = _OPS.get(method)
    if fn is None:
        return _err(req_id, -32601, f"method not found: {method}")
    try:
        result = fn(req.get("params"))
    except ValueError as exc:
        return _err(req_id, -32602, f"invalid params: {exc}")
    except Exception as exc:  # 协议层：任何异常转 error 响应
        return _err(req_id, -32603,
                    f"internal error: {type(exc).__name__}: {exc}")
    return _ok(req_id, result)


def serve(stdin, stdout) -> int:
    """JSONL 循环：每行一请求 → 每行一响应（stdout 只写协议）。"""
    for line in stdin:
        text = str(line or "").strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except ValueError as exc:
            resp = _err(None, -32700, f"parse error: {exc}")
        else:
            resp = handle_request(req)
        stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return serve(sys.stdin, sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
