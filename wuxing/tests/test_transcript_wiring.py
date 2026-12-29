import json

from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.llm.mock import MockLlmProvider


def _run(tmp_path, **flags):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = EngineConfig(use_real_shape=False, fsc_enabled=False,
                       speed_tier="normal", **flags)
    eng = Engine(cfg=cfg, workdir=ws, llm=MockLlmProvider())
    eng.run_task("写一个 hello 文件", conversation=None)
    files = list((ws / ".wuxing" / "transcripts").glob("*.jsonl"))
    rows = ([json.loads(x) for x in
             files[0].read_text(encoding="utf-8").splitlines()] if files else [])
    return ws, rows


def test_transcript_wiring_default_on(tmp_path):
    _, rows = _run(tmp_path)
    assert rows
    assert any(r["kind"] == "unit_start" for r in rows)


def test_transcript_wiring_can_be_disabled(tmp_path):
    ws, rows = _run(tmp_path, transcript_enabled=False)
    assert rows == []
    assert not (ws / ".wuxing" / "transcripts").exists()


def test_transcript_wiring_records_task_unit_and_phases(tmp_path):
    _, rows = _run(tmp_path, transcript_enabled=True)
    kinds = [r["kind"] for r in rows]
    assert kinds[0] == "task"
    assert "phase" in kinds
    assert "unit_start" in kinds and "unit_end" in kinds
    assert any(r.get("domain") == "plan" for r in rows
               if r["kind"] == "unit_start")
    seqs = [r["seq"] for r in rows]
    assert seqs == sorted(seqs)


def test_transcript_wiring_records_assistant_and_tool_results(tmp_path):
    _, rows = _run(tmp_path, transcript_enabled=True)
    kinds = [r["kind"] for r in rows]
    assert "assistant" in kinds and "tool_result" in kinds
    a = next(r for r in rows if r["kind"] == "assistant")
    assert a["unit_id"] and a["round"] >= 1
    t = next(r for r in rows if r["kind"] == "tool_result")
    assert t["tool"] and t["call_id"]
