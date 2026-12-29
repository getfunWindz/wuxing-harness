"""transcript 摘要原语（机械摘要 + 区间遮蔽；4B-3 LLM 影子摘要）。"""
from __future__ import annotations

import re

_LLM_SUMMARY_SYSTEM = (
    "你是上下文压缩器。只输出摘要正文，不要解释、不要 Markdown 围栏。"
)
_FENCE_RE = re.compile(r"```(?:[A-Za-z0-9_-]*)\s*\n?(.*?)```", re.DOTALL)


def _row_line(row: dict) -> str:
    """单行执行记录（LLM 摘要输入；只取预览，不展开大内容）。"""
    kind = str(row.get("kind") or "")
    if kind == "task":
        return f"任务：{str(row.get('text') or '')[:300]}"
    if kind == "phase":
        return f"阶段：{row.get('phase')}"
    if kind == "unit_start":
        return (f"单元开始：{row.get('unit_id')}/{row.get('domain')} "
                f"目标：{str(row.get('goal') or '')[:300]}")
    if kind == "assistant":
        return (f"助手 [{row.get('unit_id')} r{row.get('round')}]："
                f"{str(row.get('text') or '')[:600]}")
    if kind == "tool_result":
        err = str(row.get("error") or "")
        return (f"工具 [{row.get('tool')} {row.get('status')}]："
                f"{str(row.get('text') or '')[:400]}"
                + (f" 错误：{err[:200]}" if err else ""))
    if kind == "unit_end":
        arts = ", ".join(str(x) for x in (row.get("artifacts") or ()))
        ev = ", ".join(str(x) for x in (row.get("evidence") or ()))
        return (f"单元结束 [{row.get('unit_id')}/{row.get('domain')} "
                f"{row.get('status')}] 产物：{arts[:300]} 证据：{ev[:200]} "
                f"结论：{row.get('verdict') or ''} "
                f"失败：{row.get('failure_class') or ''} "
                f"错误：{str(row.get('error') or '')[:200]}")
    if kind == "plan":
        return (f"计划 [{row.get('plan_id')}]："
                f"{str(row.get('summary') or '')[:400]}")
    if kind == "summary":
        return ""  # 不摘要 summary 本身（避免摘要套摘要）
    return f"{kind}：{str(row.get('text') or '')[:200]}"


def build_llm_summary_messages(rows, seq_from: int, seq_to: int, *,
                               max_input_chars: int = 12000,
                               max_output_chars: int = 1200) -> list:
    """4B-3：构造 LLM 摘要请求（system + user；只含区间内记录）。"""
    lines = []
    for row in rows or ():
        try:
            seq = int(row.get("seq") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if not int(seq_from) <= seq <= int(seq_to):
            continue
        line = _row_line(row)
        if line:
            lines.append(line)
    body = "\n".join(lines) or "（无记录）"
    if max_input_chars > 0 and len(body) > max_input_chars:
        body = body[:max_input_chars] + "\n…（截断）"
    user = (
        f"请把以下执行记录压缩为不超过 {int(max_output_chars)} 字的中文摘要。"
        "保留：任务目标、关键决策、产物路径、错误/失败、未决事项、下一步；"
        "不要编造，不要输出解释。\n\n执行记录：\n" + body)
    return [{"role": "system", "content": _LLM_SUMMARY_SYSTEM},
            {"role": "user", "content": user}]


def parse_llm_summary(text, *, max_chars: int = 1200) -> str:
    """4B-3：解析 LLM 摘要（去围栏/空白；按上限截断；空 → ""）。"""
    s = str(text or "").strip()
    m = _FENCE_RE.search(s)
    if m:
        s = m.group(1).strip()
    s = s.strip().strip("`").strip()
    return s[:max_chars] if max_chars > 0 else ""


def _response_text(resp) -> str:
    if isinstance(resp, str):
        return resp
    text = getattr(resp, "text", None)
    if text is None and isinstance(resp, dict):
        text = resp.get("content") or resp.get("text") or ""
    return str(text or "")


def llm_summary_shadow(llm, rows, *, seq_from: int, seq_to: int,
                       trace=None, unit_id: str = "", domain_id: str = "",
                       mechanical_chars: int = 0, applied: bool = False,
                       max_input_chars: int = 12000,
                       max_output_chars: int = 1200) -> dict:
    """4B-3/最后一轮：生成 LLM 摘要（applied=False 影子；True 应用档）。

    直调 ``llm.chat``（不经 ReplyCache；fresh 单轮提示）——不写 provider
    前缀缓存。失败/空响应 → ``fallback=mechanical``，不抛出。
    """
    from wuxing.usage_tracker import UsageTracker

    ut = UsageTracker(llm)
    snap = ut.snapshot()
    used: list = []
    usage: dict = {}
    result = {"ok": False, "text": "", "usage": {},
              "calls": 0, "fallback": "mechanical", "applied": bool(applied)}
    error = ""
    try:
        messages = build_llm_summary_messages(
            rows, seq_from, seq_to, max_input_chars=max_input_chars,
            max_output_chars=max_output_chars)
        resp = llm.chat(messages)
        used = ut.since(snap)
        usage = UsageTracker.aggregate(used)
        text = parse_llm_summary(_response_text(resp),
                                 max_chars=max_output_chars)
        result.update({"ok": bool(text), "text": text, "usage": usage,
                       "calls": len(used)})
        if not text:
            result["fallback"] = "mechanical"
        else:
            result["fallback"] = ""
    except Exception as exc:  # 影子观测不得阻断任务
        used = ut.since(snap)
        usage = UsageTracker.aggregate(used)
        error = f"{type(exc).__name__}: {exc}"
        result.update({"error": error, "usage": usage, "calls": len(used),
                       "fallback": "mechanical"})
    if trace is not None:
        try:
            trace.log("transcript_llm_summary", unit_id, domain_id,
                      shadow=not applied, applied=bool(applied),
                      ok=bool(result["ok"]),
                      fallback=result.get("fallback") or None,
                      chars=len(result.get("text") or ""),
                      mechanical_chars=int(mechanical_chars or 0),
                      range=[int(seq_from), int(seq_to)],
                      calls=int(result.get("calls") or 0),
                      usage=usage, cache_bypass=True, error=error)
        except Exception:
            # trace 失败不阻断影子观测（观测不是生命线）
            pass
    return result


def summarize_rows(rows, seq_from: int, seq_to: int, *,
                   max_chars: int = 1200) -> str:
    """区间内机械摘要（确定性；不调用 LLM）。"""
    lines = []
    for row in rows:
        seq = int(row.get("seq") or 0)
        if seq < seq_from or seq > seq_to:
            continue
        kind = row.get("kind")
        if kind == "task":
            lines.append(f"任务：{row.get('text', '')}")
        elif kind == "plan":
            lines.append(f"计划：{row.get('summary') or row.get('plan_id') or ''}")
        elif kind == "unit_end":
            arts = ",".join(str(x) for x in (row.get("artifacts") or ()))
            lines.append(
                f"单元：{row.get('unit_id')}/{row.get('domain')}/"
                f"{row.get('status')} {arts}".rstrip())
    text = "\n".join(lines) or "(空区间)"
    return text[:max_chars]


def missing_seq_ranges(rows, lo: int, hi: int) -> list:
    """P3：区间 [lo, hi] 内缺失的 seq → 连续段列表 [[a, b], ...]。"""
    present = {int(r.get("seq") or 0) for r in (rows or ())}
    missing = [seq for seq in range(int(lo), int(hi) + 1)
               if seq not in present]
    out: list = []
    for seq in missing:
        if out and seq == out[-1][1] + 1:
            out[-1][1] = seq
        else:
            out.append([seq, seq])
    return out


def apply_summaries(rows, prefix=None) -> list:
    """按 summary 条目的 range 遮蔽旧条目；summary 条目本身保留。

    P3：prefix 感知——summary 只遮蔽同 `task_prefix` 的条目；交错 prefix
    不会互相误伤。`prefix=None` 为旧全局语义（但仍尊重 summary 自身 prefix）。
    """
    rows = list(rows or ())
    masked = set()
    for row in rows:
        if row.get("kind") != "summary":
            continue
        rng = row.get("range") or []
        if not isinstance(rng, (list, tuple)) or len(rng) != 2:
            continue
        try:
            lo, hi = int(rng[0]), int(rng[1])
        except (TypeError, ValueError):
            continue
        if lo > hi:
            continue
        s_prefix = row.get("task_prefix") or row.get("prefix")
        if (prefix is not None
                and (s_prefix is None or str(s_prefix) != str(prefix))):
            continue
        for item in rows:
            seq = int(item.get("seq") or 0)
            if not lo <= seq <= hi:
                continue
            # 任务身份/阶段/计划是结构头——摘要只遮蔽执行细节
            if item.get("kind") in ("task", "phase", "plan", "summary"):
                continue
            item_prefix = item.get("task_prefix") or item.get("prefix")
            if (s_prefix is not None and item_prefix is not None
                    and str(item_prefix) != str(s_prefix)):
                continue
            if (prefix is not None and item_prefix is not None
                    and str(item_prefix) != str(prefix)):
                continue
            masked.add(seq)
    return [row for row in rows if int(row.get("seq") or 0) not in masked]
