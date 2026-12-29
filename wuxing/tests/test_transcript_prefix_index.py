"""P3（2026-11-22）：T2 prefix 索引与 prefix 感知遮蔽。"""
from __future__ import annotations

from wuxing.transcript import TranscriptRecorder, TranscriptStore
from wuxing.transcript_summary import apply_summaries


def test_prefix_range_row_does_not_copy_text(tmp_path):
    path = tmp_path / "t2.jsonl"
    rec = TranscriptRecorder(TranscriptStore(path), "task-1")
    seq = rec.prefix_range(prefix="P1", seq_start=1, seq_end=4, count=4,
                           chars=120, status="committed",
                           supersedes=["old"], unit_ids=["F-1"])
    row = TranscriptStore(path).read()[-1]
    assert row["kind"] == "prefix_range"
    assert row["task_prefix"] == "P1"
    assert row["seq_start"] == 1
    assert row["seq_end"] == 4
    assert row["count"] == 4
    assert row["chars"] == 120
    assert row["status"] == "committed"
    assert row["unit_ids"] == ["F-1"]
    assert "text" not in row
    assert seq == row["seq"]


def test_apply_summaries_prefix_filter_does_not_cross_prefix():
    rows = [
        {"seq": 1, "kind": "unit_start", "unit_id": "A1",
         "task_prefix": "A"},
        {"seq": 2, "kind": "unit_start", "unit_id": "B1",
         "task_prefix": "B"},
        {"seq": 3, "kind": "summary", "range": [1, 2], "task_prefix": "A"},
    ]
    active = apply_summaries(rows, prefix="A")
    assert [r.get("unit_id") for r in active
            if r.get("unit_id")] == ["B1"]
    global_active = apply_summaries(rows)
    assert [r.get("unit_id") for r in global_active
            if r.get("unit_id")] == ["B1"]
