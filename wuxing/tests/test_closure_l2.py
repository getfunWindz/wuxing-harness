"""批6b（2026-11-23）：FSC-L2 支持 closure 节点（ClosureSnapshot adapter）。"""
from __future__ import annotations

from wuxing.closure import build_closure
from wuxing.config import EngineConfig
from wuxing.context_handoff import AcceptanceItem
from wuxing.fsc_connected import ClosureSnapshot, L2Snapshot


def _closure(*, task_id="T-1", session_id="S-1", intent="完成登录接口",
             paths=("backend/src/auth.py",)):
    return build_closure(
        task_id=task_id, phase="task", intent=intent,
        constraints=["不改数据库结构"],
        acceptance=[AcceptanceItem(id="A1", criterion="登录成功")],
        artifacts=[{"path": p, "kind": "code"} for p in paths],
        depth="shallow", session_id=session_id)


def test_build_closure_stores_identity_fields():
    closure = _closure(task_id="T-x", session_id="S-x")
    assert closure["task_id"] == "T-x"
    assert closure["phase"] == "task"
    assert closure["session_id"] == "S-x"


def test_closure_snapshot_maps_adapter_fields():
    closure = _closure()
    snap = ClosureSnapshot(closure)
    assert snap.kind == "closure"
    assert snap.task_fp == "T-1"
    assert snap.conversation_id == "S-1"
    assert snap.domain == "closure"
    assert "backend/src/auth.py" in snap.deliverables
    assert "完成登录接口" in snap.messages[0]["content"]
    assert snap.unit_id == closure["closure_id"]


def test_l2_closure_matches_task_and_is_digest_only():
    cfg = EngineConfig()
    closure = _closure()
    snap = L2Snapshot([], cfg, closures=[closure])
    cands = snap.match(("execute", frozenset({"x"})), "execute", {},
                       ["backend/src/auth.py"], task_fp="T-1")
    assert len(cands) == 1
    assert cands[0].mode == "digest"
    assert cands[0].reason == "closure_task"
    assert "完成登录接口" in snap.digest(cands[0])


def test_l2_closure_matches_artifact_overlap():
    cfg = EngineConfig()
    snap = L2Snapshot([], cfg, closures=[_closure(task_id="other")])
    cands = snap.match(("execute", frozenset({"x"})), "execute", {},
                       ["backend/src/auth.py"], task_fp="T-2")
    assert len(cands) == 1
    assert cands[0].reason == "closure_artifacts"


def test_l2_closure_unrelated_no_match():
    cfg = EngineConfig()
    snap = L2Snapshot([], cfg, closures=[_closure(task_id="other")])
    cands = snap.match(("execute", frozenset({"x"})), "execute", {},
                       ["unrelated/file.py"], task_fp="T-2")
    assert cands == []


def test_l2_closure_conversation_scope_requires_match():
    cfg = EngineConfig()
    snap = L2Snapshot([], cfg, closures=[_closure(session_id="S-old")],
                      scope="conversation", current_conversation_id="S-new")
    assert snap.match(("execute", frozenset({"x"})), "execute", {},
                      ["backend/src/auth.py"], task_fp="T-1") == []
    ws = L2Snapshot([], cfg, closures=[_closure(session_id="S-old")],
                    scope="workspace", current_conversation_id="S-new")
    assert len(ws.match(("execute", frozenset({"x"})), "execute", {},
                        ["backend/src/auth.py"], task_fp="T-1")) == 1


def test_l2_closure_digest_bypasses_t1_resolver():
    cfg = EngineConfig()
    called = []
    snap = L2Snapshot([], cfg, closures=[_closure()],
                      resolver=lambda session: called.append(session) or [])
    cands = snap.match(("execute", frozenset({"x"})), "execute", {},
                       ["backend/src/auth.py"], task_fp="T-1")
    assert cands
    text = snap.digest(cands[0])
    assert "完成登录接口" in text
    assert called == []


def test_closure_l2_config_default_off():
    from wuxing.config_schema import validate_config
    assert EngineConfig().fsc_connected_closure_enabled is False
    assert validate_config({"fsc_connected_closure_enabled": True}) == []


def test_orchestrator_l2_closures_flag(tmp_path):
    from types import SimpleNamespace

    from wuxing.closure import save_closure
    from wuxing.orchestrator import Orchestrator

    closure = _closure()
    save_closure(tmp_path, closure)
    fake = SimpleNamespace(
        cfg=EngineConfig(fsc_connected_closure_enabled=True),
        state_root=tmp_path, trace=None)
    rows = Orchestrator._l2_closures(fake)
    assert len(rows) == 1 and rows[0]["closure_id"] == closure["closure_id"]
    off = SimpleNamespace(
        cfg=EngineConfig(fsc_connected_closure_enabled=False),
        state_root=tmp_path, trace=None)
    assert Orchestrator._l2_closures(off) == ()
