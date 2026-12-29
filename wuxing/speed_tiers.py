"""速度档位 v2（2026-11-22）：fast / normal / max。

只调整既有配置字段，不引入新运行时分支：
- fast：只 execute（域上限由 tier_policy 管）；轮数/预算收紧，关辅助调用；
- normal：现状预算（standard 别名）；plan/execute，verify 可选；
- max：轮数/预算放宽，verify 机械门槛开。
- 别名 standard→normal、audit→max；非法值 → normal（fail-visible 后安全回退）。
默认仍为 standard（读取归一 normal），**默认 fast 待 A/B 后再切**。
"""
from __future__ import annotations

import dataclasses

TIER_ALIASES = {"standard": "normal", "audit": "max"}
TIER_OVERRIDES = {
    "normal": {},
    "fast": {
        "max_loop_rounds": 4,
        "max_unit_budget": 3,
        # G4（用户 2026-11-22）：体验面不折扣——总体回复与单元摘要不关。
        "simple_task_fast_path_enabled": True,
    },
    "max": {
        "max_loop_rounds": 8,
        "max_unit_budget": 8,
        "verify_acceptance_enabled": True,
    },
}


def normalize_tier(value) -> str:
    tier = str(value or "standard")
    tier = TIER_ALIASES.get(tier, tier)
    return tier if tier in TIER_OVERRIDES else "normal"


def apply_speed_tier(cfg, *, defaults=None):
    """返回应用档位后的配置（不修改入参；别名归一化）。

    显式配置优先（2026-11-23）：字段值与默认配置不同 → 视为用户显式设置，
    档位不覆盖。避免 fast 把 `max_loop_rounds=2` 之类的显式收紧改回 4。
    """
    from wuxing.config import EngineConfig

    tier = normalize_tier(getattr(cfg, "speed_tier", "standard"))
    base = defaults if defaults is not None else EngineConfig()
    overrides = dict(TIER_OVERRIDES[tier])
    for key in list(overrides):
        if getattr(cfg, key, None) != getattr(base, key, None):
            overrides.pop(key)
    return dataclasses.replace(cfg, speed_tier=tier, **overrides)
