"""A2（2026-11-22）：T1 默认完整历史（0=不截断；>0 仅调试尾部裁剪）。"""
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


def _build(ctx):
    messages, _sizes, _src = ctx._build_unit_messages(
        "F-1", "PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None, skill_index_msg=None, ext_seg_msg=None,
        pure=False, domain_id="execute", failure_context="")
    return messages


def test_config_default_is_full_history():
    assert EngineConfig().session_transcript_max_chars == 0


def test_t1_projection_defaults_to_full_history(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "task", "_pinned": True})
    tr.append_message({"role": "assistant", "content": "LONG-" + "x" * 31000})
    cfg = EngineConfig(session_transcript_enabled=True)
    ctx = _Ctx(cfg, tr, tmp_path)
    contents = [str(m.get("content", "")) for m in _build(ctx)]
    assert any(c.startswith("LONG-") for c in contents)


def test_manual_debug_limit_still_trims(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "task", "_pinned": True})
    tr.append_message({"role": "assistant", "content": "LONG-" + "x" * 31000})
    cfg = EngineConfig(session_transcript_enabled=True,
                       session_transcript_max_chars=30000)
    ctx = _Ctx(cfg, tr, tmp_path)
    contents = [str(m.get("content", "")) for m in _build(ctx)]
    assert not any(c.startswith("LONG-") for c in contents)
