"""A1（2026-11-22）：T1 行级 lineage 与 watermark 投影。"""
from __future__ import annotations

from wuxing.session_transcript import SessionTranscript


def test_append_message_with_lineage_keeps_it_out_of_messages(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    seq = tr.append_message(
        {"role": "user", "content": "hi"},
        lineage={"conversation_id": "c1", "task_id": "t1",
                 "fragment_id": "F-1", "unit_id": "F-1", "attempt": 1,
                 "tool_call_id": "", "wave_id": "w1", "kind": "user_turn"})
    row = tr.rows()[-1]
    assert seq == row["seq"]
    assert row["schema_version"] == 2
    assert row["lineage"]["unit_id"] == "F-1"
    msg = tr.messages()[-1]
    assert msg["role"] == "user"
    assert msg["content"] == "hi"
    assert "lineage" not in msg
    assert msg["_t1_kind"] == "user_turn"
    assert msg["_unit_id"] == "F-1"


def test_legacy_rows_have_no_lineage(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "old"})
    row = tr.rows()[-1]
    assert row.get("schema_version") == 2
    assert row.get("lineage") is None


def test_last_seq_and_watermark(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "a"})
    tr.append_message({"role": "assistant", "content": "b"})
    assert tr.last_seq() == 2
    assert [m["content"] for m in tr.messages(watermark=1)] == ["a"]


def test_raw_wins_over_unit_summary(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "RAW"},
                      lineage={"unit_id": "F-1", "kind": "assistant_text"})
    tr.append_message({"role": "assistant", "content": "SUMMARY"},
                      lineage={"unit_id": "F-1", "kind": "unit_summary"})
    contents = [m["content"] for m in tr.messages()]
    assert "RAW" in contents
    assert "SUMMARY" not in contents
    assert "SUMMARY" in [m["content"]
                         for m in tr.messages(include_summaries=True)]


def test_checkpoint_respects_watermark(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "old-a"})
    tr.append_message({"role": "assistant", "content": "old-b"})
    tr.append_checkpoint("OLD-SUMMARY", first_kept_seq=2)
    tr.append_message({"role": "user", "content": "new-c"})
    tr.append_message({"role": "user", "content": "later-d"})
    before = [m["content"] for m in tr.messages(watermark=2)]
    assert not any("OLD-SUMMARY" in c for c in before)  # checkpoint 在 watermark 之后
    assert before == ["old-a", "old-b"]
    mid = [m["content"] for m in tr.messages(watermark=4)]
    assert any("OLD-SUMMARY" in c for c in mid)
    assert "new-c" in mid
    assert "later-d" not in mid
    assert "old-a" not in mid
    after = [m["content"] for m in tr.messages()]
    assert after[-1] == "later-d"
    assert any("OLD-SUMMARY" in c for c in after)
