"""W3.3 状态/交接生成守卫。"""
from __future__ import annotations

import datetime
import json
import pathlib

import yaml

from scripts.workflow_state import (
    scan_open_oq,
    scan_open_plans,
    write_state,
)


def _repo(tmp_path: pathlib.Path) -> pathlib.Path:
    (tmp_path / "docs" / "plans").mkdir(parents=True)
    (tmp_path / "workflow").mkdir()
    (tmp_path / "docs" / "archive" / "sessions").mkdir(parents=True)
    (tmp_path / "workflow" / "baseline.json").write_text(
        json.dumps({
            "version": 1,
            "engine": {"passed": 10, "skipped": 1, "failed": 0},
            "algo": {"passed": 5, "skipped": 0, "failed": 0},
            "frontend": {"passed": 7, "failed": 0},
            "e2e": {"passed": 19, "total": 20, "failed": 1},
        }),
        encoding="utf-8",
    )
    (tmp_path / "docs" / "WUXING_工作流系统设计_v0.1.md").write_text(
        "| OQ | 问题 | 影响 | 现状 | 认领 |\n"
        "|---|---|---|---|---|\n"
        "| OQ-1 | q1 | i | **已裁决 2026-10-02** | x |\n"
        "| OQ-8 | q8 | i | **待对比后定稿** | x |\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "plans" / "2026-01-01-old.md").write_text(
        "- [x] done\n- [ ] todo\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "plans" / "2026-01-02-done.md").write_text(
        "- [x] done\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "plans" / "2026-01-03-left.md").write_text(
        "- [ ] todo\n\n## 遗留\n\n- x\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "archive" / "sessions" / "2026-01-01-a.md").write_text(
        "# 2026-01-01 · A\n\n> **摘要**：首个事件\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "archive" / "sessions" / "2026-01-02-b.md").write_text(
        "# 2026-01-02 · B\n\n> **摘要**：第二个事件\n", encoding="utf-8"
    )
    return tmp_path


def test_scan_open_plans(tmp_path):
    repo = _repo(tmp_path)
    rows = scan_open_plans(repo, today=datetime.date(2026, 2, 1))
    files = [row["file"] for row in rows]
    assert files == ["docs/plans/2026-01-01-old.md"]
    assert rows[0]["done"] == 1 and rows[0]["total"] == 2
    assert rows[0]["stale"] is True


def test_scan_open_oq(tmp_path):
    repo = _repo(tmp_path)
    rows = scan_open_oq(repo)
    assert [row["id"] for row in rows] == ["OQ-8"]


def test_write_state_preserves_manual_and_renders(tmp_path):
    repo = _repo(tmp_path)
    (repo / "workflow" / "state.yaml").write_text(
        "next_actions:\n  - 做 A\nblocked:\n  - 等 B\n", encoding="utf-8"
    )
    state = write_state(repo, today=datetime.date(2026, 2, 1), events=1)
    assert state["next_actions"] == ["做 A"]
    assert state["blocked"] == ["等 B"]
    assert state["plans_open"][0]["file"].endswith("2026-01-01-old.md")
    saved = yaml.safe_load(
        (repo / "workflow" / "state.yaml").read_text(encoding="utf-8")
    )
    assert saved["next_actions"] == ["做 A"]
    assert saved["baseline"]["engine"]["passed"] == 10
    state_doc = (repo / "docs" / "state.md").read_text(encoding="utf-8")
    assert "10 passed / 1 skipped" in state_doc
    assert "2026-01-01-old.md" in state_doc
    assert "OQ-8" in state_doc
    assert "做 A" in state_doc
    assert "当前实测" not in state_doc
    handover = (repo / "docs" / "handover.md").read_text(encoding="utf-8")
    assert "2026-01-02 · B" in handover
    assert "2026-01-01 · A" not in handover  # events=1
    assert "state.md" in handover


def test_write_state_renders_measured_beside_recorded_baseline(tmp_path):
    repo = _repo(tmp_path)
    (repo / "workflow" / "state.yaml").write_text(
        "next_actions:\n"
        "  - 做 A\n"
        "blocked:\n"
        "  - 等 B\n"
        "measured:\n"
        "  at: '2026-11-12T16:01:52+00:00'\n"
        "  engine: {passed: 2317, skipped: 1, failed: 0, source: engine-x.log}\n"
        "  algo: {passed: 247, skipped: 0, failed: 0, source: algo-x.log}\n"
        "  frontend: {passed: 276, failed: 0, source: frontend-x.log}\n"
        "  e2e: {passed: 18, total: 20, failed: 2, status: FAIL, "
        "source: e2e-x.log}\n",
        encoding="utf-8",
    )
    state = write_state(repo, today=datetime.date(2026, 2, 1), events=0)
    assert state["measured"]["engine"]["passed"] == 2317
    saved = yaml.safe_load(
        (repo / "workflow" / "state.yaml").read_text(encoding="utf-8")
    )
    assert saved["measured"]["e2e"]["passed"] == 18
    state_doc = (repo / "docs" / "state.md").read_text(encoding="utf-8")
    assert "记录基线" in state_doc
    assert "当前实测" in state_doc
    assert "2317 passed / 1 skipped" in state_doc
    assert "18/20" in state_doc
    handover = (repo / "docs" / "handover.md").read_text(encoding="utf-8")
    assert "当前实测" in handover
    assert "2317 passed / 1 skipped" in handover
    assert "18/20" in handover
