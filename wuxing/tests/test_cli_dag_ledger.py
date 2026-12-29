"""Wave3 Phase 3：dag-ledger CLI（show/replan）。"""
from __future__ import annotations

import json
import sys

from wuxing.cli import main
from wuxing.dag_ledger import (
    current_revision,
    initial_revision,
    load_ledger,
    save_ledger,
)


def _frags(text="REPLAY_ONLY"):
    return [{"fragment_id": "F-REPLAY", "domain": "execute", "deps": [],
             "text": text, "deliverables": ["r.py"]}]


def test_cli_dag_ledger_show_and_replan(tmp_path, monkeypatch, capsys):
    path = tmp_path / "ledger.json"
    save_ledger(path, initial_revision(_frags("INITIAL"), owner="cli",
                                       task_id="task-1"))
    monkeypatch.setattr(sys, "argv", [
        "wuxing", "dag-ledger", "show", "--path", str(path)])
    assert main() == 0
    out = capsys.readouterr().out
    assert "current:" in out and "cli" in out and "F-REPLAY" in out

    frags_path = tmp_path / "frags.json"
    frags_path.write_text(json.dumps(_frags("REPLAY_ONLY")), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "wuxing", "dag-ledger", "replan", "--path", str(path),
        "--frags", str(frags_path), "--owner", "cli", "--tickets", "T-1"])
    assert main() == 0
    cur = current_revision(load_ledger(path))
    assert cur["seq"] == 2
    assert cur["tickets"] == ["T-1"]
    assert cur["fragments"][0]["text"] == "REPLAY_ONLY"


def test_cli_dag_ledger_replan_rejects_other_owner(tmp_path, monkeypatch,
                                                   capsys):
    path = tmp_path / "ledger.json"
    save_ledger(path, initial_revision(_frags(), owner="cli", task_id="t"))
    frags_path = tmp_path / "frags.json"
    frags_path.write_text(json.dumps(_frags()), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "wuxing", "dag-ledger", "replan", "--path", str(path),
        "--frags", str(frags_path), "--owner", "other"])
    assert main() == 2
    assert "error:" in capsys.readouterr().out
