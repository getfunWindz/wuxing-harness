"""批6 收尾：ContextPipeline 接入 T1 路径（handoff/产物索引/清单/预算）。"""
from __future__ import annotations

import pathlib
import tempfile

import pytest

from wuxing.closure import build_closure, save_closure
from wuxing.config import EngineConfig
from wuxing.context_handoff import AcceptanceItem
from wuxing.runner_context import RunnerContextMixin
from wuxing.session_transcript import SessionTranscript
from wuxing.shared_context import SharedContext


class _Res:
    unit_id = "U-0"
    domain_id = "plan"
    status = "ok"
    logs = ("[tool] read a.py",)
    deliverables = ("a.py",)
    artifacts = ()


class _Trace:
    def __init__(self):
        self.events = []

    def log(self, event, unit_id, domain="", **fields):
        self.events.append({"event": event, "unit_id": unit_id,
                            "domain": domain, **fields})


class _Ctx(RunnerContextMixin):
    def __init__(self, cfg, t1, root, *, shared=None, trace=None):
        self.cfg = cfg
        self.session_transcript = t1
        self.state_root = root
        self.conversation = None
        self.shared = shared
        self.trace = trace
        self.emit_event = None
        self.ws = None
        self._t1_manifest = None

    def _trace_fields(self):
        return {}


def _shared():
    sc = SharedContext()
    sc.record(_Res(), "k")
    return sc


def _ctx(tmp_path, *, enabled, t1=True, trace=None):
    # 每次调用独立状态根（避免同一 transcript 被重复 append）
    base = pathlib.Path(tempfile.mkdtemp(dir=tmp_path))
    tr = None
    if t1:
        tr = SessionTranscript(base / "t1.jsonl", session_id="s1")
        tr.append_message({"role": "user", "content": "T1-MARK"})
    cfg = EngineConfig(session_transcript_enabled=t1,
                       context_pipeline_enabled=enabled)
    return _Ctx(cfg, tr, base, shared=_shared(), trace=trace)


_SUPP = [{"source": "l1", "session_id": "s1", "seq_start": 0, "seq_end": 0,
          "unit_ids": ("F-1",), "text": "SUPP", "priority": 0}]


def _build(ctx, **over):
    kwargs = {
        "unit_id": "F-1", "prompt": "PROMPT", "system_text": "SYSTEM",
        "conv_name": "", "resume_session": None, "continue_from": None,
        "skill_index_msg": {"role": "user", "content": "SKILLS"},
        "ext_seg_msg": {"role": "user", "content": "EXT"}, "pure": False,
        "domain_id": "execute", "failure_context": "",
        "supplements": _SUPP}
    kwargs.update(over)
    return ctx._build_unit_messages(**kwargs)


def _assert_same(off, on):
    assert on[0] == off[0], "messages 不等价"
    assert on[1] == off[1], "sizes 不等价"


def test_flag_default_off():
    cfg = EngineConfig()
    assert cfg.context_pipeline_enabled is False
    assert cfg.context_pipeline_budget_tokens == 0


def test_pipeline_off_is_legacy(tmp_path):
    """pipeline off：维持旧装配；verify 索引仍在 supplements。"""
    msgs, sizes, _ = _build(
        _ctx(tmp_path, enabled=False), domain_id="verify",
        verify_paths=["a.py"], verify_plan_unit="F-0")
    contents = [m["content"] for m in msgs]
    assert any(c.startswith("[验收对象索引]") for c in contents)
    manifests = [m for m in msgs if m.get("_manifest")]
    assert len(manifests) == 1
    assert contents[-2].startswith("[上下文清单]")
    assert contents[-1] == "PROMPT"
    assert "verify_paths_chars" in sizes
    assert "manifest_chars" in sizes


def test_pipeline_order_is_stable(tmp_path):
    msgs = _build(_ctx(tmp_path, enabled=True))[0]
    contents = [m["content"] for m in msgs]
    assert contents[0] == "SYSTEM"
    order = [contents.index(x) for x in
             ("SKILLS", "T1-MARK", "EXT", "PROMPT")]
    assert order == sorted(order)
    assert contents[-1] == "PROMPT"
    assert any("SUPP" in c and c.startswith("[补充上下文") for c in contents)
    shared_at = next(i for i, c in enumerate(contents)
                     if c.startswith("\n[同任务已完成碎片的经验]"))
    assert shared_at < contents.index("EXT")
    manifest_at = next(i for i, c in enumerate(contents)
                       if c.startswith("[上下文清单]"))
    assert shared_at < manifest_at < contents.index("PROMPT")


def test_pipeline_on_adds_manifest_layer(tmp_path):
    msgs, sizes, _ = _build(_ctx(tmp_path, enabled=True))
    manifests = [m for m in msgs if m.get("_manifest")]
    assert len(manifests) == 1
    assert manifests[0]["content"].startswith("[上下文清单]")
    assert "看到：" in manifests[0]["content"]
    assert sizes["manifest_chars"] > 0


def test_pipeline_trace_when_enabled(tmp_path):
    trace = _Trace()
    ctx = _ctx(tmp_path, enabled=True, trace=trace)
    _build(ctx)
    events = [e for e in trace.events if e["event"] == "context_pipeline"]
    assert len(events) == 1
    payload = events[0]
    assert payload["order"] == ["system", "header", "skills", "t1",
                                "supplements", "shared", "extensions",
                                "manifest", "prompt"]
    assert payload["omitted"] == []
    assert payload["over_budget"] is False
    assert payload["budget_tokens"] == 0
    assert set(payload["layer_tokens"]) == set(payload["order"])


def test_pipeline_trace_absent_when_disabled(tmp_path):
    trace = _Trace()
    _build(_ctx(tmp_path, enabled=False, trace=trace))
    assert not [e for e in trace.events if e["event"] == "context_pipeline"]


def test_pipeline_on_dedupes_latest_closure_contract(tmp_path):
    ctx = _ctx(tmp_path, enabled=True)
    closure = build_closure(
        task_id="T-1", phase="task", intent="上一任务",
        constraints=["不改数据库"],
        acceptance=[AcceptanceItem(id="A1", criterion="通过",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "a.py", "kind": "code"}],
        open_questions=["q?"],
        depth="shallow", session_id="s1")
    save_closure(ctx.state_root, closure)
    ctx.session_transcript.append_message({
        "role": "assistant", "content": closure["main_text"],
        "_closure_id": closure["closure_id"]})
    msgs, sizes, _ = _build(ctx)
    closure_msg = next(m for m in msgs
                       if m.get("_closure_id") == closure["closure_id"])
    assert "验收：" not in closure_msg["content"]
    assert "产物：" not in closure_msg["content"]
    assert "未决：" not in closure_msg["content"]
    assert "意图：上一任务" in closure_msg["content"]
    assert "约束：不改数据库" in closure_msg["content"]
    handoff = next(m for m in msgs
                   if str(m["content"]).startswith("[任务交接]"))
    assert "验收：A1 通过（证据：file_exists）" in handoff["content"]
    assert "产物：a.py（code）" in handoff["content"]
    assert "未决：q?" in handoff["content"]
    assert sizes["handoff_chars"] > 0


def test_pipeline_on_moves_verify_index_to_layer(tmp_path):
    msgs, sizes, _ = _build(
        _ctx(tmp_path, enabled=True), domain_id="verify",
        verify_paths=["a.py"], verify_plan_unit="F-0")
    artifact = next(m for m in msgs
                    if str(m["content"]).startswith("[产物索引]"))
    assert "a.py" in artifact["content"]
    assert not any("[验收对象索引]" in str(m["content"]) for m in msgs)
    assert sizes["artifact_index_chars"] > 0
    assert "verify_paths_chars" not in sizes


def test_pipeline_artifact_index_excludes_handoff_paths(tmp_path):
    ctx = _ctx(tmp_path, enabled=True)
    closure = build_closure(
        task_id="T-1", phase="task", intent="上一任务",
        acceptance=[AcceptanceItem(id="A1", criterion="c",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "a.py", "kind": "code"}],
        depth="shallow", session_id="s1")
    save_closure(ctx.state_root, closure)
    ctx.session_transcript.append_message({
        "role": "assistant", "content": closure["main_text"],
        "_closure_id": closure["closure_id"]})
    msgs = _build(ctx, domain_id="verify", verify_paths=["a.py"],
                  verify_plan_unit="F-0")[0]
    handoff = next(m for m in msgs
                   if str(m["content"]).startswith("[任务交接]"))
    assert "a.py" in handoff["content"]
    # a.py 已在 handoff；若没有其它索引，artifact 层不出现
    assert not any(str(m["content"]).startswith("[产物索引]") for m in msgs)


def test_pipeline_load_closure_failure_does_not_break(tmp_path, monkeypatch):
    import wuxing.closure as closure_mod
    monkeypatch.setattr(closure_mod, "load_closures",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    trace = _Trace()
    msgs = _build(_ctx(tmp_path, enabled=True, trace=trace))[0]
    assert msgs[-1]["content"] == "PROMPT"
    assert not any(str(m["content"]).startswith("[任务交接]") for m in msgs)


def test_pipeline_budget_omits_and_reports(tmp_path):
    trace = _Trace()
    ctx = _ctx(tmp_path, enabled=True, trace=trace)
    ctx.cfg.context_pipeline_budget_tokens = 1
    msgs = _build(ctx)[0]
    ev = next(e for e in trace.events if e["event"] == "context_pipeline")
    assert ev["budget_tokens"] == 1
    assert "manifest" in ev["omitted"]
    # 2026-11-30：t1 永不整层丢弃（只能按 cap 裁剪）
    assert "t1" not in ev["omitted"]
    assert ev["over_budget"] is True
    contents = [m["content"] for m in msgs]
    assert "T1-MARK" in contents
    assert contents[0] == "SYSTEM" and contents[-1] == "PROMPT"


def test_pipeline_fallback_on_assembly_error(tmp_path, monkeypatch):
    import wuxing.context_pipeline as cp

    def boom(*args, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(cp, "assemble", boom)
    trace = _Trace()
    on = _build(_ctx(tmp_path, enabled=True, trace=trace))
    off = _build(_ctx(tmp_path, enabled=False))
    _assert_same(off, on)
    fallback = [e for e in trace.events
                if e["event"] == "context_pipeline_fallback"]
    assert fallback and fallback[0]["reason"] == "error"


def test_t1_off_path_unaffected(tmp_path):
    trace = _Trace()
    off = _build(_ctx(tmp_path, enabled=False, t1=False, trace=trace))
    on = _build(_ctx(tmp_path, enabled=True, t1=False, trace=trace))
    _assert_same(off, on)
    assert not [e for e in trace.events if e["event"] == "context_pipeline"]


@pytest.mark.parametrize("scenario", ["pure", "resume", "failure"])
def test_optional_segments_keep_pipeline_path(tmp_path, scenario):
    over = {}
    if scenario == "pure":
        over["pure"] = True
    elif scenario == "resume":
        over["resume_session"] = [{"role": "user", "content": "OLD"}]
    elif scenario == "failure":
        over["failure_context"] = "FAIL"
    trace = _Trace()
    msgs = _build(_ctx(tmp_path, enabled=True, trace=trace), **over)[0]
    assert msgs[-1]["content"] == "PROMPT"
    assert [e for e in trace.events if e["event"] == "context_pipeline"]


def test_t1_cap_trims_oldest(tmp_path):
    from wuxing.context_preview import estimate_tokens
    trace = _Trace()
    ctx = _ctx(tmp_path, enabled=True, trace=trace)
    for idx in range(5):
        ctx.session_transcript.append_message(
            {"role": "user", "content": f"M{idx}-" + "x" * 300})
    cap = estimate_tokens("x" * 300) * 2
    ctx.cfg.context_pipeline_layer_caps = {"t1": cap}
    msgs, sizes, _ = _build(ctx)
    text = "\n".join(str(m["content"]) for m in msgs)
    assert "M4-" in text
    assert "M0-" not in text
    assert sizes["t1_trimmed"] > 0
    ev = next(e for e in trace.events if e["event"] == "context_pipeline")
    assert ev["layer_caps"] == {"t1": cap}
    assert ev["trimmed"]["t1"]["dropped"] > 0


def test_caps_default_empty(tmp_path):
    assert EngineConfig().context_pipeline_layer_caps == {}
