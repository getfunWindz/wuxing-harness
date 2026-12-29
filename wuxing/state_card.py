"""从 transcript 派生的任务状态卡（确定性、无 LLM；设计 v0.2 §3.3）。"""
from __future__ import annotations

from wuxing.context_preview import estimate_tokens

_MAX_UNITS = 8
_MAX_FILES = 10


def _one_line(text, limit: int = 200) -> str:
    return " ".join(str(text or "").split())[:limit]


def _artifact_paths(rows) -> list:
    out: list = []
    for row in rows:
        if row.get("kind") != "unit_end":
            continue
        for path in (row.get("artifacts") or ()):
            path = str(path or "")
            if path and path not in out:
                out.append(path)
    return out


def _current_unit(rows) -> str:
    for idx in range(len(rows) - 1, -1, -1):
        row = rows[idx]
        if row.get("kind") != "unit_start":
            continue
        unit_id = str(row.get("unit_id") or "")
        ended = any(
            x.get("kind") == "unit_end"
            and str(x.get("unit_id") or "") == unit_id
            for x in rows[idx + 1:])
        return "" if ended else unit_id
    return ""


def _pending_units(rows) -> list:
    pending: dict = {}
    for row in rows:
        if row.get("kind") != "unit_end":
            continue
        unit_id = str(row.get("unit_id") or "")
        if row.get("status") == "ok":
            pending.pop(unit_id, None)
        else:
            pending[unit_id] = row
    return list(pending.values())


def _render(rows, *, done_limit: int, file_limit: int) -> str:
    task = next((r for r in reversed(rows) if r.get("kind") == "task"), {})
    phase = next((r for r in reversed(rows) if r.get("kind") == "phase"), {})
    plan = next((r for r in reversed(rows) if r.get("kind") == "plan"), {})
    ends = [r for r in rows if r.get("kind") == "unit_end"]
    done = ends[-done_limit:] if done_limit > 0 else []
    pending = _pending_units(rows)
    current = _current_unit(rows)
    files = _artifact_paths(rows)[-file_limit:] if file_limit > 0 else []

    lines = [
        "[任务状态]",
        f"目标：{_one_line(task.get('text'), 300)}",
        f"阶段：{phase.get('phase') or '-'}",
        f"计划：{_one_line(plan.get('summary'), 400) or '-'}",
        "已完成：",
    ]
    if done:
        for row in done:
            arts = ",".join(str(x) for x in (row.get("artifacts") or [])[:2])
            lines.append(f"- {row.get('unit_id')}/{row.get('domain')}/"
                         f"{row.get('status')} {arts}".rstrip())
    else:
        lines.append("- 无")
    lines.append(f"当前：{current or '-'}")
    if pending:
        row = pending[-1]
        detail = _one_line(row.get("error"), 160)
        lines.append(
            f"未决：{row.get('unit_id')} "
            f"{row.get('failure_class') or ''} {detail}".rstrip())
    else:
        lines.append("未决：无")
    lines.append("改动文件：" + ("、".join(files) or "无"))
    lines.append("下一步：" + ("继续当前单元" if current else
                              "检查未决单元" if pending else "收口"))
    return "\n".join(lines)


def build_state_card(rows, *, max_tokens: int = 1500) -> str:
    """transcript rows → 确定性状态卡；超预算按固定顺序裁剪。"""
    rows = list(rows or ())
    if not rows:
        return ""
    from wuxing.transcript_summary import apply_summaries
    rows = apply_summaries(rows)
    done_limit, file_limit = _MAX_UNITS, _MAX_FILES
    text = _render(rows, done_limit=done_limit, file_limit=file_limit)
    while estimate_tokens(text) > max_tokens and done_limit > 1:
        done_limit -= 1
        text = _render(rows, done_limit=done_limit, file_limit=file_limit)
    while estimate_tokens(text) > max_tokens and file_limit > 0:
        file_limit -= 1
        text = _render(rows, done_limit=done_limit, file_limit=file_limit)
    while estimate_tokens(text) > max_tokens and len(text) > 20:
        text = text[:-20]
    return text
