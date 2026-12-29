"""closure 双写（2026-11-18）：旁路 JSON + T1 主 transcript 叙述。"""
import json
import pathlib
import tempfile

from wuxing.closure import build_closure, save_closure
from wuxing.context_handoff import AcceptanceItem


def _closure():
    return build_closure(
        task_id="T1", phase="task", intent="完成登录接口",
        acceptance=[AcceptanceItem(id="A1", criterion="产物存在：auth.py",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "auth.py"}],
        provenance={"source": "task_end", "derived": True})


def test_save_closure_is_idempotent(tmp_path):
    closure = _closure()
    first = save_closure(tmp_path, closure)
    second = save_closure(tmp_path, closure)
    assert first == second
    files = list((pathlib.Path(tmp_path) / ".wuxing" / "closures")
                 .glob("*.json"))
    assert len(files) == 1
    row = json.loads(files[0].read_text(encoding="utf-8"))
    assert row["closure_id"] == closure["closure_id"]
    assert row["side"]["acceptance"][0]["id"] == "A1"


def test_engine_writes_closure_and_mirrors_to_t1(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider

    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(
        workdir=workdir, llm=create_provider("mock"), auto_confirm=True,
        cfg=EngineConfig(session_transcript_enabled=True,
                         closure_enabled=True))
    engine.run_task("写一个 hello 文件", conversation=conv)
    files = list((workdir / ".wuxing" / "closures").glob("*.json"))
    assert len(files) == 1
    row = json.loads(files[0].read_text(encoding="utf-8"))
    assert row["side"]["intent"] == "写一个 hello 文件"
    assert row["side"]["acceptance"]
    assert row["conflicts"] == []
    t1 = engine._transcript_t1
    mirrored = [m for m in t1.messages()
                if m.get("_closure_id") == row["closure_id"]]
    assert len(mirrored) == 1
    assert row["main_text"] in mirrored[0]["content"]
    assert mirrored[0].get("_t1_kind") == "closure"
    t2_rows = []
    for path in (workdir / ".wuxing" / "transcripts").glob("*.jsonl"):
        t2_rows.extend(json.loads(line) for line in
                       path.read_text(encoding="utf-8").splitlines()
                       if line.strip())
    closure_rows = [r for r in t2_rows if r.get("kind") == "closure"]
    assert len(closure_rows) == 1
    assert closure_rows[0]["closure_id"] == row["closure_id"]
    assert closure_rows[0]["conflicts"] == []
    ledgers = [m for m in t1.messages() if m.get("_pinned_ledger")]
    assert ledgers
    assert "A1" in ledgers[0]["content"]


def test_close_task_records_conflict_between_main_and_side(tmp_path):
    from types import SimpleNamespace

    from wuxing.closure import load_closures
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    from wuxing.protocols import Artifact
    from wuxing.session_transcript import SessionTranscript

    engine = object.__new__(Engine)
    engine.isolated = False
    engine.cfg = EngineConfig(closure_enabled=True)
    engine.state_root = tmp_path
    engine.trace = None
    engine.orchestrator = SimpleNamespace(conversation=None)
    engine._mode_id = lambda conversation: "m"
    t1 = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t1.append_user_turn("主任务")
    t1.append_message({
        "role": "assistant", "_unit_id": "U-1",
        "content": "[单元 U-1 · execute] 状态：ok\n产物：main.py"})
    engine._transcript_t1 = t1
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    engine._transcript_t2 = TranscriptRecorder(
        TranscriptStore(tmp_path / "t2.jsonl"), "T1")
    closure_id = engine._close_task(
        "旁路任务", [], [Artifact(path="side.py", kind="code")], "done")
    assert closure_id
    rows = load_closures(tmp_path)
    assert len(rows) == 1
    kinds = [c["kind"] for c in rows[0]["conflicts"]]
    assert "intent_mismatch" in kinds
    assert "artifact_not_in_main" in kinds
    assert "artifact_not_in_side" in kinds
    mirrored = [m for m in t1.messages()
                if m.get("_closure_id") == closure_id]
    assert mirrored and "冲突" in mirrored[0]["content"]
    assert mirrored[0]["_authority"] == "side"
    assert mirrored[0]["_conflicts"]
    t2_rows = (tmp_path / "t2.jsonl").read_text(
        encoding="utf-8").splitlines()
    closure_rows = [json.loads(line) for line in t2_rows
                    if line.strip() and
                    json.loads(line).get("kind") == "closure"]
    assert len(closure_rows) == 1
    assert {c["kind"] for c in closure_rows[0]["conflicts"]} >= {
        "intent_mismatch", "artifact_not_in_main", "artifact_not_in_side"}


def test_engine_closure_off_by_default(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider

    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(workdir=workdir, llm=create_provider("mock"),
                    auto_confirm=True, cfg=EngineConfig())
    engine.run_task("写一个 hello 文件", conversation=conv)
    assert not (workdir / ".wuxing" / "closures").exists()
