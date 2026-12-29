"""T1 逐轮冻结 + 50k/70% 两级压缩（2026-12-11）。"""
from __future__ import annotations

import json

from wuxing.session_transcript import SessionTranscript


def _t(path):
    return SessionTranscript(path, session_id="s1")


def _round(t, idx, size=20):
    t.append_user_turn(f"TASK-{idx}")
    t.append_message({"role": "assistant", "content": f"assistant-{idx}-" + "x" * size},
                     lineage={"unit_id": f"U-{idx}", "kind": "assistant_text"})
    t.append_message({"role": "assistant",
                      "content": f"[单元 U-{idx} · execute] 状态：ok\n产物：f{idx}.py"},
                     lineage={"unit_id": f"U-{idx}", "kind": "unit_summary"})


def test_freeze_round_freezes_and_keeps_prior_chunk_byte_identical(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1)
    c1 = t.freeze_round(threshold_tokens=50000)
    assert c1 and c1["compressed"] is False
    prefix1 = [dict(m) for m in t.frozen_prefix()]
    _round(t, 2)
    c2 = t.freeze_round(threshold_tokens=50000)
    assert c2 and c2["compressed"] is False
    chunks = t.frozen_chunks()
    assert len(chunks) == 2
    assert chunks[0]["hash"] == c1["hash"]
    assert chunks[0]["messages"] == prefix1
    # 第二轮冻结后前缀 = 第一轮 + 第二轮
    prefix2 = t.frozen_prefix()
    assert prefix2[:len(prefix1)] == prefix1
    assert any("TASK-2" in str(m.get("content", "")) for m in prefix2)


def test_freeze_round_compresses_current_round_only_over_threshold(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1, size=20)
    c1 = t.freeze_round(threshold_tokens=50000)
    assert c1 and c1["compressed"] is False
    before = json.dumps(t.frozen_chunks()[0]["messages"], ensure_ascii=False)
    _round(t, 2, size=400)
    c2 = t.freeze_round(threshold_tokens=50, keep_tokens=20)
    assert c2 and c2["compressed"] is True
    assert c2["tokens_before"] >= 50
    # 第一轮冻结块字节不变（不回溯改写）
    assert json.dumps(t.frozen_chunks()[0]["messages"],
                      ensure_ascii=False) == before
    msgs = t.frozen_prefix()
    heads = [m for m in msgs if m.get("_checkpoint")]
    assert heads and "TASK-2" in str(heads[-1].get("content", ""))
    # 当前轮原文仍在 T1（零删除）
    raw = [r for r in t.rows() if r.get("kind") == "message"]
    assert any("TASK-2" in str((r.get("message") or {}).get("content")) for r in raw)


def test_compact_frozen_chunks_folds_old_chunks_and_keeps_pinned(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1, size=200)
    t.freeze_round(threshold_tokens=50000)
    _round(t, 2, size=200)
    t.freeze_round(threshold_tokens=50000)
    before_n = len(t.frozen_chunks())
    out = t.compact_frozen_chunks(force=True, keep_tokens=10)
    assert out and out["tokens_after"] <= out["tokens_before"]
    assert len(t.frozen_chunks()) == before_n  # 不删除旧冻结块（append-only）
    pref = t.frozen_prefix()
    assert pref and str(pref[0].get("content", "")).startswith("[会话检查点]")
    # 原始 T1 message 行零删除
    assert any("TASK-1" in str((r.get("message") or {}).get("content"))
               for r in t.rows() if r.get("kind") == "message")


def test_compact_without_frozen_chunks_returns_none(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1)
    assert t.compact_frozen_chunks(force=True) is None


def test_current_messages_only_unfrozen(tmp_path):
    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1)
    t.freeze_round(threshold_tokens=50000)
    _round(t, 2)
    cur = t.current_messages(include_summaries=True)
    contents = " ".join(str(m.get("content", "")) for m in cur)
    assert "TASK-2" in contents and "TASK-1" not in contents


from wuxing.runner_context import RunnerContextMixin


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


def test_config_defaults_for_t1_compression():
    from wuxing.config import EngineConfig
    from wuxing.config_schema import FIELD_SPECS

    cfg = EngineConfig()
    assert cfg.session_transcript_enabled is True
    assert cfg.t1_round_compress_threshold_tokens == 50000
    assert cfg.t1_global_compress_ratio == 0.70
    assert cfg.t1_compress_keep_tokens == 16384
    names = {s.name: s for s in FIELD_SPECS}
    assert names["session_transcript_enabled"].default is True
    assert names["t1_round_compress_threshold_tokens"].default == 50000
    assert names["t1_global_compress_ratio"].default == 0.70


def test_frozen_prefix_kept_verbatim_and_verify_filter_only_current(tmp_path):
    from wuxing.config import EngineConfig

    t = _t(tmp_path / "t1.jsonl")
    t.append_user_turn("OLD-TASK")
    t.append_message({"role": "user", "content": "OLD-RAW"},
                     lineage={"unit_id": "U-1", "kind": "tool_result"})
    t.freeze_round(threshold_tokens=50000)
    t.append_user_turn("NEW-TASK")
    t.append_message({"role": "user", "content": "NEW-RAW"},
                     lineage={"unit_id": "U-2", "kind": "tool_result"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), t, tmp_path)
    msgs = ctx._build(domain="verify", prompt="VERIFY PROMPT")
    contents = [str(m.get("content", "")) for m in msgs]
    assert any("OLD-RAW" in c for c in contents)   # 冻结历史不被域过滤改写
    assert not any("NEW-RAW" in c for c in contents)  # 当前轮 verify 过滤仍生效
    assert contents[-1] == "VERIFY PROMPT"


def test_global_compress_triggers_over_ratio(tmp_path):
    from wuxing.config import EngineConfig

    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1, size=100)
    t.freeze_round(threshold_tokens=50000)
    _round(t, 2, size=100)
    t.freeze_round(threshold_tokens=50000)
    cfg = EngineConfig(session_transcript_enabled=True,
                       t1_global_compress_ratio=0.0000001)
    ctx = _Ctx(cfg, t, tmp_path)
    ctx._build()
    assert any(r.get("kind") == "frozen_compaction" for r in t.rows())
    pref = t.frozen_prefix()
    assert pref and str(pref[0].get("content", "")).startswith("[会话检查点]")


def _engine(tmp_path, **cfg_kw):
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider
    return Engine(cfg=EngineConfig(llm="mock", session_transcript_enabled=True,
                                   **cfg_kw),
                  workdir=tmp_path, llm=MockLlmProvider(), auto_confirm=True)


def test_engine_freezes_t1_round_only_on_terminal(tmp_path):
    eng = _engine(tmp_path)
    t = _t(tmp_path / "t1.jsonl")
    eng._transcript_t1 = t
    _round(t, 1)
    assert eng._freeze_t1_round("pending") is None
    out = eng._freeze_t1_round("done")
    assert out and out["compressed"] is False
    assert len(t.frozen_chunks()) == 1


def test_engine_save_state_triggers_freeze_with_threshold(tmp_path):
    eng = _engine(tmp_path, t1_round_compress_threshold_tokens=50,
                  t1_compress_keep_tokens=10)
    t = _t(tmp_path / "t1.jsonl")
    eng._transcript_t1 = t
    _round(t, 1, size=400)
    eng._save_state("TASK-1", [], [], [], "done")
    chunks = t.frozen_chunks()
    assert chunks and chunks[-1]["compressed"] is True


def test_engine_two_rounds_freeze_and_prefix(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    eng = Engine(cfg=EngineConfig(llm="mock", use_real_shape=False,
                                  max_loop_rounds=1, max_unit_budget=1,
                                  session_transcript_enabled=True),
                 workdir=tmp_path, llm=MockLlmProvider(), auto_confirm=True)
    conv = ConversationState(tmp_path / ".wuxing" / "conversation-w.jsonl")
    eng.run_task("第一轮 TASK-MARK", conversation=conv)
    t1 = eng._transcript_t1
    assert t1 is not None
    assert len(t1.frozen_chunks()) >= 1
    first_prefix = t1.frozen_prefix()
    eng.run_task("第二轮 TASK-MARK2", conversation=conv)
    assert len(t1.frozen_chunks()) >= 2
    prefix = t1.frozen_prefix()
    assert prefix[:len(first_prefix)] == first_prefix
    assert any("TASK-MARK2" in str(m.get("content", "")) for m in prefix)


def test_global_compress_emergency_without_frozen_chunks(tmp_path):
    from wuxing.config import EngineConfig

    t = _t(tmp_path / "t1.jsonl")
    _round(t, 1, size=100)  # 首轮未冻结（无 frozen_chunk）
    cfg = EngineConfig(session_transcript_enabled=True,
                       t1_global_compress_ratio=0.0000001)
    ctx = _Ctx(cfg, t, tmp_path)
    ctx._build()
    assert any(r.get("kind") == "frozen_compaction" for r in t.rows())
    pref = t.frozen_prefix()
    assert pref and str(pref[0].get("content", "")).startswith("[会话检查点]")
    assert t.current_messages(include_summaries=True) == []
