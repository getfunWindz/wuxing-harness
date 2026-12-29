"""ContextPipeline 固定层静态评估（无 LLM；批6 收尾）。

用途：给出 handoff / artifact_index / manifest 的 token 增量、closure 去重
节省、8k/16k 预算裁剪与稳定前缀证据；**不涉及真 LLM 调用**。

运行：`python -m scripts.context_pipeline_metrics`
"""
from __future__ import annotations

import json
import pathlib
import tempfile

from wuxing.closure import build_closure, save_closure
from wuxing.config import EngineConfig
from wuxing.context_handoff import AcceptanceItem
from wuxing.context_preview import estimate_tokens
from wuxing.protocols import Artifact
from wuxing.runner_context import RunnerContextMixin
from wuxing.session_transcript import SessionTranscript
from wuxing.shared_context import SharedContext

_BUDGET_8K = 8192
_BUDGET_16K = 16384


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


class _WS:
    """只实现 manifest()（real_deliverable_index 的输入面）。"""

    def __init__(self, artifacts):
        self._artifacts = artifacts

    def manifest(self):
        return self._artifacts


class _Ctx(RunnerContextMixin):
    def __init__(self, cfg, t1, root, ws):
        self.cfg = cfg
        self.session_transcript = t1
        self.state_root = root
        self.conversation = None
        self.shared = _shared()
        self.trace = _Trace()
        self.emit_event = None
        self.ws = ws
        self._t1_manifest = None

    def _trace_fields(self):
        return {}


def _shared():
    sc = SharedContext()
    sc.record(_Res(), "k")
    return sc


_SUPP = [{"source": "l1", "session_id": "s1", "seq_start": 0, "seq_end": 0,
          "unit_ids": ("F-1",), "text": "SUPP", "priority": 0}]


def _build(ctx):
    return ctx._build_unit_messages(
        "F-1", "PROMPT", "SYSTEM", conv_name="", resume_session=None,
        continue_from=None,
        skill_index_msg={"role": "user", "content": "SKILLS"},
        ext_seg_msg={"role": "user", "content": "EXT"}, pure=False,
        domain_id="user", failure_context="", supplements=_SUPP,
        verify_paths=["src/a.py"], verify_plan_unit="F-0")


def _tokens(messages) -> int:
    return sum(estimate_tokens(str(m.get("content", ""))) for m in messages)


def _prefix_before_closure(messages, closure_id):
    out = []
    for message in messages:
        if message.get("_closure_id") == closure_id:
            break
        out.append(str(message.get("content", "")))
    return out


def _fixture(messages: int = 30):
    base = pathlib.Path(tempfile.mkdtemp())
    tr = SessionTranscript(base / "t1.jsonl", session_id="s1")
    tr.append_message({"role": "user", "content": "初始任务"})
    for idx in range(messages):
        tr.append_message({
            "role": "user" if idx % 2 == 0 else "assistant",
            "content": f"MSG{idx:02d}-" + "x" * 1200,
        })
    closure = build_closure(
        task_id="T-1", phase="task", intent="上一任务",
        constraints=["不改数据库"],
        acceptance=[AcceptanceItem(id="A1", criterion="通过",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "report.md", "kind": "code"}],
        open_questions=["q?"], depth="shallow", session_id="s1")
    save_closure(base, closure)
    tr.append_message({"role": "assistant", "content": closure["main_text"],
                       "_closure_id": closure["closure_id"]})
    ws = _WS([Artifact(path="report.md", kind="code"),
              Artifact(path="other.py", kind="code")])
    return base, tr, ws, closure


def _run(base, tr, ws, *, enabled, budget=0, caps=None):
    cfg = EngineConfig(session_transcript_enabled=True,
                       context_pipeline_enabled=enabled,
                       context_pipeline_budget_tokens=budget,
                       context_pipeline_layer_caps=dict(caps or {}))
    ctx = _Ctx(cfg, tr, base, ws)
    messages, sizes, _ = _build(ctx)
    return ctx, messages, sizes


def measure(messages: int = 30) -> dict:
    base, tr, ws, closure = _fixture(messages)
    closure_id = str(closure["closure_id"])
    _off_ctx, off, _off_sizes = _run(base, tr, ws, enabled=False)
    on_ctx, on, sizes = _run(base, tr, ws, enabled=True)
    pipe_events = [e for e in on_ctx.trace.events
                   if e["event"] == "context_pipeline"]
    pipe = pipe_events[0] if pipe_events else {}
    off_closure = next(m for m in off
                       if m.get("_closure_id") == closure_id)
    on_closure = next(m for m in on if m.get("_closure_id") == closure_id)

    budget_runs = {}
    for label, budget in (("8k", _BUDGET_8K), ("16k", _BUDGET_16K)):
        ctx, _msgs, _sizes = _run(base, tr, ws, enabled=True, budget=budget)
        event = next(e for e in ctx.trace.events
                     if e["event"] == "context_pipeline")
        budget_runs[label] = event

    cap_ctx, _cap_msgs, _cap_sizes = _run(
        base, tr, ws, enabled=True, budget=_BUDGET_16K,
        caps={"t1": 6144})
    cap_event = next(e for e in cap_ctx.trace.events
                     if e["event"] == "context_pipeline")

    prefix_off = _prefix_before_closure(off, closure_id)
    prefix_on = _prefix_before_closure(on, closure_id)
    dedup = len(str(off_closure["content"])) - len(str(on_closure["content"]))
    return {
        "off_tokens": _tokens(off),
        "on_tokens": _tokens(on),
        "layer_tokens": dict(pipe.get("layer_tokens") or {}),
        "order": list(pipe.get("order") or ()),
        "omitted_8k": list(budget_runs["8k"].get("omitted") or ()),
        "omitted_16k": list(budget_runs["16k"].get("omitted") or ()),
        "over_budget_8k": bool(budget_runs["8k"].get("over_budget")),
        "over_budget_16k": bool(budget_runs["16k"].get("over_budget")),
        "closure_dedup_chars": dedup,
        "handoff_chars": int(sizes.get("handoff_chars", 0)),
        "artifact_index_chars": int(sizes.get("artifact_index_chars", 0)),
        "manifest_chars": int(sizes.get("manifest_chars", 0)),
        "trimmed_16k_cap": dict(cap_event.get("trimmed") or {}),
        "omitted_16k_cap": list(cap_event.get("omitted") or ()),
        "over_budget_16k_cap": bool(cap_event.get("over_budget")),
        "prefix_stable": prefix_off == prefix_on,
    }


def main() -> None:
    print(json.dumps(measure(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
