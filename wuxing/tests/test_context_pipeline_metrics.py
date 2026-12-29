"""批6 收尾：ContextPipeline 静态评估脚本的契约测试（无 LLM）。"""
from __future__ import annotations

from scripts.context_pipeline_metrics import measure


def test_measure_contract():
    result = measure(messages=24)
    for key in ("off_tokens", "on_tokens", "layer_tokens", "order",
                "omitted_8k", "omitted_16k", "over_budget_8k",
                "over_budget_16k", "closure_dedup_chars", "handoff_chars",
                "artifact_index_chars", "manifest_chars", "prefix_stable"):
        assert key in result, key
    assert result["prefix_stable"] is True
    assert result["closure_dedup_chars"] > 0
    assert result["on_tokens"] > result["off_tokens"]
    assert result["handoff_chars"] > 0
    assert result["artifact_index_chars"] > 0
    assert result["manifest_chars"] > 0
    assert "handoff" in result["layer_tokens"]
    assert "artifact_index" in result["layer_tokens"]
    assert "manifest" in result["layer_tokens"]


def test_measure_budget_matrix():
    result = measure(messages=24)
    # 24 × 1200 ASCII ≈ 9.6k tokens：8k 触发裁剪；16k 不裁剪。
    assert result["omitted_8k"]
    assert "manifest" in result["omitted_8k"]
    # 2026-11-30：t1 永不整层丢弃 → 8k 下保留 t1 并 over_budget
    assert "t1" not in result["omitted_8k"]
    assert result["over_budget_8k"] is True
    assert result["omitted_16k"] == []
    assert result["over_budget_16k"] is False


def test_measure_cap_scenario():
    result = measure(messages=24)
    assert result["trimmed_16k_cap"]["t1"]["dropped"] > 0
    assert "t1" not in result["omitted_16k_cap"]
    assert result["over_budget_16k_cap"] is False
