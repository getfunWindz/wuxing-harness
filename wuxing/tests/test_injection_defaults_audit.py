"""注入默认选择审计（2026-11-30）：结构不变量 + 已知缺陷 xfail。

只读：不修改默认开关；缺陷以 xfail(strict=False) 记录，修复后自然 XPASS。
证据与复现见 `docs/WUXING_注入默认选择审计_2026-11-30.md`。
"""
from __future__ import annotations

from scripts.injection_defaults_audit import (
    cap_guide,
    capture_matrix,
    capture_small_window,
    measure_default_on,
)

_BLOCK_CLASSES = {
    "system", "header", "skills", "task", "plan", "acceptance", "unit",
    "history", "digest", "extensions", "shared", "supplements",
    "verify_index", "closure", "handoff", "artifact_index", "manifest",
    "prompt", "state_card", "resume",
}


def _cell(path, domain):
    return capture_matrix()["paths"][path][domain]


def test_capture_matrix_contract():
    out = capture_matrix()
    assert set(out["paths"]) == {"default", "legacy", "t1", "t1_pipeline"}
    for domains in out["paths"].values():
        for domain in ("plan", "execute", "verify", "user"):
            cell = domains[domain]
            assert cell["messages"] >= 3
            assert cell["system_first"] is True
            assert cell["order"][0] == "system"


def test_default_projection_order_execute():
    cell = _cell("default", "execute")
    # F5（2026-11-30）：有 unit 时不注入 manifest。
    assert cell["order"] == ["system", "task", "plan", "unit", "history",
                             "digest", "extensions", "shared"]
    assert cell["manifest_last"] is False
    assert "manifest" not in cell["order"]


def test_default_projection_verify_includes_acceptance():
    assert "acceptance" in _cell("default", "verify")["order"]


def test_legacy_order_and_prompt_not_last():
    cell = _cell("legacy", "execute")
    assert cell["order"] == ["system", "history", "digest", "prompt",
                             "extensions", "shared"]
    assert cell["prompt_last"] is False
    assert cell["manifest_last"] is False
    assert "manifest" not in cell["order"]


def test_t1_order_and_prompt_last():
    cell = _cell("t1", "execute")
    assert cell["order"][:2] == ["system", "header"]
    assert "t1" in cell["order"]
    assert cell["order"][-2] == "manifest"   # F7：T1-only 也注入
    assert cell["prompt_last"] is True
    assert cell["manifest_last"] is False


def test_t1_pipeline_order_and_prompt_last():
    cell = _cell("t1_pipeline", "execute")
    assert cell["order"] == ["system", "header", "t1", "t1", "closure",
                             "handoff", "shared", "extensions", "manifest",
                             "prompt"]
    assert cell["prompt_last"] is True
    assert cell["manifest_last"] is False


def test_t1_pipeline_verify_dedupes_artifact_index():
    cell = _cell("t1_pipeline", "verify")
    assert "artifact_index" in cell["order"]
    assert "verify_index" not in cell["order"]
    assert "closure" in cell["order"]
    assert "handoff" in cell["order"]


def test_no_duplicate_blocks_each_path():
    for path, domains in capture_matrix()["paths"].items():
        for domain, cell in domains.items():
            dups = {name: count for name, count in cell["duplicates"].items()
                    if name in _BLOCK_CLASSES}
            assert dups == {}, (path, domain, dups)


def test_topology_of_paths():
    """默认=projection；legacy=T1 off+projection off；T1 路径 prompt 最后。"""
    assert _cell("default", "execute")["manifest_last"] is False
    assert _cell("legacy", "execute")["prompt_last"] is False
    assert _cell("t1", "execute")["prompt_last"] is True
    assert _cell("t1_pipeline", "execute")["prompt_last"] is True


def test_default_projection_survives_auto_trim():
    """C 方案：auto-trim 只裁 history/digest，不删 projection 稳定层。"""
    cell = capture_small_window()["default"]
    assert "plan" in cell["order"]
    assert "unit" in cell["order"]
    assert "over_budget" in cell["context_trimmed"]["keys"]


def test_auto_trim_leaves_no_empty_messages():
    assert capture_small_window()["default"]["empty_messages"] == 0


def test_t1_auto_trim_keeps_task_header():
    cell = capture_small_window()["t1"]
    assert cell["header_present"] is True
    assert "over_budget" in cell["context_trimmed"]["keys"]


def test_pipeline_trace_matches_final_messages():
    """header 不再被 post-trim 删除；trace 与最终消息一致。"""
    cell = capture_small_window()["t1_pipeline"]
    assert cell["header_present"] is True
    assert "header" in cell["pipeline"]["order"]
    assert "header" not in cell["pipeline"]["omitted"]


def test_t1_verify_keeps_closure():
    assert "closure" in _cell("t1", "verify")["order"]


def test_small_window_over_budget_visible():
    small = capture_small_window()
    for path in ("default", "t1", "t1_pipeline"):
        assert "over_budget" in small[path]["context_trimmed"]["keys"], path


def test_measure_default_on_contract():
    out = measure_default_on(sizes=(5, 20, 50))
    for size in ("5", "20", "50"):
        row = out[size]
        assert row["default_tokens"] > 0
        assert row["t1_tokens"] > 0
        assert row["t1_pipeline_tokens"] >= row["t1_tokens"]
        assert row["prefix_stable"] is True
    # 默认路径不看 T1：规模增大 token 不变；T1 路径随历史增长
    assert out["5"]["default_tokens"] == out["50"]["default_tokens"]
    assert out["20"]["t1_tokens"] > out["5"]["t1_tokens"]
    assert out["50"]["t1_tokens"] > out["20"]["t1_tokens"]
    # pipeline 固定层（manifest/handoff）为净增
    assert out["50"]["t1_pipeline_tokens"] > out["50"]["t1_tokens"]


def test_cap_guide_monotonic():
    rows = cap_guide()
    assert [row["cap"] for row in rows] == [2048, 4096, 8192, 16384]
    assert all(row["pipeline_omitted"] == [] for row in rows)
    assert all(row["prompt_last"] is True for row in rows)
    assert rows[0]["dropped"] >= rows[-1]["dropped"]
    assert rows[0]["final_tokens"] <= rows[-1]["final_tokens"]


def test_default_on_without_budget_is_not_over_budget():
    cell = _cell("t1_pipeline", "execute")
    assert cell["pipeline"]["budget_tokens"] == 0
    assert cell["pipeline"]["omitted"] == []
    assert cell["pipeline"]["over_budget"] is False
