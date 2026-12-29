"""P2-D：工作区卫生扫描（%VAR% / 系统缓存拷贝 / 大二进制垃圾）。"""
import pathlib

from wuxing.workspace_hygiene import format_note, scan


def test_scan_detects_literal_var_and_system_cache(tmp_path):
    d = tmp_path / "%SystemDrive%" / "ProgramData/Microsoft/Windows/Caches"
    d.mkdir(parents=True)
    (d / "x.bin").write_bytes(b"x")
    report = scan(tmp_path)
    kinds = {f["kind"] for f in report["findings"]}
    assert "var-literal" in kinds
    assert "system-cache" in kinds


def test_scan_clean_workspace(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.py").write_text("print(1)", encoding="utf-8")
    assert scan(tmp_path)["findings"] == []


def test_format_note_lists_findings(tmp_path):
    (tmp_path / "%TEMP%").mkdir()
    report = scan(tmp_path)
    note = format_note(report)
    assert "工作区卫生" in note and "%TEMP%" in note


def test_scan_large_junk_file(tmp_path):
    from wuxing.workspace_hygiene import LARGE_BYTES

    p = pathlib.Path(tmp_path) / "dump.log"
    p.write_bytes(b"0" * LARGE_BYTES)
    report = scan(tmp_path)
    assert any(f["kind"] == "large-junk" and f["path"] == "dump.log"
               for f in report["findings"])


def test_engine_blocks_when_enabled(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    (tmp_path / "%SystemDrive%").mkdir()
    eng = Engine(cfg=EngineConfig(workspace_hygiene_block=True),
                 workdir=pathlib.Path(tmp_path), llm=MockLlmProvider(),
                 auto_confirm=True)
    res = eng.run_task("做点事", overrides=["no_map"])
    assert res.status == "failed"
    assert "工作区卫生" in res.report
    assert res.goal_verified is False


def test_engine_reports_without_blocking(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    (tmp_path / "%TEMP%").mkdir()
    eng = Engine(cfg=EngineConfig(speed_tier="normal", auto_tier=False,
                                  max_loop_rounds=1, max_unit_budget=1),
                 workdir=pathlib.Path(tmp_path), llm=MockLlmProvider(),
                 auto_confirm=True)
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "plan", "deps": [],
         "text": "规划", "deliverables": ["decision"], "attempts": 0},
    ]
    res = eng.run_task("做点事", overrides=["no_map"])
    assert "工作区卫生" in res.report
