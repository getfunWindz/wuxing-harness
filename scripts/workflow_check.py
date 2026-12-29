"""工作流校验器（W3.1/W3.2）：C1 schema / C2 生成物对拍 / C3 计划勾选 /
C4 文档链接 / C6 task_types 自洽 / C7 卫生汇总。

用法：
  python -m scripts.workflow_check          # 人类摘要；错误 exit 1
  python -m scripts.workflow_check --strict # 警告升级为错误（收口自查）
  python -m scripts.workflow_check --json   # 机器消费
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import pathlib
import re
import subprocess
import sys
import urllib.parse

from scripts import repo_hygiene
from scripts.workflow_gen import (
    WorkflowError,
    check_rules_doc,
    load_rules_data,
    validate_rules,
    validate_task_types,
)

if hasattr(sys.stdout, "reconfigure"):  # Windows 控制台编码防御（同 repo_hygiene）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

PLAN_STALE_DAYS = 14
UNCHECKED_RE = re.compile(r"^\s*[-*]\s+\[ \]", re.MULTILINE)
PLAN_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
LEFTOVER_RE = re.compile(r"遗留(?:项|任务|问题)?\s*[:：]")

# C4 扫描面：根入口 + 公开覆盖源 + docs 根 + docs/plans（archive/ 明确豁免）。
LINK_SCAN_FILES = (
    "README.md", "AGENTS.md", "public/README.md", "public/AGENTS.md",
)
LINK_SCAN_DIRS = ("docs", "docs/plans")
FENCED_CODE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
MD_LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(\s*(<[^>\n]*>|[^)\n]*)\s*\)")
REF_LINK_RE = re.compile(r"^\s*\[[^\]\n]+\]:\s*(\S+)")
EXTERNAL_TARGET_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")

# C7 只汇总内容卫生；「未跟踪且未忽略」是 push 前状态，由 repo_hygiene 承担，
# 避免提交前任何新文件都让 workflow_check 失败。
HYGIENE_FAILURE_KEYS = frozenset({
    "污物模式", "密钥模式", "超大文件（>1MiB）", "忽略覆盖缺口",
})

BASELINE_PATH = "workflow/baseline.json"
BASELINE_BEGIN = "<!-- workflow:baseline:begin -->"
BASELINE_END = "<!-- workflow:baseline:end -->"
BASELINE_RE = re.compile(
    re.escape(BASELINE_BEGIN) + r"(.*?)" + re.escape(BASELINE_END),
    re.DOTALL,
)

LINT_BASELINE_PATH = "workflow/lint-baseline.txt"
DOC_HEADER_LINES = 15
DOC_LENGTH_LIMIT = 300
DOC_LENGTH_KINDS = frozenset({"设计", "报告"})
DOC_LENGTH_EXEMPT_NAMES = ("WUXING_工作流系统设计",)
REQUIRED_TYPE_FIELDS = {
    "设计": (("状态",), ("裁决",)),
    "调研": (("来源",), ("结论",)),
    "审查": (("范围",), ("方法",), ("发现",), ("复核",)),
    "计划": (("目标", "Goal"), ("验收",), ("证据",)),
    "报告": (("环境",), ("复现",), ("数据",)),
}
RULE_ID_RE = re.compile(r"L[0-3]-[A-Z0-9]+-\d+")
FUZZY_RULE_REF_RE = re.compile(
    r"(见|参见|按|依据|遵循|参照)\s*(L[0-3])(?![-\w])"
)


@dataclasses.dataclass(frozen=True)
class CheckResult:
    check: str
    ok: bool
    summary: str
    message: str = ""
    severity: str = "error"


def _check_c1(rules_path: pathlib.Path) -> tuple[CheckResult, dict | None]:
    try:
        data = load_rules_data(rules_path)
    except WorkflowError as exc:
        return CheckResult("C1", False, "rules.yaml schema", str(exc)), None
    errors = validate_rules(data)
    if errors:
        return (
            CheckResult("C1", False, "rules.yaml schema", "\n".join(errors)),
            data,
        )
    return CheckResult("C1", True, "rules.yaml schema"), data


def _check_c2(
    repo_root: pathlib.Path, data: dict | None, c1_ok: bool
) -> CheckResult:
    if data is None:
        return CheckResult("C2", False, "规则索引对拍", "C1 失败，跳过对拍")
    if not c1_ok:
        return CheckResult("C2", False, "规则索引对拍", "C1 失败，跳过对拍")
    target = repo_root / "workflow" / "RULES.md"
    if not target.exists():
        return CheckResult("C2", False, "规则索引对拍", "未找到 workflow/RULES.md")
    try:
        diff = check_rules_doc(target, data)
    except WorkflowError as exc:
        return CheckResult("C2", False, "规则索引对拍", str(exc))
    if diff:
        return CheckResult(
            "C2", False, "规则索引对拍", f"{target} 漂移：\n{diff}"
        )
    return CheckResult("C2", True, "规则索引对拍")


def _plan_date(name: str) -> datetime.date | None:
    match = PLAN_DATE_RE.match(name)
    if not match:
        return None
    try:
        return datetime.date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _has_leftover(text: str) -> bool:
    """「遗留」节/行 = 收口声明（允许仍有未勾选项）。"""
    for line in text.splitlines():
        if "遗留" not in line:
            continue
        stripped = line.lstrip()
        if stripped.startswith("#"):
            return True
        if LEFTOVER_RE.search(line):
            return True
        if stripped.startswith(("-", "*")):
            tail = stripped[1:].lstrip()
            if tail.startswith("遗留"):
                return True
    return False


def _check_c3(
    repo_root: pathlib.Path, today: datetime.date | None = None
) -> CheckResult:
    plans_dir = repo_root / "docs" / "plans"
    if not plans_dir.is_dir():
        return CheckResult(
            "C3", True, "计划勾选（无 docs/plans，跳过）", severity="warning"
        )
    today = today or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).date()
    plans = sorted(plans_dir.glob("*.md"))
    stale: list[tuple[str, int, int | None]] = []
    for path in plans:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            stale.append((path.name, -1, None))
            continue
        unchecked = len(UNCHECKED_RE.findall(text))
        if not unchecked or _has_leftover(text):
            continue
        plan_date = _plan_date(path.name)
        age = (today - plan_date).days if plan_date else None
        if age is None or age > PLAN_STALE_DAYS:
            stale.append((path.name, unchecked, age))

    if not stale:
        return CheckResult(
            "C3", True, f"计划勾选（{len(plans)} 个计划，无超期未收口）"
        )

    stale.sort(key=lambda item: (item[2] is None, -(item[2] or 0), item[0]))
    lines = []
    for name, unchecked, age in stale[:10]:
        count_text = f"未勾 {unchecked}" if unchecked >= 0 else "读取失败"
        age_text = f"{age} 天" if age is not None else "日期不可解析"
        lines.append(f"{name}（{count_text}，{age_text}）")
    if len(stale) > 10:
        lines.append(f"… 其余 {len(stale) - 10} 个")
    return CheckResult(
        "C3",
        True,
        f"计划勾选（{len(stale)} 个未收口且超 {PLAN_STALE_DAYS} 天）",
        "\n".join(lines),
        severity="warning",
    )


def _strip_fenced(text: str) -> str:
    """把围栏代码块替换为等量空行（保持行号不变）。

    按 CommonMark：闭合围栏必须同字符且不短于开启围栏；因此外层用 ````、
    内层含 ``` 的文档不会被提前闭合（计划/报告常见写法）。
    """
    lines = text.split("\n")
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in lines:
        match = FENCED_CODE_RE.match(line)
        if not fence_char:
            is_open = bool(match)
            if is_open and match.group(2)[0] == "`" and "`" in match.group(3):
                is_open = False  # 行内代码误判防御
            if is_open:
                fence_char = match.group(2)[0]
                fence_len = len(match.group(2))
                out.append("")
                continue
            out.append(line)
            continue
        closing = re.match(
            rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", line
        )
        if closing:
            fence_char = ""
            fence_len = 0
        out.append("")
    return "\n".join(out)


def _iter_links(path: pathlib.Path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    text = _strip_fenced(text)
    for line_no, line in enumerate(text.splitlines(), 1):
        line = INLINE_CODE_RE.sub(lambda match: " " * len(match.group(0)), line)
        for match in MD_LINK_RE.finditer(line):
            target = match.group(1).strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1].strip()
            yield line_no, target
        ref = REF_LINK_RE.match(line)
        if ref:
            yield line_no, ref.group(1).strip()


def _is_external_target(target: str) -> bool:
    return (
        not target
        or target.startswith("#")
        or EXTERNAL_TARGET_RE.match(target) is not None
    )


def _resolve_target(
    source: pathlib.Path, target: str, repo_root: pathlib.Path
) -> pathlib.Path | None:
    raw = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not raw:
        return None
    raw = urllib.parse.unquote(raw)
    if raw.startswith("/"):
        return repo_root / raw.lstrip("/")
    return source.parent / raw


def _doc_files(repo_root: pathlib.Path) -> list[pathlib.Path]:
    files = [
        repo_root / name
        for name in LINK_SCAN_FILES
        if (repo_root / name).is_file()
    ]
    for dirname in LINK_SCAN_DIRS:
        directory = repo_root / dirname
        if directory.is_dir():
            files.extend(
                sorted(
                    path for path in directory.glob("*.md") if path.is_file()
                )
            )
    return list(dict.fromkeys(files))


def _check_c4(repo_root: pathlib.Path) -> CheckResult:
    files = _doc_files(repo_root)
    if not files:
        return CheckResult(
            "C4", True, "文档链接（无现役文档，跳过）", severity="warning"
        )
    findings: list[str] = []
    for path in files:
        for line_no, target in _iter_links(path):
            if _is_external_target(target):
                continue
            resolved = _resolve_target(path, target, repo_root)
            if resolved is None or resolved.exists():
                continue
            try:
                rel = path.relative_to(repo_root).as_posix()
            except ValueError:
                rel = str(path)
            findings.append(f"{rel}:{line_no}: 链接目标不存在：{target}")
    if findings:
        shown = findings[:20]
        if len(findings) > 20:
            shown.append(f"… 其余 {len(findings) - 20} 条")
        return CheckResult("C4", False, "文档链接", "\n".join(shown))
    return CheckResult("C4", True, f"文档链接（{len(files)} 个文件）")


def _parse_pytest_log(text: str) -> dict:
    def count(pattern: str) -> int:
        match = re.search(pattern, text)
        return int(match.group(1)) if match else 0

    return {
        "passed": count(r"(\d+) passed"),
        "skipped": count(r"(\d+) skipped"),
        "failed": count(r"(\d+) failed"),
    }


def _parse_frontend_log(text: str) -> dict:
    def count(pattern: str) -> int:
        match = re.search(pattern, text)
        return int(match.group(1)) if match else 0

    return {
        "passed": count(r"ℹ\s*pass\s+(\d+)") or count(r"pass (\d+)"),
        "failed": count(r"ℹ\s*fail\s+(\d+)") or count(r"fail (\d+)"),
    }


def _parse_e2e_log(text: str) -> dict | None:
    match = re.search(r"结果：(\d+)/(\d+) 套件通过", text)
    if not match:
        return None
    passed, total = int(match.group(1)), int(match.group(2))
    status = re.search(r"E2E_STATUS=(PASS|FAIL)", text)
    return {
        "passed": passed,
        "total": total,
        "failed": total - passed,
        "status": status.group(1) if status else None,
    }


def _git_meta(repo_root: pathlib.Path) -> dict:
    def run(*args: str) -> str | None:
        try:
            proc = subprocess.run(
                ["git", *args], cwd=str(repo_root), check=True,
                capture_output=True, text=True,
            )
            return proc.stdout.strip() or None
        except (OSError, subprocess.CalledProcessError):
            return None

    return {
        "commit": run("rev-parse", "--short", "HEAD"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
    }


def _render_readme_baseline(data: dict) -> str:
    parts = []
    for kind, label in (
        ("engine", "引擎"), ("algo", "算法"), ("frontend", "前端")
    ):
        item = data.get(kind)
        if not item:
            continue
        text = f"{item['passed']} passed"
        if item.get("skipped"):
            text += f" / {item['skipped']} skipped"
        if item.get("failed"):
            text += f" / {item['failed']} failed"
        parts.append(f"{label} **{text}**")
    if data.get("e2e"):
        item = data["e2e"]
        parts.append(f"E2E **{item['passed']}/{item['total']}**")
    date = str(data.get("recorded_at", ""))[:10]
    line = (
        "> **基线（生成，禁手改）**："
        + " · ".join(parts)
        + f" · 记录于 {date}"
    )
    return f"{BASELINE_BEGIN}\n{line}\n{BASELINE_END}"


def record_baseline(
    repo_root: pathlib.Path = REPO_ROOT,
    *,
    log_dir: pathlib.Path | None = None,
) -> dict:
    """从 real_test/logs 最近日志记录基线并回写 README。"""
    repo_root = pathlib.Path(repo_root)
    log_dir = log_dir or (repo_root / "real_test" / "logs")
    data: dict = {
        "version": 1,
        "recorded_at": datetime.datetime.now(
            tz=datetime.timezone.utc
        ).isoformat(timespec="seconds"),
        **_git_meta(repo_root),
    }
    failures: list[str] = []
    for kind, parser in (
        ("engine", _parse_pytest_log),
        ("algo", _parse_pytest_log),
        ("frontend", _parse_frontend_log),
        ("e2e", _parse_e2e_log),
    ):
        files = sorted(log_dir.glob(f"{kind}-*.log"))
        if not files:
            if kind == "e2e":
                data[kind] = None
                continue
            raise WorkflowError(
                f"缺少 {kind} 日志（先运行 python -m scripts.ci_check）"
            )
        path = files[-1]
        parsed = parser(path.read_text(encoding="utf-8", errors="replace"))
        if parsed is None:
            if kind == "e2e":
                data[kind] = None
                continue
            raise WorkflowError(f"{path.name} 无法解析")
        parsed["source"] = path.name
        data[kind] = parsed
        if kind == "e2e":
            bad = (
                parsed.get("status") == "FAIL"
                or parsed.get("total", 0) == 0
                or (
                    parsed.get("status") is None
                    and parsed.get("failed", 0) > 0
                )
            )
        else:
            bad = (
                parsed.get("failed", 0) or parsed.get("passed", 0) == 0
            )
        if bad:
            failures.append(kind)
    if failures:
        raise WorkflowError(f"拒绝记录失败基线：{failures}")

    baseline = repo_root / BASELINE_PATH
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    readme = repo_root / "README.md"
    text = readme.read_text(encoding="utf-8")
    if not BASELINE_RE.search(text):
        raise WorkflowError(
            "README.md 缺少基线锚点（workflow:baseline:begin/end）"
        )
    readme.write_text(
        BASELINE_RE.sub(_render_readme_baseline(data), text, count=1),
        encoding="utf-8",
    )
    return data


def _has_private_docs(repo_root: pathlib.Path) -> bool:
    """私有主仓 docs/ 有非 examples 文档；公开树只有 docs/examples（视为无 docs）。"""
    docs_dir = repo_root / "docs"
    if not docs_dir.is_dir():
        return False
    try:
        entries = list(docs_dir.iterdir())
    except OSError:
        return False
    # 公开树只有 docs/examples；空 docs/（测试夹具）仍按私有树处理
    return not (entries and all(p.name == "examples" for p in entries))


def _check_c5(repo_root: pathlib.Path) -> CheckResult:
    if not _has_private_docs(repo_root):
        return CheckResult(
            "C5", True, "基线对拍（公开树无 docs/，跳过）", severity="warning"
        )
    baseline_path = repo_root / BASELINE_PATH
    readme = repo_root / "README.md"
    if not baseline_path.is_file():
        return CheckResult(
            "C5", True, "基线对拍（未记录基线，运行 --record-baseline）",
            severity="warning",
        )
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult(
            "C5", False, "基线对拍", f"baseline.json 解析失败：{exc}"
        )
    try:
        text = readme.read_text(encoding="utf-8")
    except OSError as exc:
        return CheckResult(
            "C5", False, "基线对拍", f"无法读取 README.md：{exc}"
        )
    block = BASELINE_RE.search(text)
    if not block:
        return CheckResult("C5", False, "基线对拍", "README.md 缺少基线锚点")
    findings: list[str] = []
    for kind, label in (
        ("engine", "引擎"), ("algo", "算法"), ("frontend", "前端")
    ):
        item = data.get(kind)
        if not item:
            continue
        expected = f"{item['passed']} passed"
        if item.get("skipped"):
            expected += f" / {item['skipped']} skipped"
        if item.get("failed"):
            expected += f" / {item['failed']} failed"
        match = re.search(
            re.escape(label) + r" \*\*([^*]+)\*\*", block.group(1)
        )
        if not match:
            findings.append(f"README 基线块缺少 {label}")
        elif match.group(1).strip() != expected:
            findings.append(
                f"{label} 漂移：README「{match.group(1)}」"
                f"vs baseline「{expected}」"
            )
    if data.get("e2e"):
        item = data["e2e"]
        expected = f"{item['passed']}/{item['total']}"
        match = re.search(r"E2E \*\*([^*]+)\*\*", block.group(1))
        if not match:
            findings.append("README 基线块缺少 E2E")
        elif match.group(1).strip() != expected:
            findings.append(
                f"E2E 漂移：README「{match.group(1)}」"
                f"vs baseline「{expected}」"
            )
    if findings:
        return CheckResult("C5", False, "基线对拍", "\n".join(findings))
    return CheckResult("C5", True, "基线对拍")


def _check_c6(data: dict | None) -> CheckResult:
    if data is None:
        return CheckResult("C6", False, "task_types 自洽", "YAML 解析失败，跳过 C6")
    errors = validate_task_types(
        data.get("task_types") if isinstance(data, dict) else None
    )
    return CheckResult("C6", not errors, "task_types 自洽", "\n".join(errors))


def _run_hygiene(repo_root: pathlib.Path) -> dict:
    return repo_hygiene.run_checks(repo_root)


def _check_c7(
    repo_root: pathlib.Path, hygiene_report: dict | None = None
) -> CheckResult:
    try:
        report = (
            hygiene_report
            if hygiene_report is not None
            else _run_hygiene(repo_root)
        )
    except Exception as exc:  # 环境缺陷必须可见（如非 git 仓库）
        return CheckResult(
            "C7", False, "卫生检查", f"无法运行 repo_hygiene：{exc}"
        )
    failures = [
        (name, items)
        for name, items in report.get("failures", [])
        if name in HYGIENE_FAILURE_KEYS
    ]
    warnings = report.get("warnings", [])
    if failures:
        lines: list[str] = []
        for name, items in failures:
            lines.append(f"{name}：{len(items)} 项")
            lines.extend(f"  - {item}" for item in items[:5])
            if len(items) > 5:
                lines.append(f"  … 其余 {len(items) - 5} 项")
        return CheckResult("C7", False, "卫生检查", "\n".join(lines))
    if warnings:
        total = sum(len(items) for _, items in warnings)
        names = "、".join(name for name, _ in warnings)
        return CheckResult(
            "C7",
            True,
            f"卫生检查（告警 {len(warnings)} 类 / {total} 项：{names}）",
            severity="warning",
        )
    return CheckResult("C7", True, "卫生检查")


def _doc_kind(path: pathlib.Path) -> str:
    name = path.name
    if path.parent.name == "plans":
        return "计划"
    if "交接" in name:
        return "交接"
    if any(key in name for key in ("调研", "深挖", "研究")):
        return "调研"
    if any(key in name for key in ("审查", "评审", "评估", "审计")):
        return "审查"
    if "设计" in name:
        return "设计"
    if any(key in name for key in ("报告", "真跑", "标定", "复验")):
        return "报告"
    return "未分类"


def _lint_docs(repo_root: pathlib.Path) -> list[pathlib.Path]:
    files = [
        repo_root / name
        for name in ("README.md", "AGENTS.md")
        if (repo_root / name).is_file()
    ]
    docs = repo_root / "docs"
    if docs.is_dir():
        files.extend(
            sorted(path for path in docs.glob("*.md") if path.is_file())
        )
        plans = docs / "plans"
        if plans.is_dir():
            files.extend(
                sorted(path for path in plans.glob("*.md") if path.is_file())
            )
    return files


def _load_lint_baseline(repo_root: pathlib.Path) -> set[str]:
    path = repo_root / LINT_BASELINE_PATH
    if not path.is_file():
        return set()
    entries = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            entries.add(entry)
    return entries


def _header_findings(path: pathlib.Path) -> list[str]:
    kind = _doc_kind(path)
    if kind == "交接":
        return []
    text = path.read_text(encoding="utf-8")
    head = "\n".join(text.splitlines()[:DOC_HEADER_LINES])
    missing = []
    if not re.search(r"^>.*\*\*读者\*\*", head, re.MULTILINE):
        missing.append("读者")
    if not re.search(r"^>.*\*\*作用域\*\*", head, re.MULTILINE):
        missing.append("作用域")
    if kind in REQUIRED_TYPE_FIELDS:
        for aliases in REQUIRED_TYPE_FIELDS[kind]:
            if not any(alias in text for alias in aliases):
                missing.append(aliases[0])
    return [f"缺少头字段：{'、'.join(missing)}"] if missing else []


def _check_c8(repo_root: pathlib.Path) -> CheckResult:
    if not _has_private_docs(repo_root):
        return CheckResult(
            "C8", True, "文档头字段（公开树无 docs/，跳过）",
            severity="warning",
        )
    files = _lint_docs(repo_root)
    baseline = _load_lint_baseline(repo_root)
    findings = []
    for path in files:
        rel = path.relative_to(repo_root).as_posix()
        if rel in baseline:
            continue
        for finding in _header_findings(path):
            findings.append(f"{rel}: {finding}")
    existing = {path.relative_to(repo_root).as_posix() for path in files}
    stale = sorted(entry for entry in baseline if entry not in existing)
    messages = findings[:20]
    if len(findings) > 20:
        messages.append(f"… 其余 {len(findings) - 20} 条")
    if stale:
        messages.append(
            f"lint-baseline 过期条目 {len(stale)} 个："
            + "、".join(stale[:5])
        )
    if messages:
        return CheckResult(
            "C8", True, "文档头字段", "\n".join(messages),
            severity="warning",
        )
    return CheckResult("C8", True, f"文档头字段（{len(files)} 个文件）")


def _length_findings(path: pathlib.Path, text: str) -> list[str]:
    kind = _doc_kind(path)
    if kind not in DOC_LENGTH_KINDS:
        return []
    if any(name in path.name for name in DOC_LENGTH_EXEMPT_NAMES):
        return []
    count = len(text.splitlines())
    return (
        [f"{count} 行 > {DOC_LENGTH_LIMIT}"]
        if count > DOC_LENGTH_LIMIT else []
    )


def _heading_findings(path: pathlib.Path, text: str) -> list[str]:
    findings = []
    previous = None
    for line_no, line in enumerate(_strip_fenced(text).splitlines(), 1):
        match = re.match(r"^(#{1,6})\s", line)
        if not match:
            continue
        level = len(match.group(1))
        if previous is not None and level > previous + 1:
            findings.append(f"{line_no}: 标题层级 H{previous} → H{level}")
        previous = level
    return findings


def _c9_findings(path: pathlib.Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return _length_findings(path, text) + _heading_findings(path, text)


def _check_c9(repo_root: pathlib.Path) -> CheckResult:
    if not _has_private_docs(repo_root):
        return CheckResult(
            "C9", True, "篇幅与标题层级（公开树无 docs/，跳过）",
            severity="warning",
        )
    files = _lint_docs(repo_root)
    baseline = _load_lint_baseline(repo_root)
    findings = []
    for path in files:
        rel = path.relative_to(repo_root).as_posix()
        if rel in baseline:
            continue
        for finding in _c9_findings(path):
            findings.append(f"{rel}:{finding}")
    if findings:
        shown = findings[:20]
        if len(findings) > 20:
            shown.append(f"… 其余 {len(findings) - 20} 条")
        return CheckResult(
            "C9", True, "篇幅与标题层级", "\n".join(shown),
            severity="warning",
        )
    return CheckResult(
        "C9", True, f"篇幅与标题层级（{len(files)} 个文件）"
    )


def _c10_findings(path: pathlib.Path) -> list[str]:
    text = _strip_fenced(path.read_text(encoding="utf-8"))
    findings = []
    for line_no, line in enumerate(text.splitlines(), 1):
        line = INLINE_CODE_RE.sub("", line)
        if FUZZY_RULE_REF_RE.search(line) and not RULE_ID_RE.search(line):
            findings.append(
                f"{line_no}: 模糊规则引用「{line.strip()[:60]}」"
                "——改为完整 ID（如 L1-TDD-1）"
            )
    return findings


def _check_c10(repo_root: pathlib.Path) -> CheckResult:
    if not _has_private_docs(repo_root):
        return CheckResult(
            "C10", True, "引用语法（公开树无 docs/，跳过）",
            severity="warning",
        )
    files = _lint_docs(repo_root)
    baseline = _load_lint_baseline(repo_root)
    findings = []
    for path in files:
        rel = path.relative_to(repo_root).as_posix()
        if rel in baseline:
            continue
        for finding in _c10_findings(path):
            findings.append(f"{rel}:{finding}")
    if findings:
        shown = findings[:20]
        if len(findings) > 20:
            shown.append(f"… 其余 {len(findings) - 20} 条")
        return CheckResult(
            "C10", True, "引用语法", "\n".join(shown),
            severity="warning",
        )
    return CheckResult("C10", True, f"引用语法（{len(files)} 个文件）")


def write_lint_baseline(
    repo_root: pathlib.Path = REPO_ROOT,
) -> set[str]:
    """生成 workflow/lint-baseline.txt（存量 C8/C9/C10 豁免）。"""
    repo_root = pathlib.Path(repo_root)
    offenders: set[str] = set()
    for path in _lint_docs(repo_root):
        if (
            _header_findings(path)
            or _c9_findings(path)
            or _c10_findings(path)
        ):
            offenders.add(path.relative_to(repo_root).as_posix())
    path = repo_root / LINT_BASELINE_PATH
    lines = [
        "# 存量文档 lint 豁免（C8/C9/C10）——登记即豁免；新文件不豁免。",
        "# 生成：python -m scripts.workflow_check --write-lint-baseline",
        f"# 条目：{len(offenders)}",
        *sorted(offenders),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return offenders


def run_checks(
    repo_root: pathlib.Path = REPO_ROOT,
    *,
    today: datetime.date | None = None,
    hygiene_report: dict | None = None,
) -> list[CheckResult]:
    """运行 C1/C2/C3/C4/C5/C6/C7/C8/C9/C10；返回逐项结果（不抛异常）。

    today / hygiene_report 仅供测试注入（默认真实日期 / 真实 repo_hygiene）。
    """
    repo_root = pathlib.Path(repo_root)
    c1, data = _check_c1(repo_root / "workflow" / "rules.yaml")
    return [
        c1,
        _check_c2(repo_root, data, c1.ok),
        _check_c3(repo_root, today=today),
        _check_c4(repo_root),
        _check_c5(repo_root),
        _check_c6(data),
        _check_c7(repo_root, hygiene_report=hygiene_report),
        _check_c8(repo_root),
        _check_c9(repo_root),
        _check_c10(repo_root),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="工作流校验 C1-C10"
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument(
        "--strict", action="store_true", help="警告升级为错误（收口自查）"
    )
    parser.add_argument(
        "--record-baseline", action="store_true",
        help="从 real_test/logs 记录基线并回写 README",
    )
    parser.add_argument(
        "--write-lint-baseline", action="store_true",
        help="生成 workflow/lint-baseline.txt（存量 C8/C9/C10 豁免）",
    )
    args = parser.parse_args(argv)

    if args.write_lint_baseline:
        offenders = write_lint_baseline()
        print(
            f"[workflow_check] 已写入 {LINT_BASELINE_PATH}："
            f"{len(offenders)} 个存量文件"
        )
        return 0

    if args.record_baseline:
        try:
            data = record_baseline()
        except WorkflowError as exc:
            print(f"[workflow_check] 记录基线失败：{exc}")
            return 1
        print(
            "[workflow_check] 基线已记录："
            f"引擎 {data['engine']['passed']} / "
            f"算法 {data['algo']['passed']} / "
            f"前端 {data['frontend']['passed']}"
        )
        return 0

    results = run_checks()
    errors = [result for result in results if not result.ok]
    warnings = [
        result
        for result in results
        if result.ok and result.severity == "warning"
    ]
    ok = not errors and not (args.strict and warnings)

    if args.json:
        print(json.dumps(
            {
                "ok": ok,
                "strict": args.strict,
                "checks": [
                    dataclasses.asdict(result) for result in results
                ],
            },
            ensure_ascii=False,
            indent=2,
        ))
        return 0 if ok else 1

    for result in results:
        if not result.ok:
            status = "FAIL"
        elif result.severity == "warning":
            status = "WARN"
        else:
            status = "OK"
        print(f"[workflow_check] {result.check} {result.summary} ... {status}")
        if result.message and (not result.ok or result.severity == "warning"):
            for line in result.message.splitlines():
                print(f"  {line}")
    if errors:
        print(f"[workflow_check] FAILED（错误 {len(errors)} 项）")
    elif args.strict and warnings:
        print(f"[workflow_check] FAILED（--strict：警告 {len(warnings)} 项）")
    elif warnings:
        print(f"[workflow_check] OK（警告 {len(warnings)} 项）")
    else:
        print("[workflow_check] OK")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
