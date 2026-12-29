"""批5b：三臂语言实验（zh / en / en+简洁）。"""
from __future__ import annotations

from scripts.speed_baseline import arm_config, arms_for
from wuxing.config import EngineConfig


def test_arms_for_prompt3():
    assert arms_for("prompt3") == ("zh", "en", "concise")
    assert arms_for("t1") == ("off", "on")


def test_prompt3_arms_differ_only_in_language_and_brevity():
    base = EngineConfig()
    zh = arm_config(base, "zh", "prompt3")
    en = arm_config(base, "en", "prompt3")
    concise = arm_config(base, "concise", "prompt3")
    assert zh.prompt_language == "zh"
    assert zh.concise_output_enabled is False
    assert en.prompt_language == "en"
    assert en.concise_output_enabled is False
    assert concise.prompt_language == "en"
    assert concise.concise_output_enabled is True
    assert en.response_language == "auto"
    assert concise.response_language == "auto"
    for cfg in (zh, en, concise):
        assert cfg.speed_tier == "normal" and cfg.auto_tier is False
        assert cfg.session_transcript_enabled is False
