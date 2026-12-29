"""Wave3 Phase 1：DAG 修订账本（owner/claim/replan）与冲突边纯核心。"""
from __future__ import annotations

import copy
import json

import pytest

from wuxing.dag_ledger import (
    append_revision,
    can_replan,
    conflict_edges,
    current_revision,
    handoff,
    initial_revision,
    validate_ledger,
)


def _frags():
    return [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "deliverables": ["a.py"], "_internal": "x", "text": "写 a"},
        {"fragment_id": "F-2", "domain": "execute", "deps": [],
         "deliverables": ["a.py", "b.py"]},
        {"fragment_id": "F-3", "domain": "verify", "deps": ["F-1"],
         "deliverables": ["a.py"]},
    ]


def _ledger():
    return initial_revision(_frags(), owner="", task_id="task-1")


def test_initial_revision_front_owner_and_fields():
    ledger = _ledger()
    assert ledger["schema_version"] == 1
    assert ledger["task_id"] == "task-1"
    assert len(ledger["revisions"]) == 1
    rev = ledger["revisions"][0]
    assert rev["seq"] == 1
    assert rev["owner"] == ""
    assert rev["supersedes"] is None
    assert rev["front"] is True
    assert rev["reason"] == "initial"
    assert ledger["current"] == rev["revision_id"]
    assert current_revision(ledger)["revision_id"] == rev["revision_id"]


def test_append_revision_requires_current_owner():
    ledger = _ledger()
    # 初始 owner 为空：第一个非空 owner 认领
    claimed = append_revision(ledger, _frags(), owner="s1", reason="replan")
    assert current_revision(claimed)["owner"] == "s1"
    assert current_revision(claimed)["seq"] == 2
    assert current_revision(claimed)["supersedes"] == \
        ledger["revisions"][0]["revision_id"]
    assert can_replan(claimed, "s1") is True
    assert can_replan(claimed, "s2") is False
    assert can_replan(claimed, "") is False
    with pytest.raises(PermissionError):
        append_revision(claimed, _frags(), owner="s2")
    with pytest.raises(ValueError):
        append_revision(claimed, _frags(), owner="")


def test_handoff_allows_owner_transfer():
    claimed = append_revision(_ledger(), _frags(), owner="s1")
    moved = handoff(claimed, by="s1", to="s2")
    cur = current_revision(moved)
    assert cur["owner"] == "s2"
    assert cur["handoff_from"] == "s1"
    assert cur["seq"] == 3
    assert can_replan(moved, "s2") is True
    assert can_replan(moved, "s1") is False
    with pytest.raises(PermissionError):
        handoff(moved, by="s1", to="s3")
    with pytest.raises(ValueError):
        handoff(moved, by="s2", to="")


def test_validate_rejects_duplicate_id_bad_seq_and_supersedes():
    ledger = append_revision(_ledger(), _frags(), owner="s1")
    assert validate_ledger(ledger) == []

    dup = copy.deepcopy(ledger)
    dup["revisions"][1]["revision_id"] = dup["revisions"][0]["revision_id"]
    assert any("revision_id" in e or "重复" in e for e in validate_ledger(dup))

    bad_seq = copy.deepcopy(ledger)
    bad_seq["revisions"][1]["seq"] = 9
    assert any("seq" in e for e in validate_ledger(bad_seq))

    bad_sup = copy.deepcopy(ledger)
    bad_sup["revisions"][1]["supersedes"] = "missing"
    assert any("supersedes" in e for e in validate_ledger(bad_sup))

    bad_cur = copy.deepcopy(ledger)
    bad_cur["current"] = "missing"
    assert any("current" in e for e in validate_ledger(bad_cur))

    bad_front = copy.deepcopy(ledger)
    bad_front["revisions"][1]["front"] = True
    assert any("front" in e for e in validate_ledger(bad_front))


def test_conflict_edges_report_overlap_but_keep_deps():
    frags = _frags()
    before = copy.deepcopy(frags)
    edges = conflict_edges(frags)
    # F-1/F-2 重叠 a.py（无依赖）；F-1/F-3 有依赖（跳过）；
    # F-2/F-3 重叠 a.py 且无依赖 → 报
    pairs = {(e["a"], e["b"]) for e in edges}
    assert ("F-1", "F-2") in pairs
    assert ("F-2", "F-3") in pairs
    assert ("F-1", "F-3") not in pairs
    assert frags == before, "冲突报告不得修改 deps/交付物"
    assert all(e["paths"] for e in edges)


def test_internal_keys_are_stripped_from_ledger():
    ledger = _ledger()
    stored = ledger["revisions"][0]["fragments"]
    for frag in stored:
        assert "_internal" not in frag
        assert set(frag) <= {"fragment_id", "domain", "deps", "deliverables",
                             "text"}
    assert stored[0]["text"] == "写 a"


def test_current_revision_is_last_after_append_and_handoff():
    ledger = append_revision(_ledger(), _frags(), owner="s1")
    moved = handoff(ledger, by="s1", to="s2")
    assert current_revision(moved)["revision_id"] == \
        moved["revisions"][-1]["revision_id"]
    assert len(moved["revisions"]) == 3


def test_replan_rejects_empty_owner():
    with pytest.raises(ValueError):
        append_revision(_ledger(), _frags(), owner="")


def test_validate_rejects_bad_schema_and_empty_revisions():
    assert any("schema" in e for e in validate_ledger({"schema_version": 9,
                                                       "revisions": []}))
    assert any("revisions" in e for e in validate_ledger({"schema_version": 1,
                                                          "revisions": []}))


def test_tickets_recorded_and_inherited():
    ledger = initial_revision(_frags(), owner="s1", tickets=["T-1", "T-2"])
    assert current_revision(ledger)["tickets"] == ["T-1", "T-2"]
    out = append_revision(ledger, _frags(), owner="s1")
    assert current_revision(out)["tickets"] == ["T-1", "T-2"]


def test_save_load_roundtrip(tmp_path):
    from wuxing.dag_ledger import load_ledger, save_ledger

    ledger = append_revision(_ledger(), _frags(), owner="s1",
                             tickets=["T-1"])
    path = tmp_path / "ledger.json"
    save_ledger(path, ledger)
    assert path.is_file()
    assert load_ledger(path) == ledger


def test_load_missing_returns_none(tmp_path):
    from wuxing.dag_ledger import load_ledger

    assert load_ledger(tmp_path / "missing.json") is None


def test_save_rejects_invalid_ledger_and_load_rejects_corrupt(tmp_path):
    from wuxing.dag_ledger import load_ledger, save_ledger

    path = tmp_path / "ledger.json"
    with pytest.raises(ValueError):
        save_ledger(path, {"schema_version": 9, "revisions": []})
    assert not path.exists()

    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_ledger(path)

    path.write_text(json.dumps({"schema_version": 1, "revisions": []}),
                    encoding="utf-8")
    with pytest.raises(ValueError):
        load_ledger(path)


def test_ledger_view_public_fields_and_current():
    from wuxing.dag_ledger import initial_revision, ledger_view

    led = initial_revision(
        [{"fragment_id": "F-1", "domain": "execute", "deps": [],
          "deliverables": ["a.py"], "text": "写 a", "_internal": "drop"}],
        owner="conversation-1.jsonl", task_id="fp-1", tickets=["T-1"])
    view = ledger_view(led)
    assert view["schema_version"] == 1
    assert view["task_id"] == "fp-1"
    assert view["current"]["seq"] == 1
    assert view["current"]["owner"] == "conversation-1.jsonl"
    assert view["current"]["tickets"] == ["T-1"]
    frag = view["current"]["fragments"][0]
    assert frag["fragment_id"] == "F-1"
    assert frag["text"] == "写 a"
    assert "_internal" not in frag
    assert view["revisions"] == [view["current"]]


def test_ledger_view_missing_or_invalid_is_empty():
    from wuxing.dag_ledger import ledger_view

    assert ledger_view(None)["revisions"] == []
    assert ledger_view({})["current"] is None
