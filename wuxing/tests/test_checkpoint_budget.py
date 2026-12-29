"""C 方案（2026-11-30）：checkpoint 的预算/保留按窗口钳制（支持 5k 窗口）。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.context_budget import checkpoint_budget
from wuxing.context_preview import estimate_tokens
from wuxing.session_transcript import SessionTranscript


def test_checkpoint_budget_large_window_unchanged():
    max_tokens, keep = checkpoint_budget(EngineConfig(), 200_000)
    assert max_tokens == 183_616
    assert keep == 20_000


def test_checkpoint_budget_small_window_clamped():
    max_tokens, keep = checkpoint_budget(EngineConfig(), 5_000)
    assert max_tokens == 3_750
    assert 0 < keep < max_tokens


def test_checkpoint_budget_invalid_window_disabled():
    assert checkpoint_budget(EngineConfig(), 0) == (0, 0)


def test_checkpoint_triggers_on_small_window(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_user_turn("PINNED")
    for i in range(60):
        tr.append_message({"role": "user" if i % 2 == 0 else "assistant",
                           "content": f"M{i}-" + "x" * 300})
    max_tokens, keep = checkpoint_budget(EngineConfig(), 5_000)
    seq = tr.ensure_checkpoint(max_tokens=max_tokens, keep_tokens=keep,
                               estimator=estimate_tokens)
    assert seq is not None
    contents = [str(m.get("content", ""))
                for m in tr.messages(include_summaries=True)]
    assert any("PINNED" in c for c in contents)
    assert any("M59-" in c for c in contents)
    assert not any("M0-" in c for c in contents)
