"""A5（2026-11-22）：波末按拓扑序提交 T1 + 崩溃重放 + token checkpoint。"""
from __future__ import annotations

from wuxing.orchestrator import Orchestrator
from wuxing.session_transcript import SessionTranscript
from wuxing.transcript import TranscriptRecorder, TranscriptStore


def test_wave_commit_orders_by_topo(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "task"})
    results = [
        {"unit_id": "F-2", "domain": "execute", "status": "ok",
         "reply": "B done", "t1_delta": [{"role": "user", "content": "B"}]},
        {"unit_id": "F-1", "domain": "execute", "status": "ok",
         "reply": "A done", "t1_delta": [{"role": "user", "content": "A"}]},
    ]
    order = {"F-1": 0, "F-2": 1}
    ranges = Orchestrator._commit_wave_t1(tr, results, order=order,
                                          wave_id="w1")
    assert [m["content"] for m in tr.messages()][:3] == ["task", "A", "B"]
    assert ranges["F-1"][0] < ranges["F-2"][0]
    assert tr.rows()[1]["lineage"]["wave_id"] == "w1"
    # summary 行带 lineage（closure/raw-wins 可识别）
    assert any((r.get("lineage") or {}).get("kind") == "unit_summary"
               for r in tr.rows())


def test_wave_commit_writes_t2_buffer_and_wave_end(tmp_path):
    t1 = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    t2_path = tmp_path / "t2.jsonl"
    rec = TranscriptRecorder(TranscriptStore(t2_path), "task-1")
    results = [{"unit_id": "F-1", "domain": "execute", "status": "ok",
                "reply": "done", "t1_delta": [
                    {"role": "user", "content": "A"}]}]
    Orchestrator._commit_wave_t1(t1, results, order={"F-1": 0},
                                 wave_id="w1", t2=rec)
    kinds = [r["kind"] for r in rec.store.read()]
    assert "unit_t1" in kinds
    assert "wave_end" in kinds


def test_wave_commit_recovers_from_t2_buffer(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "task"})
    rec = TranscriptRecorder(TranscriptStore(tmp_path / "t2.jsonl"), "t")
    rec.unit_t1(wave_id="w1", unit_id="F-2", topo_index=1,
                messages=[{"role": "user", "content": "B"}])
    rec.unit_t1(wave_id="w1", unit_id="F-1", topo_index=0,
                messages=[{"role": "user", "content": "A"}])
    # 模拟崩溃：未调用 _commit_wave_t1
    Orchestrator._recover_t1_from_t2(tr, rec.store.read())
    assert [m["content"] for m in tr.messages()] == ["task", "A", "B"]


def test_recover_isolates_task_ids(tmp_path):
    """同会话 unit_id 复用：旧任务的 F-1 不得让新任务 pending 被跳过。"""
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "OLD"},
                      lineage={"task_id": "task-1", "unit_id": "F-1",
                               "kind": "assistant_text"})
    rec = TranscriptRecorder(TranscriptStore(tmp_path / "t2.jsonl"), "task-2")
    rec.unit_t1(wave_id="w0", unit_id="F-1", topo_index=0,
                messages=[{"role": "user", "content": "NEW",
                           "_t1_kind": "assistant_text"}])
    Orchestrator._recover_t1_from_t2(tr, rec.store.read())
    contents = [m["content"] for m in tr.messages()]
    assert "OLD" in contents
    assert "NEW" in contents


def test_checkpoint_token_mode(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "x" * 4000})
    tr.append_message({"role": "assistant", "content": "y" * 4000})
    seq = tr.ensure_checkpoint(max_tokens=1000, keep_tokens=500)
    assert seq is not None
    assert any(r.get("kind") == "checkpoint" for r in tr.rows())


def test_orchestrator_wave_commit_writes_t1_and_t2(tmp_path):
    """集成：编排器同波两单元 → T1 raw+summary 按 topo；T2 wave/unit_t1。"""
    from wuxing.config import EngineConfig
    from wuxing.llm.mock import MockLlmProvider
    from wuxing.orchestrator import Orchestrator
    from wuxing.registry import DomainRegistry
    from wuxing.tools.loader import load_tools
    from wuxing.workspace import Workspace

    cfg = EngineConfig(session_transcript_enabled=True,
                       max_parallel_units=2, max_loop_rounds=2,
                       max_unit_budget=2)
    ws = Workspace(tmp_path)
    t1 = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    t1.append_user_turn("task")
    t2 = TranscriptRecorder(TranscriptStore(tmp_path / "t2.jsonl"), "task")
    orch = Orchestrator(cfg, DomainRegistry(cfg), ws, MockLlmProvider(),
                        load_tools(ws), session_transcript=t1)
    orch.transcript = t2
    frags = [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "execute: a"},
        {"fragment_id": "F-2", "domain": "execute", "deps": [],
         "text": "execute: b"},
    ]
    results = orch.run(frags, "task")
    assert len(results) == 2
    kinds = [(r.get("lineage") or {}).get("kind") for r in t1.rows()
             if r.get("kind") == "message"]
    assert "assistant_text" in kinds
    assert "tool_result" in kinds
    assert "unit_summary" in kinds
    unit_order = [(r.get("lineage") or {}).get("unit_id") for r in t1.rows()
                  if (r.get("lineage") or {}).get("kind") == "assistant_text"]
    assert unit_order.index("F-1") < unit_order.index("F-2")
    wave_rows = [r for r in t2.store.read() if r.get("kind") == "wave"]
    assert wave_rows and wave_rows[0]["t1_watermark"] == 1
    assert any(r.get("kind") == "wave_end" for r in t2.store.read())
