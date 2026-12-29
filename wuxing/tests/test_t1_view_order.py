"""A2b（2026-11-22）：T1 视图顺序、轻量标签、unit header。"""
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


def _build(ctx, *, skill=None, ext=None):
    messages, _sizes, _src = ctx._build_unit_messages(
        "F-2", "PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=skill, ext_seg_msg=ext,
        pure=False, domain_id="execute", failure_context="")
    return messages


def test_order_skills_before_t1_and_prompt_last(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "TASK"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    msgs = _build(ctx, skill={"role": "user", "content": "SKILLS"},
                  ext={"role": "user", "content": "EXT"})
    contents = [m["content"] for m in msgs]
    assert contents[-1] == "PROMPT"
    assert contents.index("SKILLS") < contents.index("TASK")
    assert contents.index("EXT") < contents.index("PROMPT")


def test_raw_messages_get_light_labels(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "OLD-ASSIST"},
                      lineage={"unit_id": "F-1", "kind": "assistant_text"})
    tr.append_message({"role": "user", "content": "OLD-TOOL"},
                      lineage={"unit_id": "F-1", "kind": "tool_result"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _build(ctx)]
    assert any(c.startswith("[上轮助手]") and "OLD-ASSIST" in c
               for c in contents)
    assert any(c.startswith("[工具结果]") and "OLD-TOOL" in c
               for c in contents)


def test_unit_header_only_for_non_ok_by_default(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message(
        {"role": "assistant",
         "content": "[单元 F-1 · execute] 状态：failed\n产物：a.py",
         "_unit_id": "F-1", "_domain": "execute"},
        lineage={"unit_id": "F-1", "kind": "unit_summary"})
    tr.append_message({"role": "user", "content": "RAW"},
                      lineage={"unit_id": "F-1", "kind": "tool_result"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _build(ctx)]
    assert any(c.startswith("[单元 F-1 · execute] 状态：failed")
               for c in contents)
    assert not any(c.startswith("[单元 F-1 · execute] 状态：failed\n产物")
                   for c in contents)


def test_ok_unit_header_skipped_but_raw_kept(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message(
        {"role": "assistant",
         "content": "[单元 F-1 · execute] 状态：ok\n产物：a.py",
         "_unit_id": "F-1", "_domain": "execute"},
        lineage={"unit_id": "F-1", "kind": "unit_summary"})
    tr.append_message({"role": "user", "content": "RAW"},
                      lineage={"unit_id": "F-1", "kind": "assistant_text"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _build(ctx)]
    assert "[上轮助手] RAW" in contents
    assert not any(c.startswith("[单元 F-1") for c in contents)


def test_summary_only_unit_keeps_full_summary(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message(
        {"role": "assistant",
         "content": "[单元 F-1 · execute] 状态：ok\n产物：a.py\n结论：完成",
         "_unit_id": "F-1", "_domain": "execute"},
        lineage={"unit_id": "F-1", "kind": "unit_summary"})
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    contents = [m["content"] for m in _build(ctx)]
    assert any("结论：完成" in c for c in contents)


def test_header_policy_all_and_off(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message(
        {"role": "assistant",
         "content": "[单元 F-1 · execute] 状态：ok\n产物：a.py",
         "_unit_id": "F-1", "_domain": "execute"},
        lineage={"unit_id": "F-1", "kind": "unit_summary"})
    tr.append_message({"role": "user", "content": "RAW"},
                      lineage={"unit_id": "F-1", "kind": "assistant_text"})
    ctx_all = _Ctx(EngineConfig(session_transcript_enabled=True,
                                t1_unit_header_policy="all"), tr, tmp_path)
    assert any(c.startswith("[单元 F-1") for c in
               (m["content"] for m in _build(ctx_all)))
    ctx_off = _Ctx(EngineConfig(session_transcript_enabled=True,
                                t1_unit_header_policy="off"), tr, tmp_path)
    assert not any(c.startswith("[单元 F-1") for c in
                   (m["content"] for m in _build(ctx_off)))
