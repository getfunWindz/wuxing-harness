"""批6 收尾：pipeline+T1 双开时，verify 工作区产物索引去重（由 layer 提供）。"""
from __future__ import annotations

import pathlib
import tempfile

import pytest

from wuxing.config import EngineConfig
from wuxing.llm.mock import MockLlmProvider
from wuxing.orchestrator import Orchestrator
from wuxing.registry import DomainRegistry
from wuxing.tools.builtin import BUILTIN_TOOLS
from wuxing.workspace import Workspace


def _orch(cfg):
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    return Orchestrator(cfg, DomainRegistry(cfg), ws, MockLlmProvider(),
                        BUILTIN_TOOLS(ws))


def _dep_text(orch):
    _plan, text, _paths = orch._dep_context(
        {}, {"fragment_id": "V-1", "domain": "verify", "deps": []})
    return text


@pytest.mark.parametrize("pipeline,t1,expect", [
    (True, True, False),    # 双开：layer 接管，prompt 不再重复
    (True, False, True),    # 仅 pipeline：T1 未启用，layer 不生效
    (False, True, True),    # 仅 T1：旧路径
    (False, False, True),   # 全关：旧路径
])
def test_workspace_index_dedupe_matrix(monkeypatch, pipeline, t1, expect):
    monkeypatch.setattr(
        "wuxing.orchestrator.rank_deliverables",
        lambda ws, **kw: [("a.py", "code")])
    orch = _orch(EngineConfig(context_pipeline_enabled=pipeline,
                              session_transcript_enabled=t1))
    text = _dep_text(orch)
    assert ("[工作区交付物索引]" in text) is expect
