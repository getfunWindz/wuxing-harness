"""Rust 迁移 Phase 0：对照回放夹具基线（Python 引擎）。"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "e2e" / "replay" / "fixtures"


def test_fixtures_exist_with_expected():
    files = sorted(FIXTURES.glob("*.json"))
    assert len(files) >= 2
    for p in files:
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data["id"] and data["task_text"]
        assert data["expected"], f"{p.name} 缺 expected（先 --record）"


def test_replay_baseline_matches_expected():
    from scripts.replay_harness import diff_summary, run_fixture

    for p in sorted(FIXTURES.glob("*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        got = run_fixture(data)
        diff = diff_summary(data["expected"], got)
        assert not diff, f"{p.name} 基线漂移：{diff}"


def test_replay_summary_is_deterministic():
    from scripts.replay_harness import run_fixture

    data = json.loads((FIXTURES / "calc-html.json").read_text(encoding="utf-8"))
    assert run_fixture(data) == run_fixture(data)
