"""DAG 编排快照注入稳定前缀（2026-12-24）。"""
from __future__ import annotations

from wuxing.session_transcript import SessionTranscript, render_dag_messages


def _t(path):
    return SessionTranscript(path, session_id="s1")


def _frags(name):
    return [{"fragment_id": "F-1", "domain": "execute", "deps": [], "text": name}]


def test_render_dag_messages_shape():
    frags = [
        {"fragment_id": "F-0001", "domain": "execute", "deps": [],
         "text": "建网页计算器"},
        {"fragment_id": "F-verify-goal", "domain": "verify",
         "deps": ["F-0001"], "text": "验收目标"},
    ]
    msgs = render_dag_messages(frags, round_id="r3",
                               settled_at="2026-12-24T12:00:00Z", revision=2)
    assert len(msgs) == 1
    m = msgs[0]
    assert m["role"] == "user"
    assert m.get("_pinned") is True and m.get("_dag") is True
    lines = m["content"].splitlines()
    assert lines[0] == "[DAG 编排 r3 · 第2版 · 2026-12-24T12:00:00Z]"
    assert lines[1] == "- F-0001 · execute · deps=无 · 建网页计算器"
    assert lines[2] == "- F-verify-goal · verify · deps=F-0001 · 验收目标"


def test_append_dag_snapshot_dedupes_same_dag(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    a = t.append_dag_snapshot(frags=_frags("T1"), round_id="r1",
                              settled_at="2026-12-24T00:00:00Z")
    assert a and a["revision"] == 1
    assert t.append_dag_snapshot(frags=_frags("T1"), round_id="r2",
                                 settled_at="2026-12-24T00:01:00Z") is None
    c = t.append_dag_snapshot(frags=_frags("T2"), round_id="r2",
                              settled_at="2026-12-24T00:01:00Z")
    assert c and c["revision"] == 2
    assert len(t.dag_snapshots()) == 2


def test_stable_prefix_interleaves_by_seq(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("TASK-1")
    t.append_dag_snapshot(frags=_frags("TASK-1"), round_id="r1",
                          settled_at="2026-12-24T00:00:00Z")
    t.append_message({"role": "assistant", "content": "a1"},
                     lineage={"unit_id": "U1", "kind": "assistant_text"})
    t.freeze_round(threshold_tokens=50000)
    chunk1 = [str(m.get("content", "")) for m in t.frozen_prefix()]
    t.append_user_turn("TASK-2")
    t.append_dag_snapshot(frags=_frags("TASK-2"), round_id="r2",
                          settled_at="2026-12-24T00:02:00Z")
    t.append_message({"role": "assistant", "content": "a2"},
                     lineage={"unit_id": "U2", "kind": "assistant_text"})
    t.freeze_round(threshold_tokens=50000)
    # 稳定流 = 按 seq 交错：dag(r1) → chunk(r1) → dag(r2) → chunk(r2)
    want = []
    for row in t.rows():
        if row.get("kind") in ("dag_snapshot", "frozen_chunk"):
            want.extend(str(m.get("content", ""))
                        for m in (row.get("messages") or []))
    got = [str(m.get("content", "")) for m in t.stable_prefix()]
    assert got == want
    assert any(c.startswith("[DAG 编排 r1") for c in got)
    # 第一轮冻结块字节不变（append-only）
    assert [str(m.get("content", "")) for m in t.frozen_prefix()][:len(chunk1)] \
        == chunk1


def test_freeze_round_compress_keeps_dag_snapshot(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("TASK-BIG")
    t.append_dag_snapshot(frags=_frags("TASK-BIG"), round_id="r1",
                          settled_at="2026-12-24T00:00:00Z")
    t.append_message({"role": "assistant", "content": "x" * 2000},
                     lineage={"unit_id": "U1", "kind": "assistant_text"})
    out = t.freeze_round(threshold_tokens=50, keep_tokens=10)
    assert out and out["compressed"] is True
    pref = t.stable_prefix()
    dags = [m for m in pref if m.get("_dag")]
    assert len(dags) == 1 and "[DAG 编排 r1" in dags[0]["content"]


def test_compact_frozen_chunks_keeps_dag_pinned_no_dup(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("TASK-1")
    t.append_dag_snapshot(frags=_frags("TASK-1"), round_id="r1",
                          settled_at="2026-12-24T00:00:00Z")
    t.append_message({"role": "assistant", "content": "a" * 4000},
                     lineage={"unit_id": "U1", "kind": "assistant_text"})
    t.freeze_round(threshold_tokens=50000)
    assert t.compact_frozen_chunks(force=True, keep_tokens=10) is not None
    pref = t.stable_prefix()
    assert str(pref[0].get("content", "")).startswith("[会话检查点]")
    assert len([m for m in pref if m.get("_dag")]) == 1
    # 再次折叠不重复 DAG
    t.compact_frozen_chunks(force=True, keep_tokens=10)
    assert len([m for m in t.stable_prefix() if m.get("_dag")]) == 1


from wuxing.runner_context import RunnerContextMixin


class _Ctx(RunnerContextMixin):
    """最小 RunnerContext 替身（同 test_t1_frozen_rounds.py 的 _Ctx）。"""

    def __init__(self, cfg, t1, root):
        self.cfg = cfg
        self.session_transcript = t1
        self.state_root = root
        self.conversation = None
        self.shared = None
        self.trace = None
        self.emit_event = None
        self._t1_manifest = None
        self.llm = None

    def _trace_fields(self):
        return {}

    def _build(self, domain="execute", prompt="PROMPT"):
        msgs, _sizes, _src = self._build_unit_messages(
            "F-9", prompt, "SYSTEM", conv_name="",
            resume_session=None, continue_from=None, skill_index_msg=None,
            ext_seg_msg=None, pure=False, domain_id=domain,
            failure_context="")
        return msgs


def test_runner_context_injects_dag_before_frozen_chunk(tmp_path):
    from wuxing.config import EngineConfig

    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("TASK-1")
    t.append_dag_snapshot(frags=_frags("TASK-1"), round_id="r1",
                          settled_at="2026-12-24T00:00:00Z")
    t.append_message({"role": "assistant", "content": "a1"},
                     lineage={"unit_id": "U1", "kind": "assistant_text"})
    t.freeze_round(threshold_tokens=50000)
    t.append_user_turn("TASK-2")
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), t, tmp_path)
    msgs = ctx._build(domain="execute", prompt="PROMPT-2")
    contents = [str(m.get("content", "")) for m in msgs]
    dag_idx = next(i for i, c in enumerate(contents)
                   if c.startswith("[DAG 编排 r1"))
    task_idx = contents.index("TASK-1")
    assert dag_idx < task_idx
    # DAG 快照作为 _t1 消息进入装配
    dag_msgs = [m for m in msgs if m.get("_dag")]
    assert dag_msgs and dag_msgs[0].get("_t1") is True
    assert contents[-1] == "PROMPT-2"


def test_global_compress_counts_dag_tokens(tmp_path):
    from wuxing.config import EngineConfig

    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("TASK-1")
    frags = [{"fragment_id": f"F-{i:04d}", "domain": "execute",
              "deps": [], "text": "目标描述" * 20} for i in range(8)]
    t.append_dag_snapshot(frags=frags, round_id="r1", settled_at="t0")
    cfg = EngineConfig(session_transcript_enabled=True,
                       t1_global_compress_ratio=0.70,
                       default_context_window=1000,
                       model_context_windows={})
    ctx = _Ctx(cfg, t, tmp_path)
    ctx._build()
    # 无冻结块时仍能把 DAG 计入 70% 分子 → 触发全局折叠
    assert any(r.get("kind") == "frozen_compaction" for r in t.rows())
    assert len([m for m in t.stable_prefix() if m.get("_dag")]) == 1


def test_engine_records_dag_snapshot_and_keeps_prefix_stable(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    calls = []

    class Rec(MockLlmProvider):
        def chat(self, messages, tools=None):
            calls.append([str(m.get("content", "")) for m in messages])
            return super().chat(messages, tools)

    eng = Engine(cfg=EngineConfig(llm="mock", use_real_shape=False,
                                  max_loop_rounds=1, max_unit_budget=1,
                                  session_transcript_enabled=True),
                 workdir=tmp_path, llm=Rec(), auto_confirm=True)
    conv = ConversationState(tmp_path / ".wuxing" / "conversation-w.jsonl")
    eng.run_task("第一轮 TASK-ONE", conversation=conv)
    t1 = eng._transcript_t1
    assert len(t1.dag_snapshots()) == 1
    assert any(c.startswith("[DAG 编排") for c in calls[0])
    r1_prefix = [str(m.get("content", "")) for m in t1.stable_prefix()]
    calls.clear()
    eng.run_task("第二轮 TASK-TWO", conversation=conv)
    assert len(t1.dag_snapshots()) == 2          # 新 DAG 追加，不覆盖旧
    c2 = calls[0]
    dag_idx = [i for i, c in enumerate(c2) if c.startswith("[DAG 编排")]
    assert len(dag_idx) == 2 and dag_idx[0] < dag_idx[1]
    # 稳定前缀（round1 的 dag + 冻结块）逐字节仍是 round2 前缀
    assert c2[dag_idx[0]:dag_idx[0] + len(r1_prefix)] == r1_prefix
