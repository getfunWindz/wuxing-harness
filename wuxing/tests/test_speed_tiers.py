"""速度档位（2026-11-22 v2）：fast/normal/max + 别名迁移。

默认 `fast` + `auto_tier=True`（2026-11-23 用户裁决）；standard/audit 为兼容别名。
"""
import pathlib
import tempfile

from wuxing.config import EngineConfig
from wuxing.config_schema import validate_config
from wuxing.engine import Engine
from wuxing.speed_tiers import apply_speed_tier, normalize_tier


def test_default_is_fast_with_auto_tier():
    cfg = EngineConfig()
    assert cfg.speed_tier == "fast"
    assert cfg.auto_tier is True


def test_standard_alias_normalizes_without_budget_change():
    cfg = apply_speed_tier(EngineConfig(speed_tier="standard"))
    assert cfg.speed_tier == "normal"
    assert cfg.max_loop_rounds == EngineConfig().max_loop_rounds
    assert cfg.max_unit_budget == EngineConfig().max_unit_budget


def test_fast_tightens_rounds_and_disables_aux_calls():
    cfg = apply_speed_tier(EngineConfig(speed_tier="fast"))
    assert cfg.speed_tier == "fast"
    assert cfg.max_loop_rounds == 4
    assert cfg.max_unit_budget == 3
    assert cfg.task_reply_enabled is True   # G4：体验面不折扣（用户 2026-11-22）
    assert cfg.unit_summary_enabled is True
    assert cfg.simple_task_fast_path_enabled is True


def test_audit_alias_maps_max():
    cfg = apply_speed_tier(EngineConfig(speed_tier="audit"))
    assert cfg.speed_tier == "max"
    assert cfg.max_loop_rounds == 8
    assert cfg.max_unit_budget == 8
    assert cfg.verify_acceptance_enabled is True


def test_normal_keeps_current_budgets():
    cfg = apply_speed_tier(EngineConfig(speed_tier="normal"))
    assert cfg.speed_tier == "normal"
    assert cfg.max_loop_rounds == EngineConfig().max_loop_rounds


def test_invalid_tier_falls_back_to_normal():
    cfg = apply_speed_tier(EngineConfig(speed_tier="turbo"))
    assert cfg.speed_tier == "normal"
    assert normalize_tier("turbo") == "normal"


def test_schema_accepts_new_and_alias_tiers():
    for tier in ("fast", "normal", "max", "standard", "audit"):
        assert validate_config({"speed_tier": tier}) == []
    errors = validate_config({"speed_tier": "turbo"})
    assert any("speed_tier" in e for e in errors)


def test_engine_applies_tier():
    engine = Engine(workdir=pathlib.Path(tempfile.mkdtemp()),
                    cfg=EngineConfig(speed_tier="fast"), auto_confirm=True)
    assert engine.cfg.max_unit_budget == 3
    assert engine._speed_tier == "fast"
