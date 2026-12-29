"""F2（2026-11-22）：档位域上限、自动决策与升级。"""
from __future__ import annotations

from wuxing.tier_policy import apply_tier_policy, decide_tier


def test_fast_escalates_when_plan_requested():
    frags = [{"fragment_id": "P", "domain": "plan", "deps": []},
             {"fragment_id": "E", "domain": "execute", "deps": ["P"]}]
    out, info = apply_tier_policy(frags, tier="fast")
    assert info["effective_tier"] == "normal"
    assert info["escalated"] is True
    assert {f["domain"] for f in out} == {"plan", "execute"}


def test_fast_escalates_when_verify_requested():
    out, info = apply_tier_policy(
        [{"fragment_id": "V", "domain": "verify", "deps": []}], tier="fast")
    assert info["effective_tier"] == "normal"
    assert out[0]["domain"] == "verify"


def test_normal_escalates_on_user():
    frags = [{"fragment_id": "U", "domain": "user", "deps": []}]
    out, info = apply_tier_policy(frags, tier="normal")
    assert info["effective_tier"] == "max"
    assert out[0]["domain"] == "user"


def test_max_keeps_four_domains():
    frags = [{"fragment_id": "U", "domain": "user", "deps": []}]
    _out, info = apply_tier_policy(frags, tier="max")
    assert info["effective_tier"] == "max"
    assert info["escalated"] is False


def test_two_verifies_is_shadow_not_max():
    """2026-11-23：verify>=2 降为 shadow（只记录，不升 max）。"""
    frags = [{"fragment_id": "V1", "domain": "verify", "deps": []},
             {"fragment_id": "V2", "domain": "verify", "deps": []}]
    tier, signals = decide_tier(frags, "普通任务", None)
    assert tier == "normal"
    assert signals["verify_ge_2"] is True
    assert signals["would_be_max"] is True


def test_decide_max_on_risk_tag():
    frags = [{"fragment_id": "E", "domain": "execute", "deps": []}]
    tier, signals = decide_tier(frags, "部署到生产环境并做数据库迁移", None)
    assert tier == "max" and signals["risk_tag"] is True


def test_decide_max_on_user_domain():
    frags = [{"fragment_id": "U", "domain": "user", "deps": []}]
    tier, signals = decide_tier(frags, "做体验审查", None)
    assert tier == "max" and signals["user_domain"] is True


def test_decide_fast_for_single_execute():
    frags = [{"fragment_id": "E", "domain": "execute", "deps": []}]
    tier, signals = decide_tier(frags, "写个文件", None)
    assert tier == "fast"
    assert signals["would_be_max"] is False


def test_nodes_ge_8_is_shadow_not_max():
    frags = [{"fragment_id": f"E{i}", "domain": "execute", "deps": []}
             for i in range(8)]
    tier, signals = decide_tier(frags, "普通任务", None)
    assert tier == "normal"              # 多 execute → normal，不直接 max
    assert signals["nodes_ge_8"] is True
    assert signals["would_be_max"] is True


def test_cross_domain_edges_shadow():
    frags = [{"fragment_id": "P", "domain": "plan", "deps": []},
             {"fragment_id": "E", "domain": "execute", "deps": ["P"]}]
    tier, signals = decide_tier(frags, "普通任务", None)
    assert tier == "normal"
    assert signals["cross_domain_ge_2"] is False


def test_decide_tier_never_downgrades_explicit_normal():
    """2026-11-23：显式 normal 为下限，auto_tier 不得降回 fast。"""
    from wuxing.config import EngineConfig
    frags = [{"fragment_id": "E", "domain": "execute", "deps": []}]
    cfg = EngineConfig(speed_tier="normal")
    tier, _signals = decide_tier(frags, "写个文件", cfg)
    assert tier == "normal"


def test_decide_tier_keeps_explicit_max():
    from wuxing.config import EngineConfig
    frags = [{"fragment_id": "E", "domain": "execute", "deps": []}]
    tier, _signals = decide_tier(frags, "写个文件", EngineConfig(speed_tier="max"))
    assert tier == "max"
