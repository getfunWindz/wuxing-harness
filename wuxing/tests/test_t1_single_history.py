"""B3（2026-11-22）：T1 单一历史（continue_from=None）+ resume 重建 + supplement。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.runner_context import RunnerContextMixin
from wuxing.session_transcript import SessionTranscript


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

    def _trace_fields(self):
        return {}


def _messages(ctx, *, continue_from=None, resume_session=None,
              supplements=None, skill=None, ext=None):
    msgs, _sizes, _src = ctx._build_unit_messages(
        "F-1", "PROMPT", "SYSTEM", conv_name="",
        resume_session=resume_session, continue_from=continue_from,
        skill_index_msg=skill, ext_seg_msg=ext, pure=False,
        domain_id="execute", failure_context="", supplements=supplements)
    return msgs


def test_t1_active_does_not_use_fsc_messages(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "T1-MARK"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in
                _messages(ctx, continue_from=[{"role": "user",
                                               "content": "FSC-OLD"}])]
    assert "T1-MARK" in contents
    assert "FSC-OLD" not in contents


def test_prompt_is_last_after_supplements_and_extensions(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "T1-MARK"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _messages(
        ctx,
        skill={"role": "user", "content": "SKILLS"},
        ext={"role": "user", "content": "EXT"},
        supplements=[{"source": "l1", "session_id": "s1", "seq_start": 0,
                      "seq_end": 0, "unit_ids": ("F-1",), "text": "SUPP",
                      "priority": 0}])]
    assert contents[-1] == "PROMPT"
    assert any("SUPP" in c and c.startswith("[补充上下文") for c in contents)
    assert any(c == "EXT" for c in contents)
    assert contents.index("SKILLS") < contents.index("T1-MARK")


def test_t1_resume_uses_t1_prefix_plus_delta(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "T1-MARK"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _messages(
        ctx, resume_session=[{"role": "user", "content": "OLD-ARCHIVE"}])]
    assert "T1-MARK" in contents
    assert "OLD-ARCHIVE" not in contents
    assert any(c.startswith("[恢复]") for c in contents)
    assert contents[-1] == "PROMPT"


def test_supplements_respect_total_budget(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "T1-MARK"})
    cfg = EngineConfig(session_transcript_enabled=True,
                       fsc_supplement_max_chars=10)
    ctx = _Ctx(cfg, tr, tmp_path)
    contents = [m["content"] for m in _messages(
        ctx,
        supplements=[{"source": "l1", "session_id": "s1", "seq_start": 0,
                      "seq_end": 0, "unit_ids": ("F-1",),
                      "text": "X" * 100, "priority": 0}])]
    supp = next(c for c in contents if c.startswith("[补充上下文"))
    assert supp.count("X") <= 10


def test_t1_supplement_and_ref_roundtrip(tmp_path):
    """集成：T1 checkpoint 折叠后 L1 补 folded raw；提交后 ref own_range 更新。"""
    from wuxing.llm.mock import MockLlmProvider
    from wuxing.orchestrator import Orchestrator
    from wuxing.registry import DomainRegistry
    from wuxing.session_pool import SessionPool, fsc_key
    from wuxing.tools.loader import load_tools
    from wuxing.workspace import Workspace

    class _CaptureLlm(MockLlmProvider):
        def __init__(self):
            super().__init__()
            self.seen = []

        def chat(self, messages, tools=None):
            self.seen.append([dict(m) for m in messages])
            return super().chat(messages, tools=tools)

    cfg = EngineConfig(session_transcript_enabled=True, fsc_enabled=True,
                       max_loop_rounds=2, max_unit_budget=2)
    ws = Workspace(tmp_path)
    t1 = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    t1.append_user_turn("OLD-TASK")
    t1.append_message({"role": "assistant", "content": "OLD-ASSIST"})
    t1.append_checkpoint("OLD-SUMMARY", first_kept_seq=2)
    pool = SessionPool()
    key = fsc_key("execute", "execute: docs/x.md", "")
    pool.retain_ref(key, domain="execute", unit_id="F-OLD",
                    conversation_id="s1", seen_range=(0, 0),
                    own_range=(1, 1), current_round=0)
    llm = _CaptureLlm()
    orch = Orchestrator(cfg, DomainRegistry(cfg), ws, llm, load_tools(ws),
                        session_pool=pool, session_transcript=t1)
    results = orch.run([{"fragment_id": "F-1", "domain": "execute",
                         "deps": [], "text": "execute: docs/x.md"}],
                       "task")
    assert results and results[0].status == "ok"
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert any(c.startswith("[补充上下文") and "OLD-TASK" in c
               for c in contents)
    ref = pool.match_ref(key, "execute", 2, conversation_id="s1")
    assert ref is not None
    assert ref.own_range[0] > 1
