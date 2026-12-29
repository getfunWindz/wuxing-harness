"""注入架构不变量（审计 2026-11-21）。

纪律：先以 xfail/skip 记录当前缺陷；修复后移除标记。
- 不带标记的测试 = 当前应通过的行为守卫；
- xfail(strict=False) = 已知缺陷，修复后自然 XPASS（不会破坏门禁）；
- skip = 语义未裁决（需要用户/设计定稿）。

证据与背景见 docs/audits/2026-11-21-injection/。
"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.protocols import UnitResult
from wuxing.runner_context import RunnerContextMixin
from wuxing.runner_llm import RunnerLlmMixin
from wuxing.session_transcript import SessionTranscript
from wuxing.shape_lint import apply_shape_lint
from wuxing.task_header import build_ledger_message, build_task_header
from wuxing.transcript_summary import apply_summaries


class _Ctx(RunnerContextMixin):
    """最小装配桩：只提供 _build_unit_messages 需要的属性。"""

    def __init__(self, cfg, transcript, state_root):
        self.cfg = cfg
        self.session_transcript = transcript
        self.state_root = state_root
        self.conversation = None
        self.shared = None
        self.trace = None
        self.emit_event = None

    def _trace_fields(self):
        return {}


def _t1(tmp_path, messages=(), *, session_id="s1"):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id=session_id)
    for message in messages:
        tr.append_message(dict(message))
    return tr


def _messages(ctx, *, prompt="PROMPT", continue_from=None):
    messages, _sizes, _src = ctx._build_unit_messages(
        "F-0001", prompt, "SYSTEM", conv_name="",
        resume_session=None, continue_from=continue_from,
        skill_index_msg=None, ext_seg_msg=None, pure=False,
        domain_id="execute", failure_context="")
    return messages


# ---------------------------------------------------------------- 已成立的不变量


def test_provider_payload_strips_internal_keys():
    class _R(RunnerLlmMixin):
        pass

    runner = _R()
    runner._messages = [
        {"role": "user", "content": "hi", "_task_prefix": "t1/u1",
         "_tool_call_id": "c1", "_pinned": True},
        {"role": "assistant", "content": "ok"},
    ]
    out = runner._provider_messages()
    assert out[0] == {"role": "user", "content": "hi"}
    assert all(not str(k).startswith("_") for k in out[0])
    assert out[1]["content"] == "ok"


def test_task_header_is_stable(tmp_path):
    a = build_task_header(initial_task="做一件事", session_id="s1")
    b = build_task_header(initial_task="做一件事", session_id="s1")
    assert a == b
    assert a["_task_header"] is True


def test_ledger_key_dedup():
    first = build_ledger_message(constraints=["c1"], acceptance=[])
    second = build_ledger_message(constraints=["c1"], acceptance=[])
    assert first["_ledger_key"] == second["_ledger_key"]


def test_checkpoint_preserves_pinned_and_ledger(tmp_path):
    tr = SessionTranscript(tmp_path / "t1.jsonl", session_id="s1")
    tr.append_user_turn("初始任务")  # _pinned
    tr.append_message({"role": "user", "content": "约束：X",
                       "_pinned_ledger": True, "_ledger_key": "k1"})
    for i in range(6):
        tr.append_message({"role": "assistant", "content": f"FOLD-{i}-" + "x" * 120})

    tr.ensure_checkpoint(max_chars=200, keep_chars=80)
    rows = tr.rows()
    assert any(r.get("kind") == "checkpoint" for r in rows)
    contents = [str(m.get("content", "")) for m in tr.messages()]
    assert "初始任务" in contents
    assert "约束：X" in contents
    assert not any("FOLD-0-" in c for c in contents)  # 旧消息被折叠
    assert any(c.startswith("[会话检查点]") for c in contents)


def test_shape_lint_anchors_unanchored_verify():
    frags = [
        {"fragment_id": "F-0001", "domain": "execute", "deps": [],
         "deliverables": ["a.py"]},
        {"fragment_id": "F-0002", "domain": "verify", "deps": [],
         "deliverables": ["v.md"]},
    ]
    out, findings, _note = apply_shape_lint(frags)
    assert findings["verify_anchored"] == {"F-0002": ["F-0001"]}
    assert out[1]["deps"] == ["F-0001"]


def test_task_status_terminal_verify_authority():
    units = [
        UnitResult(unit_id="V", domain_id="verify", status="ok", verdict_fail=True),
        UnitResult(unit_id="E", domain_id="execute", status="ok"),
        UnitResult(unit_id="V2", domain_id="verify", status="ok"),
    ]
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": []},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
        {"fragment_id": "V2", "domain": "verify", "deps": ["E"]},
    ]
    assert Engine._task_status(units, frags) == "done"


# ---------------------------------------------------------------- 已知缺陷（xfail）


def test_t1_active_does_not_let_fsc_replace_t1(tmp_path):
    tr = _t1(tmp_path, [{"role": "user", "content": "T1-MARK-任务"}])
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True,
                            session_transcript_max_chars=0), tr, tmp_path)
    messages = _messages(
        ctx, continue_from=[{"role": "user", "content": "FSC-OLD-MARK"}])
    contents = [str(m.get("content", "")) for m in messages]
    assert "T1-MARK-任务" in contents
    assert "FSC-OLD-MARK" not in contents


def test_t1_projection_default_is_full_history(tmp_path):
    long_text = "LONG-" + "x" * 31000
    tr = _t1(tmp_path, [
        {"role": "user", "content": "任务", "_pinned": True},
        {"role": "assistant", "content": long_text},
    ])
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True), tr, tmp_path)
    messages = _messages(ctx)
    assert any(str(m.get("content", "")).startswith("LONG-") for m in messages)


def test_apply_summaries_does_not_mask_other_prefix():
    rows = [
        {"seq": 1, "kind": "task", "text": "t", "task_prefix": "A"},
        {"seq": 2, "kind": "unit_start", "unit_id": "A1", "task_prefix": "A"},
        {"seq": 3, "kind": "unit_start", "unit_id": "B1", "task_prefix": "B"},
        {"seq": 4, "kind": "summary", "range": [1, 3], "text": "sum",
         "task_prefix": "A"},
    ]
    active = apply_summaries(rows)
    unit_ids = [r.get("unit_id") for r in active]
    assert "B1" in unit_ids  # B 的另一条 prefix 不应被 A 的摘要遮蔽


def test_apply_summaries_accepts_prefix_filter():
    rows = [
        {"seq": 1, "kind": "unit_start", "unit_id": "A1", "task_prefix": "A"},
        {"seq": 2, "kind": "unit_start", "unit_id": "B1", "task_prefix": "B"},
        {"seq": 3, "kind": "summary", "range": [1, 1], "text": "sum",
         "task_prefix": "A"},
    ]
    active = apply_summaries(rows, prefix="A")
    assert [r.get("unit_id") for r in active
            if r.get("unit_id")] == ["B1"]


def test_verify_not_scheduled_before_execute():
    frags = [
        {"fragment_id": "F-0001", "domain": "verify", "deps": [],
         "deliverables": ["v.md"]},
        {"fragment_id": "F-0002", "domain": "execute", "deps": ["F-0001"],
         "deliverables": ["a.py"]},
    ]
    out, findings, _note = apply_shape_lint(frags)
    verify = next(f for f in out if f["domain"] == "verify")
    assert findings["verify_anchored"] or verify.get("precheck") is True


def test_precheck_failure_does_not_poison_status_without_marker():
    units = [
        UnitResult(unit_id="V", domain_id="verify", status="ok",
                   verdict_fail=True),
        UnitResult(unit_id="E", domain_id="execute", status="ok"),
    ]
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": [], "precheck": True},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
    ]
    # 显式 precheck 失败 = gate 失败（无 terminal 时任务 failed，不误判 done）
    assert Engine._task_status(units, frags) == "failed"


def test_t1_manifest_prefix_fp_covers_header_and_t1(tmp_path):
    """当前 T1 manifest 的 prefix_fp 至少覆盖 header+T1（防回归）。"""
    tr = _t1(tmp_path, [{"role": "user", "content": "任务"}])
    ctx = _Ctx(EngineConfig(session_transcript_enabled=True,
                            session_transcript_max_chars=0), tr, tmp_path)
    _messages(ctx)
    manifest = ctx._t1_manifest
    assert manifest is not None
    assert "header" in manifest.layer_sizes
    assert "t1" in manifest.layer_sizes
