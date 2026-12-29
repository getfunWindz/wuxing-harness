"""注入默认选择审计（只读；2026-11-30）。

捕获真实 `Runner.run_unit` 的 `llm.seen[0]`（最终发送消息），对比：
- default（projection on）
- legacy（projection off）
- t1（T1 on，pipeline off）
- t1_pipeline（T1+pipeline，无预算/cap）

不修改生产默认；不调用真 LLM。运行：`python -m scripts.injection_defaults_audit`
"""
from __future__ import annotations

import functools
import json
import pathlib
import tempfile

from wuxing.closure import build_closure, save_closure
from wuxing.config import EngineConfig
from wuxing.context_handoff import AcceptanceItem
from wuxing.context_preview import estimate_tokens
from wuxing.conversation import ConversationState
from wuxing.registry import DomainRegistry
from wuxing.runner import Runner
from wuxing.session_transcript import SessionTranscript
from wuxing.shared_context import SharedContext
from wuxing.tools.builtin import BUILTIN_TOOLS
from wuxing.workspace import Workspace

DOMAINS = ("plan", "execute", "verify", "user")
PATHS = ("default", "legacy", "t1", "t1_pipeline")
_PARAMS = {
    "goal": "GOAL_MARK", "task": "TASK_MARK " + "背景" * 40,
    "plan": "PLAN_MARK", "result": "RESULT_MARK", "paths": "PATHS_MARK",
    "deliverables": ["md"], "acceptance": "ACCEPT_MARK",
}
_SMALL_WINDOW = {
    "default_context_window": 4000,
    "auto_trim_reserve_tokens": 1000,
    "auto_trim_output_reserve_tokens": 500,
}


class _Seen:
    def __init__(self):
        self.seen = []

    def name(self):
        return "seen"

    def chat(self, messages, tools=None):
        from wuxing.llm.tool_results import ToolCallResult
        self.seen.append([dict(m) for m in messages])
        return ToolCallResult(text="完成", tool_calls=[])


class _Trace:
    def __init__(self):
        self.events = []

    def log(self, event, unit_id, domain="", **fields):
        self.events.append({"event": event, "unit_id": unit_id,
                            "domain": domain, **fields})


class _Res:
    unit_id = "U-0"
    domain_id = "plan"
    status = "ok"
    logs = ("[tool] read a.py",)
    deliverables = ("a.md",)
    artifacts = ()


def _cfg(path, *, window=None, caps=None, budget=0):
    base = {"max_loop_rounds": 1, "max_unit_budget": 1,
            "context_pipeline_budget_tokens": budget,
            "context_pipeline_layer_caps": dict(caps or {})}
    if path == "default":
        base["projection_enabled"] = True
    elif path == "legacy":
        base["projection_enabled"] = False
    elif path == "t1":
        base.update(projection_enabled=False, session_transcript_enabled=True)
    elif path == "t1_pipeline":
        base.update(projection_enabled=False, session_transcript_enabled=True,
                    context_pipeline_enabled=True)
    else:
        raise ValueError(path)
    if window:
        base.update(_SMALL_WINDOW)
        base["default_context_window"] = int(window)
    return EngineConfig(**base)


def _fixture(n_messages: int = 0):
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    conv = ConversationState(ws.root / "conv.jsonl")
    conv.append_turn(1, "HISTORY_MARK", ["h.md"], summary="ok",
                     fragment_digest="DIGEST_MARK")
    tr = SessionTranscript(ws.root / "t1.jsonl", session_id="S1")
    tr.append_user_turn("T1_USER_MARK")
    tr.append_message({"role": "assistant", "content": "T1_ASSIST_MARK"})
    closure = build_closure(
        task_id="T-1", phase="task", intent="PREV_TASK",
        constraints=["CONSTRAINT_MARK"],
        acceptance=[AcceptanceItem(id="A1", criterion="CRIT_MARK",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "prev.md", "kind": "code"}],
        open_questions=["OPENQ_MARK"], depth="shallow", session_id="S1")
    save_closure(ws.root, closure)
    tr.append_message({"role": "assistant", "content": closure["main_text"],
                       "_closure_id": closure["closure_id"]})
    for idx in range(n_messages):
        tr.append_message({
            "role": "user" if idx % 2 == 0 else "assistant",
            "content": f"MSG{idx}-" + "x" * 600,
        })
    shared = SharedContext()
    shared.record(_Res(), "k")
    return ws, conv, tr, shared


def _run_on(fixture, path, domain, *, unit_id="U-1", window=None, refs="REFS_MARK",
            verify_paths=None, caps=None, budget=0, ext=True):
    cfg = _cfg(path, window=window, caps=caps, budget=budget)
    ws, conv, tr, shared = fixture
    llm = _Seen()
    trace = _Trace()
    runner = Runner(
        cfg, DomainRegistry(cfg), ws, llm, BUILTIN_TOOLS(ws),
        conversation=conv,
        session_transcript=tr if path in ("t1", "t1_pipeline") else None,
        shared=shared, trace=trace,
        ext_segments=[{"text": "EXT_MARK"}] if ext else None)
    runner.registry.activate(["user"])
    params = dict(_PARAMS)
    params["references"] = refs
    runner.run_unit(unit_id, domain, params, verify_paths=verify_paths)
    return llm.seen[0], trace.events


def _run(path, domain, *, window=None, n_messages=0, refs="REFS_MARK",
         verify_paths=None, caps=None, budget=0, ext=True):
    return _run_on(_fixture(n_messages), path, domain, window=window, refs=refs,
                   verify_paths=verify_paths, caps=caps, budget=budget, ext=ext)


def _classify(message) -> str:
    content = str(message.get("content") or "")
    text = content.lstrip("\n")
    role = str(message.get("role") or "")
    if role == "system":
        return "system"
    for prefix, name in (
            ("[任务头]", "header"), ("[上下文清单]", "manifest"),
            ("[任务交接]", "handoff"), ("[产物索引]", "artifact_index"),
            ("[验收对象索引]", "verify_index"), ("[补充上下文", "supplements"),
            ("[同任务已完成碎片的经验]", "shared"), ("[扩展提示]", "extensions"),
            ("[会话历史]", "history"), ("[上一轮碎片上下文]", "digest"),
            ("[任务收口", "closure"), ("[任务状态]", "state_card"),
            ("[恢复]", "resume")):
        if text.startswith(prefix):
            return name
    if text.startswith("任务背景："):
        return "prompt"
    if "TASK_MARK" in content:
        return "task"
    if "PLAN_MARK" in content:
        return "plan"
    if "ACCEPT_MARK" in content:
        return "acceptance"
    if "GOAL_MARK" in content:
        return "unit"
    if text.startswith("DIGEST_MARK"):
        return "digest"
    if role in ("user", "assistant", "tool"):
        return "t1"
    return "other"


def _event(events, name):
    return next((event for event in events if event["event"] == name), {})


def _cell(messages, events) -> dict:
    order = [_classify(message) for message in messages]
    duplicates = {name: order.count(name) for name in set(order)
                  if order.count(name) > 1}
    trim = _event(events, "context_trimmed")
    pipe = _event(events, "context_pipeline")
    return {
        "messages": len(messages),
        "tokens": sum(estimate_tokens(str(m.get("content", "")))
                      for m in messages),
        "order": order,
        "duplicates": duplicates,
        "system_first": bool(messages and _classify(messages[0]) == "system"),
        "prompt_last": bool(messages and _classify(messages[-1]) == "prompt"),
        "manifest_last": bool(messages and _classify(messages[-1]) == "manifest"),
        "header_present": "header" in order,
        "plan_present": "plan" in order,
        "empty_messages": sum(1 for m in messages
                              if not str(m.get("content") or "")),
        "trace_events": sorted({event["event"] for event in events}),
        "context_trimmed": {
            "count": len(trim.get("trimmed") or []),
            "keys": sorted({row.get("key") for row
                            in (trim.get("trimmed") or [])}),
            "budget_tokens": trim.get("budget_tokens"),
        } if trim else {},
        "pipeline": {
            "order": list(pipe.get("order") or ()),
            "omitted": list(pipe.get("omitted") or ()),
            "trimmed": dict(pipe.get("trimmed") or {}),
            "over_budget": bool(pipe.get("over_budget")),
            "budget_tokens": int(pipe.get("budget_tokens") or 0),
        } if pipe else {},
        "projection_omitted": list(
            _event(events, "projection_applied").get("omitted") or ()),
    }


@functools.lru_cache(maxsize=1)
def capture_matrix() -> dict:
    paths = {}
    for path in PATHS:
        paths[path] = {}
        for domain in DOMAINS:
            messages, events = _run(
                path, domain,
                verify_paths=["dep.py"] if domain == "verify" else None)
            paths[path][domain] = _cell(messages, events)
    return {"paths": paths}


@functools.lru_cache(maxsize=1)
def capture_small_window() -> dict:
    out = {}
    out["default"] = _cell(*_run(
        "default", "execute", window=4000,
        refs="REF_START-" + "z" * 20000))
    out["t1"] = _cell(*_run(
        "t1", "execute", window=4000, n_messages=120))
    out["t1_pipeline"] = _cell(*_run(
        "t1_pipeline", "execute", window=4000, n_messages=120))
    for path in ("t1", "t1_pipeline"):
        out[path]["pipeline_trace_omitted_header"] = (
            "header" in (out[path]["pipeline"].get("omitted") or ()))
    return out


def measure_default_on(sizes=(5, 20, 50)) -> dict:
    result = {}
    for size in sizes:
        row = {}
        for path in ("default", "t1", "t1_pipeline"):
            messages, _events = _run(path, "execute", n_messages=size)
            row[f"{path}_messages"] = len(messages)
            row[f"{path}_tokens"] = sum(
                estimate_tokens(str(m.get("content", "")))
                for m in messages)
        fixture = _fixture(size)
        first, _ = _run_on(fixture, "t1_pipeline", "execute", unit_id="U-1")
        second, _ = _run_on(fixture, "t1_pipeline", "execute", unit_id="U-2")
        row["prefix_stable"] = all(
            str(first[i].get("content")) == str(second[i].get("content"))
            for i in range(min(3, len(first), len(second))))
        result[str(size)] = row
    return result


def cap_guide() -> list:
    rows = []
    for cap in (2048, 4096, 8192, 16384):
        messages, events = _run("t1_pipeline", "execute", n_messages=120,
                                caps={"t1": cap})
        pipe = _event(events, "context_pipeline")
        cell = _cell(messages, events)
        trim = (pipe.get("trimmed") or {}).get("t1") or {}
        rows.append({
            "cap": cap,
            "final_messages": cell["messages"],
            "final_tokens": cell["tokens"],
            "dropped": int(trim.get("dropped") or 0),
            "dropped_tokens": int(trim.get("tokens") or 0),
            "over_cap": bool(trim.get("over_cap")),
            "pipeline_omitted": list(pipe.get("omitted") or ()),
            "header_present": cell["header_present"],
            "prompt_last": cell["prompt_last"],
        })
    return rows


def main() -> None:
    print(json.dumps({
        "matrix": capture_matrix(),
        "small_window": capture_small_window(),
        "default_on": measure_default_on(),
        "cap_guide": cap_guide(),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
