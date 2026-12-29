"""P3 收尾（2026-11-23）：checkpoint covers + 缺失 seq index_gap。"""
from __future__ import annotations

import json

from wuxing.session_transcript import SessionTranscript
from wuxing.transcript import TranscriptRecorder, TranscriptStore
from wuxing.transcript_summary import apply_summaries, missing_seq_ranges


def test_missing_seq_ranges():
    rows = [{"seq": 1}, {"seq": 2}, {"seq": 5}, {"seq": 7}]
    assert missing_seq_ranges(rows, 1, 7) == [[3, 4], [6, 6]]
    assert missing_seq_ranges(rows, 1, 2) == []
    assert missing_seq_ranges([], 3, 4) == [[3, 4]]


def test_checkpoint_record_covers_folded_prefix_ranges(tmp_path):
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(4):
        t.append_message({"role": "assistant", "content": f"a{i}-" + "x" * 120},
                         lineage={"task_prefix": "p1"})
    for i in range(4):
        t.append_message({"role": "assistant", "content": f"b{i}-" + "x" * 120},
                         lineage={"task_prefix": "p2"})
    assert t.ensure_checkpoint(max_chars=200, keep_chars=100) is not None
    rows = t.rows()
    checkpoint = next(r for r in rows if r.get("kind") == "checkpoint")
    covers = checkpoint.get("covers") or []
    prefixes = {c["task_prefix"] for c in covers}
    assert {"p1", "p2"} <= prefixes
    for c in covers:
        assert c["seq_start"] <= c["seq_end"]


def test_summary_records_index_gap(tmp_path):
    store = TranscriptStore(tmp_path / "t2.jsonl")
    rows = [{"seq": 1, "kind": "assistant", "text": "m1"},
            {"seq": 2, "kind": "assistant", "text": "m2"},
            {"seq": 5, "kind": "assistant", "text": "m5"},
            {"seq": 6, "kind": "assistant", "text": "m6"}]
    store.path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8")
    rec = TranscriptRecorder(store, "T1")
    assert rec.ensure_summary(max_entries=0, keep_entries=0,
                              token_budget=0) is not None
    summary = next(r for r in store.read() if r.get("kind") == "summary")
    assert summary.get("index_gap") == [[3, 4]]


def test_ensure_summary_cuts_at_complete_unit_boundary(tmp_path):
    """P3：切点落在单元中间时，回退到最近的 unit_end（保留区仍是完整单元）。"""
    store = TranscriptStore(tmp_path / "t2.jsonl")
    rows = [
        {"seq": 1, "kind": "task", "text": "T"},
        {"seq": 2, "kind": "unit_start", "unit_id": "U1"},
        {"seq": 3, "kind": "assistant", "text": "a"},
        {"seq": 4, "kind": "unit_end", "unit_id": "U1", "status": "ok"},
        {"seq": 5, "kind": "unit_start", "unit_id": "U2"},
        {"seq": 6, "kind": "assistant", "text": "b"},
        {"seq": 7, "kind": "tool_result", "text": "c"},
        {"seq": 8, "kind": "unit_end", "unit_id": "U2", "status": "ok"},
    ]
    store.path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8")
    rec = TranscriptRecorder(store, "T1")
    # keep_entries=2 → 原始切点 seq=6（U2 的 assistant，单元中间）
    assert rec.ensure_summary(max_entries=0, keep_entries=2,
                              token_budget=0) is not None
    summary = next(r for r in store.read() if r.get("kind") == "summary")
    assert summary["range"] == [1, 4]
    active = apply_summaries(store.read())
    assert {r.get("seq") for r in active} >= {5, 6, 7, 8}
