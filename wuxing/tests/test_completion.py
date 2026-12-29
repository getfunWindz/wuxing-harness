"""完成真实性门纯函数层（Phase 1）。"""
import json
import os
import pathlib
import time

from wuxing import completion
from wuxing.workspace import Workspace


def _ws(tmp_path):
    return Workspace(pathlib.Path(tmp_path))


def _mp4(tmp_path, rel="deliverables/media/out.mp4",
         payload=b"\x00\x00\x00\x18ftypisom" + b"0" * 100):
    p = pathlib.Path(tmp_path) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(payload)
    return p


def test_requested_goal_extracts_bare_mp4():
    goal = completion.requested_goal(
        "你可以寻找skill来完成生成出mp4的任务", since=100)
    assert "mp4" in goal["extensions"]
    assert goal["since"] == 100.0


def test_requested_goal_extracts_explicit_path_and_keyword_video():
    goal = completion.requested_goal(
        "请生成 `dist/demo.mp4`，并做一个宣传视频", since=0)
    assert "dist/demo.mp4" in goal["paths"]
    assert "mp4" in goal["extensions"]


def test_scan_artifacts_finds_new_mp4_and_skips_internal(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    (pathlib.Path(tmp_path) / ".wuxing").mkdir()
    (pathlib.Path(tmp_path) / ".wuxing" / "x.mp4").write_bytes(b"x")
    found = completion.scan_artifacts(ws, ["mp4"], since=time.time() - 60)
    assert [a["path"] for a in found] == ["deliverables/media/out.mp4"]


def test_scan_artifacts_respects_since(tmp_path):
    ws = _ws(tmp_path)
    p = _mp4(tmp_path)
    old = time.time() - 3600
    os.utime(p, (old, old))
    assert completion.scan_artifacts(
        ws, ["mp4"], since=time.time() - 60) == []


def test_failure_markers_detect_structured_and_markdown():
    assert completion.failure_markers('{"stages": [{"status": "failed"}]}')
    assert completion.failure_markers("| 90s 时长 | ❌ 未达成 |")
    assert completion.failure_markers("D2 规格符合性：不通过（FAIL）")
    assert completion.failure_markers("结论：不通过")


def test_failure_markers_ignore_normative_sentence():
    # 规范句不是自述失败（避免把「不满足即判未交付」误判）
    assert completion.failure_markers(
        "不满足任一项即判定「未交付」，需修复后重出。") == []


def test_scan_failure_markers_reads_text_deliverables(tmp_path):
    ws = _ws(tmp_path)
    (pathlib.Path(tmp_path) / "deliverables").mkdir()
    (pathlib.Path(tmp_path) / "deliverables" / "report.md").write_text(
        "| 4K 主片 | ❌ 未达成 |", encoding="utf-8")
    hits = completion.scan_failure_markers(ws, ["deliverables/report.md"])
    assert hits and hits[0]["path"] == "deliverables/report.md"


def test_goal_acceptance_fails_without_artifact(tmp_path):
    ws = _ws(tmp_path)
    goal = {"extensions": ["mp4"], "paths": [], "since": time.time() - 60}
    result = completion.evaluate_goal(goal, ws, dep_paths="")
    assert result["verdict"] == "unproven"
    assert any("*.mp4" in item.criterion for item in result["items"])


def test_goal_acceptance_passes_with_artifact_and_clean_dependency(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    (pathlib.Path(tmp_path) / "deliverables" / "report.md").write_text(
        "已完成。", encoding="utf-8")
    goal = {"extensions": ["mp4"], "paths": [], "since": time.time() - 60}
    result = completion.evaluate_goal(
        goal, ws, dep_paths="deliverables/report.md")
    assert result["verdict"] == "pass"
    assert result["artifacts"][0]["path"] == "deliverables/media/out.mp4"


def test_goal_acceptance_rejects_self_reported_failure_even_with_artifact(
        tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    (pathlib.Path(tmp_path) / "deliverables" / "report.md").write_text(
        "| 3840×2160 | ❌ 未达成 |", encoding="utf-8")
    goal = {"extensions": ["mp4"], "paths": [], "since": time.time() - 60}
    result = completion.evaluate_goal(
        goal, ws, dep_paths="deliverables/report.md")
    assert result["verdict"] == "unproven"
    assert result["failures"]


def test_goal_context_reports_artifacts_and_failures(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    (pathlib.Path(tmp_path) / "deliverables" / "report.md").write_text(
        "❌ 未交付", encoding="utf-8")
    goal = {"extensions": ["mp4"], "paths": [], "since": time.time() - 60}
    paths, block, failures = completion.goal_context(
        ws, goal, "deliverables/report.md")
    assert "deliverables/media/out.mp4" in paths
    assert "任务目标产物" in block and "自述失败" in block
    assert failures


def test_workspace_exists_and_size_are_binary_safe(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    assert ws.exists("deliverables/media/out.mp4") is True
    assert ws.size("deliverables/media/out.mp4") > 0
    assert ws.exists("missing.mp4") is False
    assert ws.exists("../escape.mp4") is False


def test_scan_files_finds_new_file_and_skips_internal(tmp_path):
    ws = _ws(tmp_path)
    (pathlib.Path(tmp_path) / "out.bin").write_bytes(b"x")
    (pathlib.Path(tmp_path) / ".wuxing").mkdir()
    (pathlib.Path(tmp_path) / ".wuxing" / "x.bin").write_bytes(b"x")
    found = completion.scan_files(ws, since=time.time() - 60)
    assert [row["path"] for row in found] == ["out.bin"]


def test_scan_files_respects_extension_filter(tmp_path):
    ws = _ws(tmp_path)
    (pathlib.Path(tmp_path) / "out.bin").write_bytes(b"x")
    (pathlib.Path(tmp_path) / "out.txt").write_text("x", encoding="utf-8")
    found = completion.scan_files(ws, since=time.time() - 60,
                                  extensions=["txt"])
    assert [row["path"] for row in found] == ["out.txt"]


def test_workspace_record_external_is_idempotent(tmp_path):
    ws = _ws(tmp_path)
    (pathlib.Path(tmp_path) / "out.bin").write_bytes(b"x")
    ws.record_external("out.bin", producer_unit="E1")
    ws.record_external("out.bin", producer_unit="E1")
    rows = [a for a in ws.manifest() if a.path == "out.bin"]
    assert len(rows) == 1
    assert rows[0].producer_unit == "E1"


def _write_json(tmp_path, rel, data):
    p = pathlib.Path(tmp_path) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_manifest_conflicts_detects_fps_and_codec_mismatch(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    _write_json(tmp_path, "deliverables/a.json", {
        "renders": [{"path": "deliverables/media/out.mp4", "width": 512,
                     "height": 288, "fps": 24, "video_codec": "h264"}]})
    _write_json(tmp_path, "deliverables/b.json", {
        "clips": [{"path": "deliverables/media/out.mp4", "width": 512,
                   "height": 288, "fps": 12, "sample_codec": "jpeg"}]})
    conflicts = completion.manifest_conflicts(
        ws, ["deliverables/a.json", "deliverables/b.json"])
    fields = {c["field"] for c in conflicts}
    assert "fps" in fields and "codec" in fields


def test_manifest_conflicts_ignores_consistent_records(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    for name in ("a.json", "b.json"):
        _write_json(tmp_path, f"deliverables/{name}", {
            "renders": [{"path": "deliverables/media/out.mp4",
                         "fps": 24, "video_codec": "h264"}]})
    assert completion.manifest_conflicts(
        ws, ["deliverables/a.json", "deliverables/b.json"]) == []


def test_goal_acceptance_rejects_manifest_conflict(tmp_path):
    ws = _ws(tmp_path)
    _mp4(tmp_path)
    _write_json(tmp_path, "deliverables/a.json", {
        "renders": [{"path": "deliverables/media/out.mp4",
                     "fps": 24, "video_codec": "h264"}]})
    _write_json(tmp_path, "deliverables/b.json", {
        "clips": [{"path": "deliverables/media/out.mp4",
                   "fps": 12, "sample_codec": "jpeg"}]})
    goal = {"extensions": ["mp4"], "paths": [], "since": time.time() - 60}
    result = completion.evaluate_goal(
        goal, ws, dep_paths="deliverables/a.json\ndeliverables/b.json")
    assert result["verdict"] == "unproven"
    assert result["conflicts"]


def test_dependency_paths_collects_deliverables_and_artifacts():
    from wuxing.protocols import Artifact, UnitResult

    done = {
        "A": UnitResult(unit_id="A", domain_id="execute", status="ok",
                        deliverables=["a.md"],
                        artifacts=[Artifact(path=".wuxing/reports/A-result.md",
                                            kind="result")]),
        "B": UnitResult(unit_id="B", domain_id="plan", status="ok",
                        deliverables=["b.md"]),
    }
    frag = {"deps": ["A", "B"]}
    paths = completion.dependency_paths(done, frag)
    assert paths == ["a.md", ".wuxing/reports/A-result.md", "b.md"]


def test_dependency_allowed_enforces_exact_paths():
    assert completion.dependency_allowed("a.md", "a.md\nb.md") is True
    assert completion.dependency_allowed("wrong.md", "a.md\nb.md") is False
    assert completion.dependency_allowed("anything.md", None) is True


def test_missing_dependency_paths_detects_missing_file(tmp_path):
    from wuxing.protocols import Artifact, UnitResult

    ws = _ws(tmp_path)
    (pathlib.Path(tmp_path) / "a.md").write_text("x", encoding="utf-8")
    done = {"A": UnitResult(unit_id="A", domain_id="execute", status="ok",
                            deliverables=["a.md"],
                            artifacts=[Artifact(path="a.md", kind="result")])}
    assert completion.missing_dependency_paths(
        done, {"deps": ["A"]}, ws.root) == []
    (pathlib.Path(tmp_path) / "a.md").unlink()
    assert completion.missing_dependency_paths(
        done, {"deps": ["A"]}, ws.root) == ["A:a.md"]
