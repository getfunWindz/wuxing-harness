"""P1（2026-11-22）：projection 退出 T1 注入。

约束：
- T1 active 且 `projection_injection_enabled=False`（默认）：**不调用**
  `_build_projected_messages`，只 trace `projection_observe_only`；
- T1 off：旧 `projection_enabled` 路径完全不变；
- T1 active + 显式 `projection_injection_enabled=True`：允许注入（实验/测试路径）。
"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace

from wuxing.config import EngineConfig
from wuxing.registry import DomainRegistry
from wuxing.runner import Runner
from wuxing.session_transcript import SessionTranscript
from wuxing.tools.loader import load_tools
from wuxing.trace import TraceLogger
from wuxing.workspace import Workspace


class _SeenLlm:
    def __init__(self):
        self.seen = []

    def name(self):
        return "seen"

    def chat(self, messages, tools=None):
        self.seen.append([dict(m) for m in messages])
        return "方案：完成"


def _t1(tmp_path):
    transcript = SessionTranscript(pathlib.Path(tmp_path) / "t1.jsonl",
                                   session_id="S1")
    transcript.append_user_turn("T1-MARK")
    return transcript


def _runner(tmp_path, *, transcript, projection_injection_enabled=False):
    ws = Workspace(pathlib.Path(tmp_path))
    cfg = EngineConfig(projection_enabled=True,
                       projection_injection_enabled=projection_injection_enabled,
                       session_transcript_enabled=transcript is not None)
    llm = _SeenLlm()
    trace = TraceLogger(pathlib.Path(tmp_path) / "trace.jsonl")
    runner = Runner(cfg, DomainRegistry(cfg), ws, llm, load_tools(ws),
                    session_transcript=transcript, trace=trace)
    return runner, llm, trace


def test_default_is_off():
    assert EngineConfig().projection_injection_enabled is False


def test_t1_active_skips_projection_build_by_default(tmp_path, monkeypatch):
    def _boom(self, **_kwargs):
        raise AssertionError("T1 active 默认不得调用 _build_projected_messages")

    monkeypatch.setattr(Runner, "_build_projected_messages", _boom)
    runner, llm, trace = _runner(tmp_path, transcript=_t1(tmp_path))
    res = runner.run_unit("U-1", "plan", {"goal": "plan:x"})
    assert res.status == "ok"
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert any("T1-MARK" in c for c in contents)
    # F7（2026-11-30）：T1-only 也注入 manifest（在 prompt 之前）。
    assert any("[上下文清单]" in c for c in contents)
    assert contents[-1].startswith("任务背景：")
    events = [r["event"] for r in trace.load()]
    assert "projection_observe_only" in events
    assert "projection_applied" not in events


def test_t1_off_still_builds_projection(tmp_path, monkeypatch):
    calls = {"n": 0}

    def _stub(self, **_kwargs):
        calls["n"] += 1

    monkeypatch.setattr(Runner, "_build_projected_messages", _stub)
    runner, _llm, _trace = _runner(tmp_path, transcript=None)
    res = runner.run_unit("U-1", "plan", {"goal": "plan:x"})
    assert res.status == "ok"
    assert calls["n"] >= 1


def test_t1_active_optin_injects_projection(tmp_path, monkeypatch):
    projected = SimpleNamespace(
        layer_sizes={"system": 1}, prefix_fp="fp-projected", omitted=[])
    manifest = SimpleNamespace(
        render=lambda: "[上下文清单] PROJECTED-MARK",
        total_tokens=1, layer_sizes={"system": 1}, omitted=[],
        prefix_fp="fp-projected", profile="execute", retrieval=[])

    def _stub(self, **_kwargs):
        return ([{"role": "user", "content": "PROJECTED-MARK"}],
                projected, manifest)

    monkeypatch.setattr(Runner, "_build_projected_messages", _stub)
    runner, llm, trace = _runner(
        tmp_path, transcript=_t1(tmp_path),
        projection_injection_enabled=True)
    res = runner.run_unit("U-1", "plan", {"goal": "plan:x"})
    assert res.status == "ok"
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    assert "PROJECTED-MARK" in contents
    assert any("[上下文清单] PROJECTED-MARK" == c for c in contents)
    events = [r["event"] for r in trace.load()]
    assert "projection_applied" in events
