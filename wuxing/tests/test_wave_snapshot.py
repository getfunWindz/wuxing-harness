"""A4（2026-11-22）：T2 波次快照 + T1 watermark 投影。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.runner_context import RunnerContextMixin
from wuxing.session_transcript import SessionTranscript
from wuxing.transcript import TranscriptRecorder, TranscriptStore


def test_wave_row_has_watermark(tmp_path):
    path = tmp_path / "t2.jsonl"
    rec = TranscriptRecorder(TranscriptStore(path), "task-1")
    seq = rec.wave(wave_id="w1", ready_ids=["F-1", "F-2"],
                   deps={"F-1": [], "F-2": ["F-1"]},
                   t1_watermark=7, l2_sources=["s1"], limit=8)
    row = TranscriptStore(path).read()[-1]
    assert row["kind"] == "wave"
    assert row["t1_watermark"] == 7
    assert row["ready_ids"] == ["F-1", "F-2"]
    assert row["deps"] == {"F-1": [], "F-2": ["F-1"]}
    assert row["l2_sources"] == ["s1"]
    assert row["limit"] == 8
    assert seq == row["seq"]


def test_wave_end_row(tmp_path):
    path = tmp_path / "t2.jsonl"
    rec = TranscriptRecorder(TranscriptStore(path), "task-1")
    rec.wave(wave_id="w1", ready_ids=["F-1"], deps={"F-1": []},
             t1_watermark=0)
    seq = rec.wave_end(wave_id="w1", results=["F-1"], recheck={"ok": True})
    row = TranscriptStore(path).read()[-1]
    assert row["kind"] == "wave_end"
    assert row["results"] == ["F-1"]
    assert row["recheck"] == {"ok": True}
    assert seq == row["seq"]


class _Ctx(RunnerContextMixin):
    def __init__(self, cfg, t1, root):
        self.cfg = cfg
        self.session_transcript = t1
        self.state_root = root
        self.conversation = None
        self.shared = None
        self.trace = None
        self.emit_event = None
        self._t1_manifest = None


def test_build_unit_messages_respects_watermark(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "OLD"})
    tr.append_message({"role": "user", "content": "NEW"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    messages, _sizes, _src = ctx._build_unit_messages(
        "F-1", "PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None,
        pure=False, domain_id="execute", failure_context="",
        t1_watermark=1)
    contents = [str(m.get("content", "")) for m in messages]
    assert "OLD" in contents
    assert "NEW" not in contents
