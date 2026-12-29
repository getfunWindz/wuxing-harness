"""Rust 迁移 Phase 0：sidecar JSON-RPC（B2=A）+ import 守卫。"""
import json
import subprocess
import sys


def _call(method, params=None, req_id=1):
    from wuxing.sidecar import handle_request

    req = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        req["params"] = params
    return handle_request(req)


def test_handshake_lists_protocol_and_methods():
    from wuxing.sidecar import SIDECAR_METHODS

    r = _call("handshake")
    res = r["result"]
    assert res["protocol"].startswith("wuxing-sidecar/")
    assert int(res["contract_version"]) >= 1
    assert res["methods"] == list(SIDECAR_METHODS)
    assert "shape.plan" in res["methods"]
    assert "contract.validate" in res["methods"]


def test_shape_plan_mock_is_deterministic():
    params = {"task_text": "建一个网页计算器 index.html",
              "llm": {"mode": "mock"}}
    a = _call("shape.plan", params)["result"]
    b = _call("shape.plan", params)["result"]
    assert a == b
    assert a["dag"]["nodes"] and isinstance(a["dag"]["edges"], list)
    assert "difficulty" in a["shape"]


def test_shape_route_returns_domain():
    r = _call("shape.route", {"text": "写一个方案计划", "open_dist": {},
                             "deliverable": "text", "trades": []})["result"]
    assert r["domain"] in ("plan", "execute", "verify", "user")


def test_score_returns_path_weights_and_shape():
    plan = _call("shape.plan", {"task_text": "建一个网页计算器 index.html",
                               "llm": {"mode": "mock"}})["result"]
    r = _call("score", {"nodes": plan["dag"]["nodes"],
                       "edges": plan["dag"]["edges"]})["result"]
    ids = [n["id"] for n in plan["dag"]["nodes"]]
    assert set(r["path_weights"]) == set(ids)
    assert "difficulty" in r["shape"]


def test_contract_validate_event_and_rest_and_unknown():
    ok = _call("contract.validate", {
        "kind": "event", "type": "unit_started",
        "payload": {"unit_id": "U1", "domain_id": "execute"}})["result"]
    assert ok == {"valid": True, "errors": []}
    bad = _call("contract.validate", {
        "kind": "event", "type": "unit_started",
        "payload": {"unit_id": "U1"}})["result"]
    assert bad["valid"] is False and bad["errors"]
    rest = _call("contract.validate", {
        "kind": "rest", "type": "HealthDto",
        "payload": {"status": "ok", "version": "1", "pid": 1,
                    "epoch": "e"}})["result"]
    assert rest["valid"] is True
    unknown = _call("contract.validate", {
        "kind": "event", "type": "nope", "payload": {}})["result"]
    assert unknown["valid"] is False


def test_unknown_method_returns_jsonrpc_error():
    r = _call("nope.method")
    assert r["error"]["code"] == -32601


def test_sidecar_imports_no_execution_layer():
    code = (
        "import sys, wuxing.sidecar\n"
        "bad = ['wuxing.engine', 'wuxing.runner', 'wuxing.orchestrator',\n"
        "       'wuxing.tools', 'wuxing.llm', 'wuxing.shell.web.manager',\n"
        "       'wuxing.shell.web.server', 'wuxing.config', 'wuxing.state']\n"
        "hit = sorted(m for m in sys.modules if any(\n"
        "    m == b or m.startswith(b + '.') for b in bad))\n"
        "print('FORBIDDEN:' + ','.join(hit))\n")
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, timeout=60,
                          check=False)
    assert proc.returncode == 0, proc.stderr
    forbidden = next(ln for ln in proc.stdout.splitlines()
                     if ln.startswith("FORBIDDEN:"))
    assert forbidden == "FORBIDDEN:", proc.stdout


def test_sidecar_stdio_roundtrip():
    reqs = ("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"handshake\"}\n"
            "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"shape.route\","
            "\"params\":{\"text\":\"写一个方案计划\"}}\n")
    proc = subprocess.run([sys.executable, "-m", "wuxing.sidecar"],
                          input=reqs, capture_output=True, text=True,
                          timeout=120, encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(x) for x in proc.stdout.splitlines() if x.strip()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1 and "methods" in lines[0]["result"]
    assert lines[1]["id"] == 2 and "domain" in lines[1]["result"]
