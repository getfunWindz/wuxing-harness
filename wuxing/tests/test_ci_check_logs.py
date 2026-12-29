"""ci_check 日志采集（C5 采集面）。"""
from __future__ import annotations

import sys

from scripts.ci_check import _prune_logs, _run_logged


def test_run_logged_tees_output(tmp_path, capsys):
    log = tmp_path / "logs" / "engine-20260101-000000.log"
    code = _run_logged([sys.executable, "-c", "print('hello-log')"], log)
    assert code == 0
    assert "hello-log" in log.read_text(encoding="utf-8")
    assert "hello-log" in capsys.readouterr().out


def test_run_logged_returns_nonzero(tmp_path):
    code = _run_logged(
        [sys.executable, "-c", "raise SystemExit(3)"],
        tmp_path / "x.log",
    )
    assert code == 3


def test_prune_logs_keeps_latest(tmp_path):
    for index in range(25):
        (tmp_path / f"engine-20260101-0000{index:02d}.log").write_text(
            "x", encoding="utf-8"
        )
    assert _prune_logs(tmp_path, "engine", keep=20) == 5
    assert len(list(tmp_path.glob("engine-*.log"))) == 20
    assert not (tmp_path / "engine-20260101-000000.log").exists()
