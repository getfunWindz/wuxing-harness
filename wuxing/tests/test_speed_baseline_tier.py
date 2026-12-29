"""批4 A/B：档位实验臂与 trace 提取（2026-11-22 F4）。"""
from __future__ import annotations

import dataclasses
import pathlib
import tempfile

from scripts.speed_baseline import arm_config, tier_from_trace
from wuxing.config import EngineConfig
from wuxing.engine import Engine


def test_tier_arms_are_normal_and_fast_auto():
    base = EngineConfig()
    normal = arm_config(base, "off", "tier")
    fast = arm_config(base, "on", "tier")
    assert normal.speed_tier == "normal"
    assert normal.auto_tier is False
    assert fast.speed_tier == "fast"
    assert fast.auto_tier is True
    assert normal.session_transcript_enabled is False
    assert fast.session_transcript_enabled is False
    assert normal.closure_enabled is False
    assert fast.verify_acceptance_enabled is False


def test_tier_arms_do_not_mutate_base():
    base = EngineConfig()
    dataclasses.replace(base, speed_tier="max")
    arm_config(base, "on", "tier")
    assert base.speed_tier == "fast"
    assert base.auto_tier is True


def test_tier_arm_engine_applies_fast_budget():
    cfg = arm_config(EngineConfig(), "on", "tier")
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    assert engine._speed_tier == "fast"
    assert engine.cfg.max_unit_budget == 3
    assert engine.cfg.auto_tier is True


def test_tier_from_trace_extracts_effective_and_signals():
    rows = [
        {"event": "unit_started", "unit_id": "F-1", "domain": "execute"},
        {"event": "shape_tier", "tier": "fast", "effective": "normal",
         "escalated": True,
         "signals": {"would_be_max": False, "nodes_ge_8": False}},
    ]
    info = tier_from_trace(rows)
    assert info["tier"] == "fast"
    assert info["effective"] == "normal"
    assert info["escalated"] is True
    assert info["would_be_max"] is False


def test_tier_from_trace_uses_last_event():
    rows = [
        {"event": "shape_tier", "tier": "fast", "effective": "fast",
         "escalated": False, "signals": {}},
        {"event": "shape_tier", "tier": "fast", "effective": "max",
         "escalated": True, "signals": {"would_be_max": True}},
    ]
    info = tier_from_trace(rows)
    assert info["effective"] == "max"
    assert info["would_be_max"] is True


def test_tier_from_trace_defaults_when_missing():
    assert tier_from_trace([]) == {"tier": "", "effective": "",
                                   "escalated": False, "would_be_max": False}


def _plan_exec_fragments():
    return [{"fragment_id": "P", "domain": "plan", "deps": [],
             "text": "写个文件", "_forced": True},
            {"fragment_id": "E", "domain": "execute", "deps": ["P"],
             "text": "写个文件", "_forced": True}]


def test_fixed_fragments_replay_keeps_normal_shape():
    cfg = EngineConfig(speed_tier="normal", auto_tier=False)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = _plan_exec_fragments()
    frags = engine._build_fragments("写个文件")
    assert [f["domain"] for f in frags
            if not f.get("goal")] == ["plan", "execute"]


def test_fixed_fragments_replay_escalates_plan_shape_to_normal():
    """G1：含 plan 的形状升 normal，不丢 plan、不套 fast 预算。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=True)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = _plan_exec_fragments()
    frags = engine._build_fragments("写个文件")
    assert [f["domain"] for f in frags
            if not f.get("goal")] == ["plan", "execute"]
    assert engine._speed_tier == "normal"


def test_escalation_replays_normal_budget_and_flags():
    """G1：升档后按目标档重放预算/开关（fast→normal 恢复 6 轮/5 预算）。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=True)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = _plan_exec_fragments()
    engine._build_fragments("写个文件")
    assert engine._speed_tier == "normal"
    assert engine.cfg.max_loop_rounds == EngineConfig().max_loop_rounds
    assert engine.cfg.max_unit_budget == EngineConfig().max_unit_budget
    assert engine.cfg.simple_task_fast_path_enabled is False


def test_escalation_keeps_explicit_base_overrides():
    """G1：重放以原始配置为底，用户显式轮数不被 normal overrides 覆盖。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=True, max_loop_rounds=7)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = _plan_exec_fragments()
    engine._build_fragments("写个文件")
    assert engine.cfg.max_loop_rounds == 7


def test_fast_single_execute_keeps_fast_budget():
    """G1：单 execute 判 fast 时不重放，保持 fast 预算。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=True)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = [{"fragment_id": "E", "domain": "execute",
                                "deps": [], "text": "写个文件",
                                "_forced": True}]
    frags = engine._build_fragments("写个文件")
    assert [f["domain"] for f in frags
            if not f.get("goal")] == ["execute"]   # fast 不补 plan
    assert engine._speed_tier == "fast"
    assert engine.cfg.max_loop_rounds == 4
    assert engine.cfg.max_unit_budget == 3


def test_explicit_fast_without_auto_escalates_plan_shape():
    """G2：auto_tier=False 只关自动决策，域上限仍须升级（不静默丢 plan）。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=False)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = _plan_exec_fragments()
    frags = engine._build_fragments("写个文件")
    assert [f["domain"] for f in frags
            if not f.get("goal")] == ["plan", "execute"]
    assert engine._speed_tier == "normal"
    assert engine.cfg.max_loop_rounds == EngineConfig().max_loop_rounds
    assert engine.cfg.max_unit_budget == EngineConfig().max_unit_budget
    assert engine.cfg.simple_task_fast_path_enabled is False
    rows = [r for r in engine.trace.load() if r["event"] == "shape_tier"]
    assert rows and rows[-1]["tier"] == "fast"
    assert rows[-1]["effective"] == "normal"
    assert rows[-1]["escalated"] is True


def test_explicit_fast_without_auto_escalates_verify_shape():
    """G2：显式 fast 请求 verify 时升 normal，不静默丢弃验收域。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=False)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = [{"fragment_id": "V", "domain": "verify",
                                "deps": [], "text": "验收产物",
                                "_forced": True}]
    frags = engine._build_fragments("验收产物")
    assert "verify" in [f["domain"] for f in frags]
    assert engine._speed_tier == "normal"


def test_explicit_fast_without_auto_escalates_user_to_max():
    """G2：显式 fast 请求 user 域时升 max。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=False)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = [{"fragment_id": "U", "domain": "user",
                                "deps": [], "text": "做体验审查",
                                "_forced": True}]
    frags = engine._build_fragments("做体验审查")
    assert "user" in [f["domain"] for f in frags]
    assert engine._speed_tier == "max"
    assert engine.cfg.max_loop_rounds == 8
    assert engine.cfg.max_unit_budget == 8


def test_explicit_fast_without_auto_keeps_single_execute_fast():
    """G2 回归：单 execute 仍保持 fast（升级只发生在请求超域时）。"""
    cfg = EngineConfig(speed_tier="fast", auto_tier=False)
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=cfg, auto_confirm=True)
    engine._fixed_fragments = [{"fragment_id": "E", "domain": "execute",
                                "deps": [], "text": "写个文件",
                                "_forced": True}]
    frags = engine._build_fragments("写个文件")
    assert [f["domain"] for f in frags
            if not f.get("goal")] == ["execute"]
    assert engine._speed_tier == "fast"
    assert engine.cfg.max_loop_rounds == 4
    assert engine.cfg.max_unit_budget == 3
