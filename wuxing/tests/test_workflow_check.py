"""workflow_check 守卫（W3.1/W3.2）。

- C1：rules.yaml schema + L0/L1 完整性
- C2：workflow/RULES.md vs rules.yaml 渲染对拍
- C3：计划勾选（未勾 + 超 14 天告警；「遗留」节/行视为收口）
- C4：现役文档相对链接存在性
- C6：task_types 结构 + 技能名 kebab-case + 设计 §3.3 ID 集
- C7：委托 repo_hygiene 的内容卫生汇总
"""
from __future__ import annotations

import datetime
import json
import pathlib
import shutil

import pytest
import yaml

import scripts.workflow_check as wc
from scripts.workflow_check import (
    CheckResult,
    main,
    record_baseline,
    run_checks,
    write_lint_baseline,
)

REPO = pathlib.Path(__file__).resolve().parents[2]
CLEAN_HYGIENE = {"tracked": 0, "failures": [], "warnings": []}


def _temp_repo(tmp_path: pathlib.Path, *, tamper_rules_doc: bool = False) -> pathlib.Path:
    (tmp_path / "workflow").mkdir()
    shutil.copy(REPO / "workflow" / "rules.yaml", tmp_path / "workflow" / "rules.yaml")
    if tamper_rules_doc:
        (tmp_path / "workflow" / "RULES.md").write_text(
            "# 手改\n", encoding="utf-8"
        )
    else:
        shutil.copy(REPO / "workflow" / "RULES.md", tmp_path / "workflow" / "RULES.md")
    return tmp_path


def _mutate_rules(repo: pathlib.Path, mutate) -> None:
    path = repo / "workflow" / "rules.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _write(repo: pathlib.Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run(repo: pathlib.Path, *, today=None, hygiene=None) -> dict[str, CheckResult]:
    report = CLEAN_HYGIENE if hygiene is None else hygiene
    results = run_checks(repo, today=today, hygiene_report=report)
    return {result.check: result for result in results}


def test_run_checks_ok():
    results = run_checks(REPO, hygiene_report=CLEAN_HYGIENE)
    assert {r.check for r in results} == {
        "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10",
    }
    assert all(r.ok for r in results), [r for r in results if not r.ok]


def test_c1_reports_duplicate_rule(tmp_path):
    repo = _temp_repo(tmp_path)

    def mutate(data):
        data["rules"].append(dict(data["rules"][0]))

    _mutate_rules(repo, mutate)
    c1 = _run(repo)["C1"]
    assert not c1.ok and "重复" in c1.message


def test_c2_reports_tampered_rules_doc(tmp_path):
    repo = _temp_repo(tmp_path, tamper_rules_doc=True)
    c2 = _run(repo)["C2"]
    assert not c2.ok
    assert "手改" in c2.message


def test_c6_reports_bad_skill_name(tmp_path):
    repo = _temp_repo(tmp_path)

    def mutate(data):
        data["task_types"][0]["skills"] = ["Bad_Skill"]

    _mutate_rules(repo, mutate)
    c6 = _run(repo)["C6"]
    assert not c6.ok and "kebab-case" in c6.message


def test_c6_reports_unknown_task_type(tmp_path):
    repo = _temp_repo(tmp_path)

    def mutate(data):
        data["task_types"].append(
            {"id": "unknown", "scene": "x", "skills": [], "evidence": "E-x"}
        )

    _mutate_rules(repo, mutate)
    c6 = _run(repo)["C6"]
    assert not c6.ok and "§3.3" in c6.message


def test_c3_warns_on_stale_unchecked_plan(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/plans/2026-01-01-old.md", "# 计划\n\n- [ ] 未完成\n")
    c3 = _run(repo, today=datetime.date(2026, 2, 1))["C3"]
    assert c3.ok and c3.severity == "warning"
    assert "2026-01-01-old.md" in c3.message
    assert "31 天" in c3.message


def test_c3_ignores_recent_unchecked_plan(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/plans/2026-01-20-recent.md", "- [ ] 未完成\n")
    c3 = _run(repo, today=datetime.date(2026, 2, 1))["C3"]
    assert c3.message == ""
    assert "无超期未收口" in c3.summary


def test_c3_checked_plan_is_closed(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/plans/2026-01-01-done.md", "- [x] 完成\n- [X] 也完成\n")
    c3 = _run(repo, today=datetime.date(2026, 2, 1))["C3"]
    assert c3.message == ""


def test_c3_leftover_section_closes_plan(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/plans/2026-01-01-left.md",
        "- [ ] 未完成\n\n## 遗留\n\n- 后续处理\n",
    )
    c3 = _run(repo, today=datetime.date(2026, 2, 1))["C3"]
    assert c3.message == ""


def test_c3_leftover_bullet_closes_plan(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/plans/2026-01-01-left.md",
        "- 遗留观察（P1 登记）：后续接线\n- [ ] 未完成\n",
    )
    c3 = _run(repo, today=datetime.date(2026, 2, 1))["C3"]
    assert c3.message == ""


def test_c3_missing_plans_dir_skips(tmp_path):
    repo = _temp_repo(tmp_path)
    c3 = _run(repo)["C3"]
    assert c3.ok and "跳过" in c3.summary


def test_c4_accepts_existing_links(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/target.md", "# 目标\n")
    _write(repo, "README.md", "见 [目标](docs/target.md) 与 [锚](#x)。\n")
    c4 = _run(repo)["C4"]
    assert c4.ok and c4.message == ""


def test_c4_reports_broken_link_with_line(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "README.md", "第一行\n见 [丢失](docs/missing.md)\n")
    c4 = _run(repo)["C4"]
    assert not c4.ok
    assert "README.md:2" in c4.message
    assert "docs/missing.md" in c4.message


def test_c4_skips_longer_fence_with_inner_fence(tmp_path):
    repo = _temp_repo(tmp_path)
    body = "````markdown\n```\n[inner](docs/missing.md)\n```\n````\n"
    _write(repo, "README.md", body)
    assert _run(repo)["C4"].ok


def test_c4_skips_external_anchor_and_code(tmp_path):
    repo = _temp_repo(tmp_path)
    body = (
        "[web](https://example.com) [mail](mailto:a@b.c) [锚](#section)\n"
        "`[行内](docs/missing-inline.md)`\n"
        "```\n[fenced](docs/missing-fenced.md)\n```\n"
    )
    _write(repo, "README.md", body)
    assert _run(repo)["C4"].ok


def test_c4_scans_plans_and_public(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/plans/2026-01-01-x.md", "[坏](../missing.md)\n")
    _write(repo, "public/AGENTS.md", "[坏](missing-public.md)\n")
    c4 = _run(repo)["C4"]
    assert not c4.ok
    assert "docs/plans/2026-01-01-x.md:1" in c4.message
    assert "public/AGENTS.md:1" in c4.message


def test_c4_percent_decodes_target(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/我的 文档.md", "# ok\n")
    _write(
        repo,
        "README.md",
        "[文档](docs/%E6%88%91%E7%9A%84%20%E6%96%87%E6%A1%A3.md)\n",
    )
    assert _run(repo)["C4"].ok


def test_c4_archive_is_exempt(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/archive/old.md", "[坏](missing.md)\n")
    assert _run(repo)["C4"].ok


def test_c4_missing_docs_skips(tmp_path):
    repo = _temp_repo(tmp_path)
    c4 = _run(repo)["C4"]
    assert c4.ok and "跳过" in c4.summary


def test_c7_reports_hygiene_failure(tmp_path):
    repo = _temp_repo(tmp_path)
    report = {
        "tracked": 3,
        "failures": [("密钥模式", ["a.md:1"])],
        "warnings": [],
    }
    c7 = _run(repo, hygiene=report)["C7"]
    assert not c7.ok and "密钥模式" in c7.message


def test_c7_warns_on_machine_paths(tmp_path):
    repo = _temp_repo(tmp_path)
    report = {
        "tracked": 3,
        "failures": [],
        "warnings": [("机器路径残留（历史文档可保留）", ["a.md"])],
    }
    c7 = _run(repo, hygiene=report)["C7"]
    assert c7.ok and c7.severity == "warning"
    assert "机器路径" in c7.summary


def test_c7_ignores_untracked_category(tmp_path):
    repo = _temp_repo(tmp_path)
    report = {
        "tracked": 1,
        "failures": [("未跟踪且未忽略", ["new.md"])],
        "warnings": [],
    }
    c7 = _run(repo, hygiene=report)["C7"]
    assert c7.ok and c7.message == ""


def _write_baseline_readme(
    repo,
    numbers="引擎 **10 passed** · 算法 **5 passed** · 前端 **7 passed**",
):
    _write(
        repo,
        "README.md",
        "<!-- workflow:baseline:begin -->\n"
        f"> **基线（生成，禁手改）**：{numbers} · 记录于 2026-01-01\n"
        "<!-- workflow:baseline:end -->\n",
    )


def _baseline_repo(tmp_path):
    repo = _temp_repo(tmp_path)
    (repo / "docs").mkdir()
    _write_baseline_readme(repo)
    return repo


def _write_logs(repo, *, failed=False, e2e_status=None):
    logs = repo / "real_test" / "logs"
    logs.mkdir(parents=True)
    (logs / "engine-20260101-000000.log").write_text(
        "2 failed, 10 passed, 1 skipped in 3s\n" if failed else
        "10 passed, 1 skipped in 3s\n",
        encoding="utf-8",
    )
    (logs / "algo-20260101-000000.log").write_text(
        "5 passed in 1s\n", encoding="utf-8"
    )
    (logs / "frontend-20260101-000000.log").write_text(
        "ℹ pass 7\nℹ fail 0\n", encoding="utf-8"
    )
    if e2e_status:
        (logs / "e2e-20260101-000000.log").write_text(
            "结果：19/20 套件通过\n"
            f"E2E_STATUS={e2e_status}\n",
            encoding="utf-8",
        )
    return logs


def test_record_baseline_writes_json_and_readme(tmp_path):
    repo = _baseline_repo(tmp_path)
    logs = _write_logs(repo)
    data = record_baseline(repo, log_dir=logs)
    assert data["engine"]["passed"] == 10
    assert data["engine"]["skipped"] == 1
    assert data["algo"]["passed"] == 5
    assert data["frontend"]["passed"] == 7
    saved = json.loads(
        (repo / "workflow" / "baseline.json").read_text(encoding="utf-8")
    )
    assert saved["engine"]["passed"] == 10
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert "引擎 **10 passed / 1 skipped**" in readme
    assert "算法 **5 passed**" in readme


def test_record_baseline_refuses_failed_log(tmp_path):
    repo = _baseline_repo(tmp_path)
    logs = _write_logs(repo, failed=True)
    with pytest.raises(wc.WorkflowError, match="拒绝记录失败基线"):
        record_baseline(repo, log_dir=logs)


def test_record_baseline_includes_e2e(tmp_path):
    repo = _baseline_repo(tmp_path)
    _write_logs(repo, e2e_status="PASS")
    data = record_baseline(repo)
    assert data["e2e"] == {
        "passed": 19, "total": 20, "failed": 1, "status": "PASS",
        "source": "e2e-20260101-000000.log",
    }
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert "E2E **19/20**" in readme
    assert _run(repo)["C5"].message == ""


def test_record_baseline_refuses_failed_e2e(tmp_path):
    repo = _baseline_repo(tmp_path)
    logs = _write_logs(repo, e2e_status="FAIL")
    with pytest.raises(wc.WorkflowError, match="拒绝记录失败基线"):
        record_baseline(repo, log_dir=logs)


def test_c5_missing_baseline_is_warning(tmp_path):
    repo = _baseline_repo(tmp_path)
    c5 = _run(repo)["C5"]
    assert c5.ok and c5.severity == "warning"
    assert "未记录基线" in c5.summary


def test_c5_matches_baseline(tmp_path):
    repo = _baseline_repo(tmp_path)
    _write_logs(repo)
    record_baseline(repo)
    c5 = _run(repo)["C5"]
    assert c5.ok and c5.message == ""


def test_c5_reports_drift(tmp_path):
    repo = _baseline_repo(tmp_path)
    _write_logs(repo)
    record_baseline(repo)
    _write_baseline_readme(
        repo,
        numbers="引擎 **999 passed** · 算法 **5 passed** · 前端 **7 passed**",
    )
    c5 = _run(repo)["C5"]
    assert not c5.ok and "引擎" in c5.message


def test_c8_flags_missing_header(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/WUXING_示例报告_2026-01-01.md", "# 报告\n\n正文\n")
    c8 = _run(repo)["C8"]
    assert c8.ok and c8.severity == "warning"
    assert "WUXING_示例报告_2026-01-01.md" in c8.message
    assert "读者" in c8.message


def test_c8_accepts_header_and_type_fields(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/WUXING_示例报告_2026-01-01.md",
        "> **读者**：pi · **作用域**：示例\n"
        "> **环境**：Windows · **复现**：pytest · **数据**：见下\n\n"
        "# 报告\n",
    )
    assert _run(repo)["C8"].message == ""


def test_c8_flags_missing_type_field(tmp_path):
    repo = _temp_repo(tmp_path)
    (repo / "docs").mkdir()
    _write(
        repo,
        "docs/WUXING_示例设计_2026-01-01.md",
        "> **读者**：pi · **作用域**：x\n> **状态**：v1\n\n# 设计\n",
    )
    c8 = _run(repo)["C8"]
    assert "裁决" in c8.message


def test_c8_lint_baseline_exempts_existing(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/WUXING_旧报告_2026-01-01.md", "# 旧报告\n")
    _write(
        repo,
        "workflow/lint-baseline.txt",
        "docs/WUXING_旧报告_2026-01-01.md\n",
    )
    assert _run(repo)["C8"].message == ""


def test_c8_warns_stale_lint_baseline_entries(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(repo, "docs/README.md", "# docs\n")
    _write(repo, "workflow/lint-baseline.txt", "docs/missing.md\n")
    c8 = _run(repo)["C8"]
    assert c8.ok and "过期" in c8.message


def test_c9_flags_long_design(tmp_path):
    repo = _temp_repo(tmp_path)
    body = (
        "> **读者**：pi · **作用域**：x\n"
        "> **状态**：v1 · **裁决**：已裁决\n\n# 设计\n"
    )
    body += "\n".join("正文" for _ in range(310))
    _write(repo, "docs/WUXING_长设计_2026-01-01.md", body)
    c9 = _run(repo)["C9"]
    assert c9.ok and c9.severity == "warning"
    assert "长设计" in c9.message and "行" in c9.message


def test_c9_exempts_research_and_plans(tmp_path):
    repo = _temp_repo(tmp_path)
    long_body = "\n".join("正文" for _ in range(400))
    _write(
        repo,
        "docs/WUXING_示例调研_2026-01-01.md",
        "> **读者**：pi · **作用域**：x\n\n# 调研\n" + long_body,
    )
    _write(
        repo,
        "docs/plans/2026-01-01-x.md",
        "# 计划\n" + long_body,
    )
    assert _run(repo)["C9"].message == ""


def test_c9_flags_heading_skip_and_ignores_fences(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/WUXING_示例报告_2026-01-01.md",
        "# 报告\n\n### 跳级\n",
    )
    _write(
        repo,
        "docs/WUXING_代码报告_2026-01-01.md",
        "# 报告\n\n```\n### 代码\n```\n## 正常\n",
    )
    c9 = _run(repo)["C9"]
    assert "示例报告" in c9.message
    assert "代码报告" not in c9.message


def test_c10_flags_fuzzy_rule_reference(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/WUXING_示例报告_2026-01-01.md",
        "# 报告\n\n见 L1 的约定。\n",
    )
    c10 = _run(repo)["C10"]
    assert c10.ok and c10.severity == "warning"
    assert "模糊规则引用" in c10.message


def test_c10_accepts_full_rule_id_and_skips_code(tmp_path):
    repo = _temp_repo(tmp_path)
    _write(
        repo,
        "docs/WUXING_示例报告_2026-01-01.md",
        "# 报告\n\n见 L1-TDD-1。\n\n`见 L1`\n\n```\n见 L2\n```\n",
    )
    assert _run(repo)["C10"].message == ""


def test_write_lint_baseline_exempts_existing(tmp_path):
    repo = _temp_repo(tmp_path)
    (repo / "docs").mkdir()
    _write(repo, "docs/WUXING_旧报告_2026-01-01.md", "# 旧报告\n")
    offenders = write_lint_baseline(repo)
    assert "docs/WUXING_旧报告_2026-01-01.md" in offenders
    assert _run(repo)["C8"].message == ""
    _write(repo, "docs/WUXING_新报告_2026-01-02.md", "# 新报告\n")
    assert "新报告" in _run(repo)["C8"].message


def test_cli_json(capsys, monkeypatch):
    monkeypatch.setattr(wc, "_run_hygiene", lambda root: CLEAN_HYGIENE)
    assert main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["strict"] is False
    assert {item["check"] for item in payload["checks"]} == {
        "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10",
    }
    assert all("severity" in item for item in payload["checks"])


def test_cli_human(capsys, monkeypatch):
    monkeypatch.setattr(wc, "_run_hygiene", lambda root: CLEAN_HYGIENE)
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "[workflow_check] C1" in out
    assert "[workflow_check] OK" in out


def test_cli_strict_upgrades_warning(capsys, monkeypatch):
    monkeypatch.setattr(
        wc,
        "run_checks",
        lambda *args, **kwargs: [
            CheckResult("C3", True, "计划勾选", "超期", severity="warning")
        ],
    )
    assert main([]) == 0
    assert main(["--strict"]) == 1
    out = capsys.readouterr().out
    assert "--strict" in out


def test_github_ci_runs_workflow_check():
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "python -m scripts.workflow_check" in text


def test_ci_check_includes_workflow_gate():
    from scripts.ci_check import CHECKS

    assert any(
        "workflow_check" in " ".join(item[1]) for item in CHECKS
    ), "ci_check 未接入 workflow_check"
