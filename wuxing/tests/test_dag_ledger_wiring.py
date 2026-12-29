"""Wave3 Phase 2/3：Engine DAG 账本接线（默认 off；owner/claim/replan）。"""
from __future__ import annotations

import json
import pathlib

import pytest

from wuxing.config import EngineConfig
from wuxing.dag_ledger import current_revision, load_ledger
from wuxing.engine import Engine


def _engine(tmp_path, *, enabled=True, run_id=None, **kwargs):
    cfg = EngineConfig(llm="mock", dag_ledger_enabled=enabled, **kwargs)
    return Engine(workdir=pathlib.Path(tmp_path), cfg=cfg, auto_confirm=True,
                  run_id=run_id)


def _trace_rows(tmp_path):
    path = pathlib.Path(tmp_path) / ".wuxing" / "trace.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _frags():
    return [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "deliverables": ["a.py"]},
        {"fragment_id": "F-2", "domain": "execute", "deps": [],
         "deliverables": ["a.py"]},
    ]


def test_default_off_writes_no_ledger(tmp_path):
    eng = _engine(tmp_path, enabled=False)
    eng.run_task("写一个报告")
    assert eng._dag_ledger is None
    assert not (pathlib.Path(tmp_path) / ".wuxing" / "dag_ledger").exists()
    assert not any(r.get("event") == "dag_revision"
                   for r in _trace_rows(tmp_path))


def test_enabled_records_initial_revision_and_trace(tmp_path):
    eng = _engine(tmp_path, enabled=True)
    eng.run_task("写一个报告")
    assert eng._dag_ledger is not None
    cur = current_revision(eng._dag_ledger)
    assert cur["seq"] == 1 and cur["front"] is True
    assert cur["owner"] == "cli"
    assert eng._dag_ledger_path.is_file()
    loaded = load_ledger(eng._dag_ledger_path)
    assert loaded["current"] == cur["revision_id"]
    events = [r for r in _trace_rows(tmp_path)
              if r.get("event") == "dag_revision"]
    assert events and events[-1]["owner"] == "cli"
    assert events[-1]["revision"] == cur["revision_id"]


def test_run_id_uses_run_scoped_path(tmp_path):
    eng = _engine(tmp_path, enabled=True, run_id="run-1")
    eng.run_task("写一个报告")
    assert eng._dag_ledger_path == (
        pathlib.Path(tmp_path) / ".wuxing" / "runs" / "run-1"
        / "dag_ledger.json")


def test_replan_appends_and_persists(tmp_path):
    from wuxing import tickets

    eng = _engine(tmp_path, enabled=True)
    eng.run_task("写一个报告")
    t = tickets.create(tmp_path, title="T")
    tickets.claim(tmp_path, t["id"], by="cli")
    before = current_revision(eng._dag_ledger)
    out = eng.replan_dag(_frags(), reason="user_replan", owner="cli",
                         tickets=[t["id"]])
    cur = current_revision(out)
    assert cur["seq"] == before["seq"] + 1
    assert cur["supersedes"] == before["revision_id"]
    assert cur["front"] is False
    assert cur["tickets"] == [t["id"]]
    loaded = load_ledger(eng._dag_ledger_path)
    assert loaded["current"] == cur["revision_id"]
    events = [r for r in _trace_rows(tmp_path)
              if r.get("event") == "dag_revision"]
    assert events[-1]["seq"] == cur["seq"]
    with pytest.raises(PermissionError):
        eng.replan_dag(_frags(), owner="other")


def test_replan_requires_enabled_and_ledger(tmp_path):
    eng = _engine(tmp_path, enabled=False)
    with pytest.raises(RuntimeError):
        eng.replan_dag(_frags(), owner="cli")

    eng2 = _engine(tmp_path / "on", enabled=True)
    with pytest.raises(RuntimeError):
        eng2.replan_dag(_frags(), owner="cli")


def test_consume_latest_revision_on_next_build(tmp_path):
    eng = _engine(tmp_path, enabled=True, dag_ledger_consume_enabled=True)
    eng.run_task("写一个报告")
    eng.replan_dag(
        [{"fragment_id": "F-REPLAY", "domain": "execute", "deps": [],
          "text": "REPLAY_ONLY", "deliverables": ["r.py"]}],
        owner="cli", reason="consume")
    frags = eng._build_fragments("写一个报告", None)
    assert any(f.get("fragment_id") == "F-REPLAY"
               and f.get("text") == "REPLAY_ONLY" for f in frags)
    assert any(r.get("event") == "dag_fragments_replayed"
               for r in _trace_rows(tmp_path))


def test_consume_off_by_default(tmp_path):
    eng = _engine(tmp_path, enabled=True)
    eng.run_task("写一个报告")
    eng.replan_dag(
        [{"fragment_id": "F-REPLAY", "domain": "execute", "deps": [],
          "text": "REPLAY_ONLY", "deliverables": ["r.py"]}],
        owner="cli", reason="consume")
    eng.cfg = type(eng.cfg)(**{**eng.cfg.__dict__,
                               "dag_ledger_consume_enabled": False})
    frags = eng._build_fragments("写一个报告", None)
    assert not any(f.get("fragment_id") == "F-REPLAY" for f in frags)


def test_dag_ledger_view_disabled(tmp_path):
    eng = _engine(tmp_path, enabled=False)
    eng.run_task("写一个报告")
    view = eng.dag_ledger_view()
    assert view["enabled"] is False
    assert view["available"] is False
    assert view["revisions"] == []


def test_dag_ledger_view_enabled_returns_public_shape(tmp_path):
    eng = _engine(tmp_path, enabled=True, run_id="run-view")
    eng.run_task("写一个报告")
    view = eng.dag_ledger_view()
    assert view["enabled"] is True
    assert view["available"] is True
    assert view["path"].endswith("dag_ledger.json")
    cur = view["current"]
    assert cur["seq"] == 1 and cur["owner"] == "cli"
    assert "fragments" in cur and "conflict_edges" in cur


def test_dag_ledger_view_corrupt_file_is_visible_error(tmp_path):
    eng = _engine(tmp_path, enabled=True)
    eng.run_task("写一个报告")
    eng._dag_ledger_path.write_text("{bad", encoding="utf-8")
    eng._dag_ledger = None
    view = eng.dag_ledger_view()
    assert view["available"] is False
    assert view["error"] != ""


def _mismatch_trace(tmp_path):
    return [r for r in _trace_rows(tmp_path)
            if r.get("event") == "dag_ledger_claim_mismatch"]


def test_init_dag_ledger_claim_mismatch_traces_and_skips(tmp_path):
    from wuxing import tickets

    eng = _engine(tmp_path, enabled=True)
    t = tickets.create(tmp_path, title="A")
    tickets.claim(tmp_path, t["id"], by="other")
    eng._init_dag_ledger(_frags(), "任务", None, ticket_ids=[t["id"]])
    assert eng._dag_ledger is None
    rows = _mismatch_trace(tmp_path)
    assert rows and rows[-1]["details"].startswith(
        f"{t['id']}:claimed_by_other")
    assert any(r.get("event") == "dag_ledger_error"
               for r in _trace_rows(tmp_path))


def test_init_dag_ledger_claims_match_records_tickets(tmp_path):
    from wuxing import tickets

    eng = _engine(tmp_path, enabled=True)
    t = tickets.create(tmp_path, title="A")
    tickets.claim(tmp_path, t["id"], by="cli")
    ledger = eng._init_dag_ledger(_frags(), "任务", None,
                                  ticket_ids=[t["id"]])
    assert ledger is not None
    assert current_revision(ledger)["tickets"] == [t["id"]]


def test_replan_rejects_claim_mismatch_and_unclaimed(tmp_path):
    from wuxing import tickets

    eng = _engine(tmp_path, enabled=True)
    eng.run_task("写一个报告")
    t1 = tickets.create(tmp_path, title="A")
    tickets.claim(tmp_path, t1["id"], by="old-session")
    with pytest.raises(PermissionError, match="票据认领"):
        eng.replan_dag(_frags(), owner="cli", tickets=[t1["id"]])
    assert _mismatch_trace(tmp_path)

    t2 = tickets.create(tmp_path, title="B")   # 空认领
    with pytest.raises(PermissionError, match="票据认领"):
        eng.replan_dag(_frags(), owner="cli", tickets=[t2["id"]])

    tickets.claim(tmp_path, t2["id"], by="cli")
    out = eng.replan_dag(_frags(), owner="cli", tickets=[t2["id"]])
    assert current_revision(out)["tickets"] == [t2["id"]]


def test_dag_ledger_view_for_run_reads_historical_file(tmp_path):
    eng = _engine(tmp_path, enabled=True, run_id="run-hist")
    eng.run_task("写一个报告")
    path = eng._dag_ledger_path
    view = Engine.dag_ledger_view_for_run(tmp_path, "run-hist")
    assert view["enabled"] is True and view["available"] is True
    assert view["current"]["seq"] == 1
    assert view["path"] == str(path)


def test_dag_ledger_view_for_run_missing_and_bad_id(tmp_path):
    assert Engine.dag_ledger_view_for_run(
        tmp_path, "nope")["available"] is False
    assert Engine.dag_ledger_view_for_run(
        tmp_path, "../evil")["available"] is False
