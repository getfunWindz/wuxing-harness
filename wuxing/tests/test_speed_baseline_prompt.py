"""批5：语言实验臂与回复语言指标（2026-11-23）。"""
from __future__ import annotations

from scripts.speed_baseline import (
    arm_config,
    cjk_ratio,
    plan_cjk,
    reply_stats,
)
from wuxing.config import EngineConfig


def test_prompt_arms_zh_and_en():
    base = EngineConfig()
    zh = arm_config(base, "off", "prompt")
    en = arm_config(base, "on", "prompt")
    assert zh.prompt_language == "zh"
    assert en.prompt_language == "en"
    assert en.response_language == "auto"
    assert zh.speed_tier == "normal" and zh.auto_tier is False
    assert en.speed_tier == "normal" and en.auto_tier is False
    assert zh.session_transcript_enabled is False
    assert en.session_transcript_enabled is False


def test_cjk_ratio_counts_chinese_only():
    assert cjk_ratio("中文abc") == 0.4
    assert cjk_ratio("") == 0.0
    assert cjk_ratio("english only") == 0.0
    assert cjk_ratio("   ") == 0.0


def test_reply_stats_uses_last_non_empty_unit_reply():
    class U:
        def __init__(self, reply, status="ok", failure_class=""):
            self.reply = reply
            self.status = status
            self.failure_class = failure_class
            self.error = None

    units = [U("第一段"), U(""), U("结论：通过", status="failed",
                                  failure_class="contract")]
    stats = reply_stats(units)
    assert stats["reply_chars"] == len("结论：通过")
    assert stats["reply_cjk"] >= 0.7
    assert stats["contract_fails"] == 1
    assert stats["unit_failures"] == 1


def test_reply_stats_empty_units():
    stats = reply_stats([])
    assert stats == {"reply_chars": 0, "reply_cjk": 0.0,
                     "contract_fails": 0, "unit_failures": 0}


def test_plan_cjk_reads_plan_artifact(tmp_path):
    content = """实施计划
1. 写文件
2. 跑测试
"""
    (tmp_path / "plan.md").write_text(content, encoding="utf-8")
    assert plan_cjk(tmp_path) > 0.5
    assert plan_cjk(tmp_path / "missing") == 0.0


def test_plan_cjk_falls_back_to_plans_dir(tmp_path):
    plans = tmp_path / "plans"
    plans.mkdir()
    content = """# 方案计划
写文件并测试
"""
    (plans / "greeter-plan.md").write_text(content, encoding="utf-8")
    assert plan_cjk(tmp_path) > 0.5


def test_plan_cjk_prefers_unit_deliverables(tmp_path):
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    content = "方案：先写实现，再跑测试"
    (plan_dir / "demo-plan.md").write_text(content, encoding="utf-8")

    class U:
        domain_id = "plan"

        def __init__(self):
            self.deliverables = ["plan/demo-plan.md"]

    assert plan_cjk(tmp_path, [U()]) > 0.5
