"""T1 长会话：配置叠加与 trace 计数（不跑真实模型）。"""
import json

from scripts.t1_long_session import session_overlay, summarize_trace


def test_session_overlay_forces_t1_and_window():
    cfg = session_overlay(model="deepseek-v4-pro", window=40000,
                          llm="deepseek:deepseek-v4-pro")
    assert cfg["session_transcript_enabled"] is True
    assert cfg["context_pipeline_enabled"] is True
    assert cfg["model_context_windows"]["deepseek-v4-pro"] == 40000
    assert cfg["llm"] == "deepseek:deepseek-v4-pro"
    assert cfg["fsc_l1_scoring_enabled"] is False
    on = session_overlay(model="deepseek-v4-pro", window=40000,
                         llm="deepseek:deepseek-v4-pro", l1_scoring=True)
    assert on["fsc_l1_scoring_enabled"] is True


def test_summarize_trace_counts(tmp_path):
    p = tmp_path / "trace.jsonl"
    rows = [
        {"event": "session_transcript_checkpoint", "seq": 10},
        {"event": "context_over_budget", "unit_id": "U"},
        {"event": "fsc_supplement", "count": 2, "chars": 300},
        {"event": "fsc_supplement", "count": 0, "chars": 0},
        {"event": "llm_call", "input": 100, "output": 20,
         "cache_read": 50, "cache_write": 0},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    got = summarize_trace(p)
    assert got["checkpoints"] == 1
    assert got["over_budget"] == 1
    assert got["supplements"] == 2
    assert got["supplement_chars"] == 300
    assert got["input_tokens"] == 100
    assert got["llm_calls"] == 1
