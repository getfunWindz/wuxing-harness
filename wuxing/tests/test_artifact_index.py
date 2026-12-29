"""批6 收尾（2026-11-29）：产物索引助手 + pipeline 预算配置。"""
from __future__ import annotations

from wuxing.artifact_index import real_deliverable_index
from wuxing.config import EngineConfig
from wuxing.protocols import Artifact


class _WS:
    def __init__(self, items):
        self._items = items

    def manifest(self):
        return self._items


def test_real_deliverable_index_filters_and_dedupes():
    ws = _WS([
        Artifact(path="old.py", kind="code"),
        Artifact(path="plan.md", kind="plan"),
        Artifact(path=".wuxing/trace.jsonl", kind="code"),
        Artifact(path="new.py", kind="code"),
        Artifact(path="old.py", kind="code"),
        Artifact(path="task_state.json", kind="code"),
    ])
    # manifest 列表按时间正序 → reversed 后新→旧；old.py 的重复项只保留一次
    assert real_deliverable_index(ws) == [("old.py", "code"),
                                          ("new.py", "code")]


def test_real_deliverable_index_respects_limit():
    ws = _WS([Artifact(path=f"f{i}.py", kind="code") for i in range(15)])
    assert len(real_deliverable_index(ws, limit=10)) == 10


def test_real_deliverable_index_tolerates_broken_manifest():
    class _Broken:
        def manifest(self):
            raise OSError("boom")

    assert real_deliverable_index(_Broken()) == []


def test_context_pipeline_budget_default():
    cfg = EngineConfig()
    assert cfg.context_pipeline_budget_tokens == 0


def test_context_pipeline_layer_caps_default():
    cfg = EngineConfig()
    assert cfg.context_pipeline_layer_caps == {}
