"""A3（2026-11-22）：Runner 产出 T1 原始消息增量（最终 attempt）。"""
from __future__ import annotations

import pathlib

from wuxing.config import EngineConfig
from wuxing.protocols import UnitResult
from wuxing.runner_records import RunnerRecordsMixin
from wuxing.workspace import Workspace


def test_unit_result_carries_t1_delta():
    res = UnitResult(unit_id="F-1", domain_id="execute", status="ok",
                     t1_delta=[{"role": "user", "content": "tool result"}])
    assert res.t1_delta[0]["content"] == "tool result"


def test_unit_result_t1_delta_defaults_empty():
    res = UnitResult(unit_id="F-1", domain_id="execute", status="ok")
    assert res.t1_delta == []


class _R(RunnerRecordsMixin):
    """最小桩：只覆盖 `_append_round_history` 需要的属性。"""

    def __init__(self, tmp_path):
        self._messages = []
        self._t1_delta = []
        self.cfg = EngineConfig()
        self.ws = Workspace(pathlib.Path(tmp_path))
        self.trace = None
        self._max_tool_chars = 8192

    def _sanitize_enabled(self):
        return False


def test_append_round_history_fills_delta(tmp_path):
    runner = _R(tmp_path)
    runner._append_round_history("assistant text", ["[tool] ok"])
    assert runner._t1_delta
    assert any("tool" in m["content"] for m in runner._t1_delta)
    kinds = [m.get("_t1_kind") for m in runner._t1_delta]
    assert "assistant_text" in kinds
    assert "tool_result" in kinds
    assert all(m.get("_unit_id") == "" for m in runner._t1_delta)


def test_append_round_history_with_unit_id_tags_delta(tmp_path):
    runner = _R(tmp_path)
    runner._append_round_history("assistant text", ["[tool] ok"],
                                 unit_id="F-1")
    assert all(m.get("_unit_id") == "F-1" for m in runner._t1_delta)
