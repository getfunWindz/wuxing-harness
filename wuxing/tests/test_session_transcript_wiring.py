"""T1 接线（2026-11-18）：主 transcript 作为消息来源 + 双重历史守卫。

T1 = `SessionTranscript`（主，模型可见）；T2 = `TranscriptRecorder`（旁路台账）。
"""
import pathlib
import tempfile

from wuxing.config import EngineConfig
from wuxing.conversation import ConversationState
from wuxing.protocols import Artifact
from wuxing.registry import DomainRegistry
from wuxing.runner import Runner
from wuxing.session_transcript import (
    SessionTranscript,
    append_unit_summary,
)
from wuxing.tools.loader import load_tools
from wuxing.workspace import Workspace


class _SeenLlm:
    """捕获首轮装配消息（T1 投影断言用）。"""

    def __init__(self):
        self.seen = []

    def name(self):
        return "seen"

    def chat(self, messages, tools=None):
        from wuxing.llm.tool_results import ToolCallResult
        self.seen.append([dict(m) for m in messages])
        return ToolCallResult(text="完成", tool_calls=[
            {"name": "write_artifact",
             "arguments": {"path": "x.md", "kind": "result", "content": "v"}}])


def _conv(tmp_path, digest=""):
    state = ConversationState(pathlib.Path(tmp_path) / "conv.jsonl")
    state.append_turn(1, "上一轮聚合历史", ["a.md"], summary="ok",
                      fragment_digest=digest)
    return state


def _t1(tmp_path):
    transcript = SessionTranscript(pathlib.Path(tmp_path) / "t1.jsonl",
                                   session_id="S1")
    transcript.append_user_turn("第一轮主任务")
    transcript.append_message({"role": "assistant", "content": "第一轮完成"})
    return transcript


def _runner(tmp_path, conv, transcript):
    ws = Workspace(pathlib.Path(tmp_path))
    cfg = EngineConfig(projection_enabled=False, fsc_enabled=True,
                       session_transcript_enabled=True)
    llm = _SeenLlm()
    runner = Runner(cfg, DomainRegistry(cfg), ws, llm, load_tools(ws),
                    conversation=conv, session_transcript=transcript)
    return runner, llm


def test_t1_is_projection_source(tmp_path):
    conv = _conv(tmp_path)
    runner, llm = _runner(tmp_path, conv, _t1(tmp_path))
    runner.run_unit("U-1", "execute", {"goal": "g", "task": "t"})
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert llm.seen[0][0]["role"] == "system"
    assert any("第一轮主任务" in c for c in contents)
    assert any("第一轮完成" in c for c in contents)


def test_t1_suppresses_aggregated_history_and_digest(tmp_path):
    conv = _conv(tmp_path, digest="[上一轮碎片上下文]\n- 旧摘要")
    runner, llm = _runner(tmp_path, conv, _t1(tmp_path))
    runner.run_unit("U-1", "execute", {"goal": "g", "task": "t"})
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert not any(c.startswith("[会话历史]") for c in contents)
    assert not any(c.startswith("[上一轮碎片上下文]") for c in contents)
    assert not any("上一轮聚合历史" in c for c in contents)


def test_t1_active_blocks_digest_even_if_history_source_off(tmp_path):
    from wuxing.context_sources import save

    conv = _conv(tmp_path, digest="[上一轮碎片上下文]\n- 旧摘要")
    runner, llm = _runner(tmp_path, conv, _t1(tmp_path))
    save(runner.ws.root, "units", "U-1",
         {"history": False, "digest": True})
    runner.run_unit("U-1", "execute", {"goal": "g", "task": "t"})
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert not any(c.startswith("[上一轮碎片上下文]") for c in contents)
    assert not any(c.startswith("[会话历史]") for c in contents)


def test_t1_absent_keeps_legacy_history(tmp_path):
    runner, llm = _runner(tmp_path, _conv(tmp_path), None)
    runner.run_unit("U-1", "execute", {"goal": "g", "task": "t"})
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert any(c.startswith("[会话历史]") for c in contents)


def test_side_authority_drops_conflicting_failed_unit(tmp_path):
    from wuxing.session_transcript import SessionTranscript

    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    transcript.append_user_turn("任务")
    transcript.append_message({
        "role": "assistant", "_unit_id": "U-1",
        "content": "[单元 U-1 · execute] 状态：failed\n产物：a.py"})
    transcript.append_message({
        "role": "assistant", "_closure_id": "C1", "_authority": "side",
        "_conflicts": [{"kind": "failed_unit_vs_status",
                        "main": ["U-1"], "side": ["done"]}],
        "content": "[任务收口 C1]\n冲突：1 项"})
    messages = transcript.messages()
    assert not any(m.get("_unit_id") == "U-1" for m in messages)
    assert any(m.get("_closure_id") == "C1" for m in messages)


def test_side_authority_drops_conflicting_artifact_path(tmp_path):
    from wuxing.session_transcript import SessionTranscript

    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    transcript.append_user_turn("任务")
    transcript.append_message({
        "role": "assistant", "_unit_id": "U-1",
        "content": "[单元 U-1 · execute] 状态：ok\n产物：a.py、b.py"})
    transcript.append_message({
        "role": "assistant", "_closure_id": "C1", "_authority": "side",
        "_conflicts": [{"kind": "artifact_not_in_side",
                        "main": ["b.py"], "side": []}],
        "content": "[任务收口 C1]\n冲突：1 项"})
    content = next(m["content"] for m in transcript.messages()
                   if m.get("_unit_id") == "U-1")
    assert "a.py" in content and "b.py" not in content


def test_side_authority_no_conflicts_keeps_messages(tmp_path):
    from wuxing.session_transcript import SessionTranscript

    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    transcript.append_user_turn("任务")
    transcript.append_message({
        "role": "assistant", "_unit_id": "U-1",
        "content": "[单元 U-1 · execute] 状态：ok"})
    transcript.append_message({
        "role": "assistant", "_closure_id": "C1", "_authority": "side",
        "_conflicts": [], "content": "[任务收口 C1]"})
    assert any(m.get("_unit_id") == "U-1" for m in transcript.messages())


def test_unit_summary_is_appended_with_refs(tmp_path):
    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    append_unit_summary(
        transcript, unit_id="U-1", domain="execute", status="ok",
        artifacts=[Artifact(path="a.md", kind="code")],
        deliverables=["b.md"], reply="完成", logs=[
            "[tool] write_file a.md", "[tool:error] run pytest"])
    content = transcript.messages()[-1]["content"]
    assert "U-1" in content and "a.md" in content and "b.md" in content
    assert "write_file" in content and "pytest" in content
    assert transcript.messages()[-1]["role"] == "assistant"


def test_messages_max_chars_keeps_pinned_and_newest(tmp_path):
    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    transcript.append_user_turn("初始任务")
    for _ in range(10):
        transcript.append_message({"role": "assistant",
                                   "content": "x" * 100})
    messages = transcript.messages(max_chars=300)
    assert messages[0]["content"] == "初始任务"
    assert sum(len(str(m.get("content", ""))) for m in messages) <= 300
    assert messages[-1]["content"] == "x" * 100


def test_fsc_scope_round_forced_when_t1_active():
    from wuxing.orchestrator import Orchestrator
    from wuxing.session_pool import SessionPool

    obj = object.__new__(Orchestrator)
    obj.cfg = EngineConfig(session_transcript_enabled=True)
    obj.session_transcript = object()
    obj._task_round = 4
    assert obj._fsc_scope_round() == 4

    pool = SessionPool(retention_rounds=0)
    key = ("execute", frozenset({"docs"}))
    pool.retain(key, "execute", [{"role": "user", "content": "old"}],
                unit_id="U-1", current_round=1, scope_round=1)
    assert pool.match("execute", key, 4,
                      scope_round=obj._fsc_scope_round()) is None


def test_fsc_scope_round_legacy_when_t1_inactive():
    from wuxing.orchestrator import Orchestrator
    obj = object.__new__(Orchestrator)
    obj.cfg = EngineConfig()
    obj.session_transcript = None
    obj._task_round = 4
    assert obj._fsc_scope_round() is None


def test_two_instances_share_monotonic_seq(tmp_path):
    path = tmp_path / "t1.jsonl"
    first = SessionTranscript(path, session_id="S1")
    second = SessionTranscript(path, session_id="S1")
    first.append_message({"role": "user", "content": "a"})
    second.append_message({"role": "assistant", "content": "b"})
    first.append_message({"role": "user", "content": "c"})
    seqs = [row["seq"] for row in first.rows()]
    assert seqs == [1, 2, 3]


def test_projection_listens_but_does_not_inject_when_t1_active(tmp_path):
    import json

    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider

    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(
        workdir=workdir, llm=create_provider("mock"), auto_confirm=True,
        cfg=EngineConfig(session_transcript_enabled=True,
                         projection_enabled=True))
    engine.run_task("写一个 hello 文件", conversation=conv)
    rows = [json.loads(line) for line in
            (workdir / ".wuxing" / "trace.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()]
    events = [row.get("event") for row in rows]
    assert "projection_observe_only" in events
    assert "projection_applied" not in events


def test_task_header_after_system_and_stable_across_units(tmp_path):
    runner, llm = _runner(tmp_path, _conv(tmp_path), _t1(tmp_path))
    runner.run_unit("U-1", "execute", {"goal": "g1", "task": "t"})
    runner.run_unit("U-2", "execute", {"goal": "g2", "task": "t"})
    first = llm.seen[0]
    second = llm.seen[1]
    assert first[0]["role"] == "system"
    assert first[1]["content"].startswith("[任务头]")
    assert second[1]["content"] == first[1]["content"]
    assert "g1" not in first[1]["content"]


def test_t1_manifest_trace_emitted(tmp_path):
    import json

    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider

    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(
        workdir=workdir, llm=create_provider("mock"), auto_confirm=True,
        cfg=EngineConfig(session_transcript_enabled=True))
    engine.run_task("写一个 hello 文件", conversation=conv)
    rows = [json.loads(line) for line in
            (workdir / ".wuxing" / "trace.jsonl")
            .read_text(encoding="utf-8").splitlines() if line.strip()]
    manifests = [r for r in rows
                 if r.get("event") == "session_transcript_t1_manifest"]
    assert manifests
    assert "t1" in manifests[0]["layers"]
    assert manifests[0]["total_tokens"] > 0


def test_engine_t1_on_by_default(tmp_path):
    """2026-12-11 Q8=B：T1 新机制随默认开。"""
    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider
    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(workdir=workdir, llm=create_provider("mock"),
                    auto_confirm=True, cfg=EngineConfig())
    engine.run_task("写一个 hello 文件", conversation=conv)
    assert engine._transcript_t1 is not None
    assert (workdir / ".wuxing" / "transcripts" / "t1").exists()


def test_engine_t1_can_be_disabled(tmp_path):
    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider
    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(workdir=workdir, llm=create_provider("mock"),
                    auto_confirm=True,
                    cfg=EngineConfig(session_transcript_enabled=False))
    engine.run_task("写一个 hello 文件", conversation=conv)
    assert engine._transcript_t1 is None
    assert not (workdir / ".wuxing" / "transcripts" / "t1").exists()


def test_engine_t1_shared_across_turns_of_same_conversation(tmp_path):
    from wuxing.engine import Engine
    from wuxing.llm.factory import create_provider
    workdir = pathlib.Path(tempfile.mkdtemp())
    conv = ConversationState(workdir / "conv.jsonl")
    engine = Engine(workdir=workdir, llm=create_provider("mock"),
                    auto_confirm=True,
                    cfg=EngineConfig(session_transcript_enabled=True))
    engine.run_task("第一轮任务", conversation=conv)
    first_path = engine._transcript_t1.path
    engine.run_task("第二轮任务", conversation=conv)
    transcript = engine._transcript_t1
    assert transcript.path == first_path
    contents = [str(m.get("content", "")) for m in transcript.messages()]
    assert any("第一轮任务" in c for c in contents)
    assert any("第二轮任务" in c for c in contents)
    files = list((workdir / ".wuxing" / "transcripts" / "t1").glob("*.jsonl"))
    assert len(files) == 1
