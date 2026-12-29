"""F2（2026-11-22）：档位域上限、自动决策与升级（纯函数）。

档位 = 域集合上限，不是强制域；fast 覆盖不了时升 normal，normal 请求 user 升 max。
max 的即时信号：user>=1 / verify>=2 / 风险标签 / 显式 max；
nodes>=8 / cross_domain>=2 只记录 `would_be_max`（shadow）。
"""
from __future__ import annotations

from wuxing.speed_tiers import normalize_tier

ALLOWED = {
    "fast": {"execute"},
    "normal": {"plan", "execute", "verify"},
    "max": {"plan", "execute", "verify", "user"},
}
ORDER = ["fast", "normal", "max"]

RISK_TAGS = ("部署", "上线", "生产", "安全", "权限", "支付", "迁移",
             "数据库", "多租户", "公开发布", "重构")

IMMEDIATE = ("user_domain", "risk_tag", "explicit_max")
# 2026-11-23 用户裁决：verify>=2 降为 shadow（只记 would_be_max，不升 max）。
SHADOW = ("verify_ge_2", "nodes_ge_8", "cross_domain_ge_2")


def _cross_domain_edges(frags) -> int:
    by_id = {str(f.get("fragment_id")): str(f.get("domain") or "")
             for f in frags}
    return sum(1 for f in frags
               for dep in (f.get("deps") or ())
               if by_id.get(str(dep)) != str(f.get("domain") or ""))


def decide_tier(frags, task_text, cfg):
    """默认 fast；fast 覆盖不了→normal；即时 max 信号→max；shadow 只记录。"""
    frags = list(frags or ())
    domains = {str(f.get("domain") or "") for f in frags}
    signals = {
        "user_domain": "user" in domains,
        "verify_ge_2": sum(1 for f in frags
                           if f.get("domain") == "verify") >= 2,
        "nodes_ge_8": len(frags) >= 8,
        "cross_domain_ge_2": _cross_domain_edges(frags) >= 2,
        "risk_tag": any(tag in str(task_text or "") for tag in RISK_TAGS),
        "explicit_max": (normalize_tier(getattr(cfg, "speed_tier", ""))
                         == "max"),
    }
    if any(signals[k] for k in IMMEDIATE):
        return "max", signals
    signals["would_be_max"] = any(signals[k] for k in SHADOW)
    if domains & {"plan", "verify"} or len(frags) > 1:
        decided = "normal"
    else:
        decided = "fast"
    # 2026-11-23：显式档位是下限——auto_tier 只升不降，避免显式 normal/max 被降回 fast。
    raw = getattr(cfg, "speed_tier", None) if cfg is not None else None
    configured = normalize_tier(raw) if raw else "fast"
    if ORDER.index(decided) < ORDER.index(configured):
        decided = configured
    return decided, signals


def apply_tier_policy(frags, *, tier):
    """请求域超出档位上限 → 升到最低可覆盖档；不静默丢域。"""
    requested = {str(f.get("domain") or "") for f in frags}
    effective = normalize_tier(tier)
    for candidate in ORDER[ORDER.index(effective):]:
        if requested <= ALLOWED[candidate]:
            effective = candidate
            break
    else:
        if not requested <= ALLOWED[effective]:
            effective = "max"
    info = {"tier": tier, "effective_tier": effective,
            "requested_domains": sorted(requested),
            "allowed_domains": sorted(ALLOWED[effective]),
            "escalated": effective != normalize_tier(tier)}
    return [dict(f) for f in frags], info
