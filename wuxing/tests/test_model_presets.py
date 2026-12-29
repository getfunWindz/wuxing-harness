"""模型预设解析（2026-11-14）——厂商数据 / 覆盖 / effort 收敛。"""
from wuxing.model_presets import effective_settings, lookup, normalize_model_id


def test_normalize_strips_vendor_prefix():
    assert normalize_model_id("deepseek/deepseek-chat") == "deepseek-chat"
    assert normalize_model_id("Pro/deepseek-ai/DeepSeek-V3.2") == "deepseek-v3.2"
    assert normalize_model_id("  GLM-5.3  ") == "glm-5.3"


def test_deepseek_preset_matches_official():
    p = lookup("deepseek-flash", "deepseek")
    assert p["context_window"] == 1_000_000
    assert p["max_tokens"] == 384_000
    assert p["efforts"] == ["low", "high", "max"]
    assert p["max_tokens_field"] == "max_tokens"


def test_glm_and_kimi_and_mimo_presets():
    glm = lookup("glm-5.3", "zhipu")
    assert (glm["context_window"], glm["max_tokens"]) == (1_000_000, 131_072)
    kimi = lookup("kimi-k3", "moonshot")
    assert (kimi["context_window"], kimi["max_tokens"]) == (1_048_576, 131_072)
    mimo = lookup("mimo-v2.6-flash", "xiaomi")
    assert (mimo["context_window"], mimo["max_tokens"]) == (1_048_576, 131_072)


def test_openai_uses_max_completion_tokens():
    gpt = lookup("gpt-5.2", "openai")
    assert gpt["max_tokens_field"] == "max_completion_tokens"
    assert gpt["context_window"] == 400_000


def test_unknown_model_is_not_guessed():
    assert lookup("totally-unknown-model", "openrouter") is None
    eff = effective_settings("totally-unknown-model", "openrouter")
    assert eff["known"] is False
    assert eff["context_window"] is None
    assert eff["max_tokens"] is None
    assert eff["temperature"] is None
    assert eff["reasoning_effort"] is None


def test_default_effort_is_middle_supported_tier():
    # 用户口径：默认取「支持档位的中间一档」（奇数正中、偶数偏下；off 不计入）
    assert effective_settings("deepseek-flash", "deepseek")["reasoning_effort"] == "high"
    assert effective_settings("gpt-5.2", "openai")["reasoning_effort"] == "medium"
    # 3 档：low/high/max → high
    assert effective_settings("glm-5.3", "zhipu")["reasoning_effort"] == "high"
    # 构造 3 档无 medium：minimal/low/high → low（不是向上收敛到 high）
    cat = {"models": {"t": {"efforts": ["minimal", "low", "high"]}},
           "defaults": {"temperature": None}, "providers": {}, "patterns": []}
    assert effective_settings("t", None, catalog=cat)["reasoning_effort"] == "low"
    # 偶数档：low/high → 偏下的中间（low）
    cat2 = {"models": {"u": {"efforts": ["low", "high"]}},
            "defaults": {}, "providers": {}, "patterns": []}
    assert effective_settings("u", None, catalog=cat2)["reasoning_effort"] == "low"


def test_middle_effort_excludes_off():
    from wuxing.model_presets import middle_effort
    assert middle_effort(["none", "low", "high", "max"]) == "high"
    assert middle_effort(["none", "minimal", "low", "medium", "high"]) == "low"
    assert middle_effort(["minimal", "low", "medium", "high", "xhigh"]) == "medium"
    assert middle_effort([]) is None


def test_user_override_wins():
    eff = effective_settings("deepseek-flash", "deepseek",
                             {"context_window": 128_000, "temperature": 0.0,
                              "max_tokens": 4096})
    assert eff["context_window"] == 128_000
    assert eff["temperature"] == 0.0
    assert eff["max_tokens"] == 4096


def test_model_without_reasoning_effort_support_sends_none():
    eff = effective_settings("kimi-k2.6", "moonshot")
    assert eff["efforts"] == []
    assert eff["reasoning_effort"] is None
