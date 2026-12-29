"""W3.3 生命周期：状态文件生成 + 交接渲染。

用法：
  python -m scripts.workflow_state --write      # 生成 state.yaml / state.md / handover.md
  python -m scripts.workflow_state --events 5   # 交接保留最近 5 条事件（默认 3）
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import re
import subprocess

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE_PATH = "workflow/state.yaml"
STATE_DOC = "docs/state.md"
HANDOVER_DOC = "docs/handover.md"
BASELINE_PATH = "workflow/baseline.json"
PLANS_DIR = "docs/plans"
DESIGN_DOC = "docs/WUXING_工作流系统设计_v0.1.md"
SESSIONS_DIR = "docs/archive/sessions"
DEFAULT_EVENTS = 3
PLAN_STALE_DAYS = 14

UNCHECKED_RE = re.compile(r"^\s*[-*]\s+\[ \]", re.MULTILINE)
CHECKED_RE = re.compile(r"^\s*[-*]\s+\[[xX]\]", re.MULTILINE)
PLAN_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
LEFTOVER_RE = re.compile(r"遗留(?:项|任务|问题)?\s*[:：]")
EVENT_TITLE_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
EVENT_SUMMARY_RE = re.compile(r"^>\s*\*\*摘要\*\*[：:]\s*(.+)$", re.MULTILINE)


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
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": run("rev-parse", "--short", "HEAD"),
    }


def _plan_date(name: str) -> datetime.date | None:
    match = PLAN_DATE_RE.match(name)
    if not match:
        return None
    try:
        return datetime.date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _has_leftover(text: str) -> bool:
    """与 workflow_check C3 同口径：遗留节/行 = 收口。"""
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


def scan_open_plans(
    repo_root: pathlib.Path, today: datetime.date | None = None
) -> list[dict]:
    plans_dir = repo_root / PLANS_DIR
    if not plans_dir.is_dir():
        return []
    today = today or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).date()
    rows = []
    for path in sorted(plans_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        unchecked = len(UNCHECKED_RE.findall(text))
        if not unchecked or _has_leftover(text):
            continue
        checked = len(CHECKED_RE.findall(text))
        plan_date = _plan_date(path.name)
        age = (today - plan_date).days if plan_date else None
        rows.append({
            "file": path.relative_to(repo_root).as_posix(),
            "done": checked,
            "total": checked + unchecked,
            "unchecked": unchecked,
            "age_days": age,
            "stale": age is None or age > PLAN_STALE_DAYS,
        })
    rows.sort(
        key=lambda row: (
            row["age_days"] is None,
            -(row["age_days"] or 0),
            row["file"],
        )
    )
    return rows


def scan_open_oq(repo_root: pathlib.Path) -> list[dict]:
    path = repo_root / DESIGN_DOC
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| OQ-"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        status = cells[3]
        if "待" not in status:
            continue
        rows.append({
            "id": cells[0],
            "question": cells[1],
            "status": status,
        })
    return rows


def _load_manual(repo_root: pathlib.Path) -> dict:
    path = repo_root / STATE_PATH
    if not path.is_file():
        return {"next_actions": [], "blocked": [], "measured": None}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    measured = data.get("measured")
    return {
        "next_actions": [str(item) for item in data.get("next_actions", [])],
        "blocked": [str(item) for item in data.get("blocked", [])],
        "measured": measured if isinstance(measured, dict) else None,
    }


def _load_baseline(repo_root: pathlib.Path) -> dict:
    path = repo_root / BASELINE_PATH
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def build_state(
    repo_root: pathlib.Path = REPO_ROOT,
    *,
    today: datetime.date | None = None,
) -> dict:
    repo_root = pathlib.Path(repo_root)
    manual = _load_manual(repo_root)
    baseline = _load_baseline(repo_root)
    return {
        "updated_at": datetime.datetime.now(
            tz=datetime.timezone.utc
        ).isoformat(timespec="seconds"),
        **_git_meta(repo_root),
        "baseline": {
            key: baseline.get(key)
            for key in ("engine", "frontend", "algo", "e2e")
        },
        "measured": manual["measured"],
        "plans_open": scan_open_plans(repo_root, today),
        "oq_open": scan_open_oq(repo_root),
        "next_actions": manual["next_actions"],
        "blocked": manual["blocked"],
    }


def _baseline_text(item: dict | None) -> str:
    if not item:
        return "—"
    if item.get("total") and "skipped" not in item:
        return f"{item.get('passed', 0)}/{item['total']}"
    text = f"{item.get('passed', 0)} passed"
    if item.get("skipped"):
        text += f" / {item['skipped']} skipped"
    if item.get("failed"):
        text += f" / {item['failed']} failed"
    return text


def render_state_doc(state: dict) -> str:
    lines = [
        (
            "> **读者**：下一会话 agent + 项目用户 · **作用域**：当前态"
            "（基线/未收口/未决/首要动作） · **过期条件**：每次 `--write` 重生成；禁手改"
        ),
        "",
        "# WUXING 当前状态（生成）",
        "",
        (
            f"> 生成于 {state.get('updated_at', '?')} · 分支 "
            f"`{state.get('branch') or '?'}` · HEAD `{state.get('commit') or '?'}`"
        ),
        (
            "> 更新：`python -m scripts.workflow_state --write`；"
            "新会话事件写入 `docs/archive/sessions/`。"
        ),
        "",
        "## 基线",
        "",
    ]
    measured = state.get("measured") or {}
    if measured:
        lines += [
            "| 层 | 记录基线 | 当前实测 |",
            "|---|---|---|",
        ]
    else:
        lines += ["| 层 | 结果 |", "|---|---|"]
    labels = (
        ("engine", "引擎"), ("frontend", "前端"),
        ("algo", "算法"), ("e2e", "E2E"),
    )
    for key, label in labels:
        row = f"| {label} | {_baseline_text(state['baseline'].get(key))}"
        if measured:
            row += f" | {_baseline_text(measured.get(key))}"
        lines.append(row + " |")
    lines += ["", f"## 未收口计划（{len(state['plans_open'])}）", ""]
    if state["plans_open"]:
        lines += ["| 计划 | 勾选 | 年龄 |", "|---|---|---|"]
        for row in state["plans_open"]:
            age = (
                f"{row['age_days']} 天" if row["age_days"] is not None
                else "日期不可解析"
            )
            flag = "（超期）" if row["stale"] else ""
            rel = row["file"].removeprefix("docs/")
            lines.append(
                f"| [{row['file']}]({rel}) | "
                f"{row['done']}/{row['total']} | {age}{flag} |"
            )
    else:
        lines.append("无。")
    lines += ["", f"## 未决 OQ（{len(state['oq_open'])}）", ""]
    if state["oq_open"]:
        lines += ["| OQ | 问题 | 现状 |", "|---|---|---|"]
        for row in state["oq_open"]:
            lines.append(
                f"| {row['id']} | {row['question']} | {row['status']} |"
            )
    else:
        lines.append("无。")
    lines += ["", "## 首要动作", ""]
    if state["next_actions"]:
        lines += [
            f"{index}. {item}" for index, item in
            enumerate(state["next_actions"], 1)
        ]
    else:
        lines.append("无。")
    lines += ["", "## 阻塞", ""]
    if state["blocked"]:
        lines += [f"- {item}" for item in state["blocked"]]
    else:
        lines.append("无。")
    return "\n".join(lines) + "\n"


def recent_events(repo_root: pathlib.Path, limit: int) -> list[dict]:
    directory = repo_root / SESSIONS_DIR
    if not directory.is_dir():
        return []
    rows = []
    for path in sorted(directory.glob("*.md"), reverse=True)[:limit]:
        text = path.read_text(encoding="utf-8")
        title = EVENT_TITLE_RE.search(text)
        summary = EVENT_SUMMARY_RE.search(text)
        rows.append({
            "file": path.relative_to(repo_root).as_posix(),
            "title": title.group(1).strip() if title else path.stem,
            "summary": summary.group(1).strip() if summary else "",
        })
    return rows


def render_handover(state: dict, events: list[dict]) -> str:
    plans = len(state["plans_open"])
    stale = sum(1 for row in state["plans_open"] if row["stale"])
    lines = [
        (
            "> **读者**：下一会话 agent + 项目用户 · **作用域**：交接"
            "（当前态摘要 + 最近会话事件） · **过期条件**：每次 `--write` 重生成；禁手改"
        ),
        "",
        "# WUXING 交接（生成）",
        "",
        (
            f"> 生成于 {state.get('updated_at', '?')} · 当前态全文见 "
            "[state.md](state.md)；本文件只做交接摘要。"
        ),
        "",
        "## 当前态摘要",
        "",
        (
            f"- 记录基线：引擎 {_baseline_text(state['baseline'].get('engine'))} · "
            f"前端 {_baseline_text(state['baseline'].get('frontend'))} · "
            f"算法 {_baseline_text(state['baseline'].get('algo'))} · "
            f"E2E {_baseline_text(state['baseline'].get('e2e'))}"
        ),
        *(
            [
                (
                    f"- 当前实测：引擎 "
                    f"{_baseline_text(state['measured'].get('engine'))} · "
                    f"前端 {_baseline_text(state['measured'].get('frontend'))} · "
                    f"算法 {_baseline_text(state['measured'].get('algo'))} · "
                    f"E2E {_baseline_text(state['measured'].get('e2e'))}"
                )
            ]
            if state.get("measured")
            else []
        ),
        f"- 未收口计划：{plans}（超期 {stale}）",
        f"- 未决 OQ：{len(state['oq_open'])}",
        "- 首要动作：" + ("；".join(state["next_actions"]) or "无"),
        "- 阻塞：" + ("；".join(state["blocked"]) or "无"),
        "",
        f"## 最近 {len(events)} 条会话事件",
        "",
    ]
    if not events:
        lines.append("无。")
    for event in events:
        rel = event["file"].removeprefix("docs/")
        lines += [
            f"### [{event['title']}]({rel})",
            "",
            f"> {event['summary']}" if event["summary"] else "> （无摘要）",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def write_state(
    repo_root: pathlib.Path = REPO_ROOT,
    *,
    today: datetime.date | None = None,
    events: int = DEFAULT_EVENTS,
) -> dict:
    repo_root = pathlib.Path(repo_root)
    state = build_state(repo_root, today=today)
    path = repo_root / STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# WUXING 当前态（机器 SSOT）\n"
        "# 生成：python -m scripts.workflow_state --write\n"
        "# 仅 next_actions / blocked / measured 人工维护；其余字段由生成器覆盖。\n"
    )
    path.write_text(
        header + yaml.safe_dump(
            state, allow_unicode=True, sort_keys=False
        ),
        encoding="utf-8",
    )
    (repo_root / STATE_DOC).write_text(
        render_state_doc(state), encoding="utf-8"
    )
    (repo_root / HANDOVER_DOC).write_text(
        render_handover(state, recent_events(repo_root, events)),
        encoding="utf-8",
    )
    return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="W3.3 状态/交接生成")
    parser.add_argument("--write", action="store_true", help="生成 state/交接")
    parser.add_argument(
        "--events", type=int, default=DEFAULT_EVENTS,
        help="交接保留最近 K 条事件",
    )
    args = parser.parse_args(argv)
    if not args.write:
        parser.print_help()
        return 0
    state = write_state(events=max(0, args.events))
    print(
        "[workflow_state] 已生成："
        f"{STATE_PATH} / {STATE_DOC} / {HANDOVER_DOC}"
        f"（未收口计划 {len(state['plans_open'])} · "
        f"未决 OQ {len(state['oq_open'])}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
