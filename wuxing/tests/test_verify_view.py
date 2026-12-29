"""B4（2026-11-22）：verify 视图只给 plan + 路径索引，不含 execute raw。"""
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


def test_verify_view_has_plan_and_paths_but_no_execute_raw(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "PLAN"},
                      lineage={"unit_id": "F-plan0", "kind": "plan"})
    tr.append_message({"role": "user", "content": "EXECUTE-RAW"},
                      lineage={"unit_id": "F-0001", "kind": "tool_result"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    msgs, _sizes, _src = ctx._build_unit_messages(
        "F-0002", "VERIFY PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None, pure=False,
        domain_id="verify", failure_context="",
        verify_paths=["bank.py", "test_bank.py"], verify_plan_unit="F-plan0")
    contents = [str(m.get("content", "")) for m in msgs]
    assert any("PLAN" in c for c in contents)
    assert any("bank.py" in c for c in contents)
    assert not any("EXECUTE-RAW" in c for c in contents)
    assert contents[-1] == "VERIFY PROMPT"


def test_verify_view_keeps_execute_unit_header_only(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message(
        {"role": "assistant",
         "content": "[单元 F-1 · execute] 状态：failed\n产物：x.py",
         "_unit_id": "F-1", "_domain": "execute"},
        lineage={"unit_id": "F-1", "kind": "unit_summary"})
    tr.append_message({"role": "user", "content": "EXECUTE-RAW"},
                      lineage={"unit_id": "F-1", "kind": "tool_result"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    msgs, _sizes, _src = ctx._build_unit_messages(
        "F-2", "VERIFY PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None, pure=False,
        domain_id="verify", failure_context="")
    contents = [str(m.get("content", "")) for m in msgs]
    assert not any("EXECUTE-RAW" in c for c in contents)
    assert any(c.startswith("[单元 F-1 · execute] 状态：failed")
               for c in contents)


def test_t1_off_verify_keeps_legacy_messages(tmp_path):
    ctx = _Ctx(EngineConfig(session_transcript_enabled=False), None, tmp_path)
    msgs, _sizes, _src = ctx._build_unit_messages(
        "F-2", "VERIFY PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None, pure=False,
        domain_id="verify", failure_context="")
    assert msgs[-1] == {"role": "user", "content": "VERIFY PROMPT"}


def test_verify_view_keeps_closure_without_lineage_kind(tmp_path):
    """F4（2026-11-30）：旧 closure 消息无 lineage，也必须在 verify 视图可见。"""
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "assistant",
                       "content": "[任务收口 abc]\n意图：x",
                       "_closure_id": "abc"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    msgs, _sizes, _src = ctx._build_unit_messages(
        "F-2", "VERIFY PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None, pure=False,
        domain_id="verify", failure_context="")
    assert any("[任务收口 abc]" in str(m.get("content", "")) for m in msgs)
