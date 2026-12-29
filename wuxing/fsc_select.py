"""B2（2026-11-22）：L1 折叠区间补充选择与渲染。

只补 `seq < checkpoint_start` 的折叠区间；T1 已给的连续区间不能再注入。
单条上限 4000 字符、总预算默认 8000；只产出 `role="user"` 的参考块。
"""
from __future__ import annotations

import dataclasses

from wuxing import relevance as _rel

_SINGLE_MAX_CHARS = 4000          # 旧档默认（保持既有契约）
_SCORED_SINGLE_CHARS = 2000       # 打分档默认
_DEFAULT_TOTAL_CHARS = 8000


@dataclasses.dataclass(frozen=True)
class Supplement:
    source: str
    session_id: str
    seq_start: int
    seq_end: int
    unit_ids: tuple
    text: str
    priority: int = 0
    score: float = 0.0
    parts: dict = dataclasses.field(default_factory=dict)
    mode: str = "raw"


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _ranges(rows, ranges):
    by_seq = {int(row["seq"]): row for row in rows or ()
              if row.get("kind") == "message"}
    out = []
    for lo, hi in ranges:
        out.extend(by_seq[seq] for seq in range(int(lo), int(hi) + 1)
                   if seq in by_seq)
    return out


def _range_of(ref):
    value = _field(ref, "own_range")
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        return int(value[0]), int(value[1])
    except (TypeError, ValueError):
        # 损坏 range 视为无候选（补充是辅助层，不阻断）
        return None


def _range_text(rows, lo, hi):
    return "\n".join(str((row.get("message") or {}).get("content", ""))
                     for row in _ranges(rows, [(lo, hi)]))


def _select_scored(rows, candidates, *, ancestors, domain, max_chars,
                   query_text, current_deliverables, round_now,
                   ancestor_hops, dup_text, weights, min_score,
                   single_chars, budget_ratio, dup_threshold, task_fp,
                   dropped_out=None):
    """打分档选择（2026-12-05）：结构信号优先，预算 + 祖先保底。"""
    texts = [(ref, lo, hi, _range_text(rows, lo, hi))
             for _p, (lo, hi), ref in candidates]
    if not texts:
        return []
    idf_w = _rel.idf([t for _r, _l, _h, t in texts])
    q = _rel.tokens(query_text)
    cur_paths = ({str(p) for p in (current_deliverables or ())}
                 | _rel.paths(query_text))
    dup_sh = _rel.shingles(dup_text) if dup_text else frozenset()
    ancestor_ids = {str(_field(ref, "unit_id", ""))
                    for ref in (ancestors or ())}
    folded_chars = sum(len(t) for _r, _l, _h, t in texts)
    items = []
    for ref, lo, hi, text in texts:
        uid = str(_field(ref, "unit_id", "") or "")
        hops = int((ancestor_hops or {}).get(uid, 0) or 0)
        anc = (1.0 if (uid in ancestor_ids or hops == 1)
               else 0.6 if hops == 2 else 0.3 if hops >= 3 else 0.0)
        ref_fp = str(_field(ref, "task_fp", "") or "")
        parts = {
            "lex": _rel.weighted_jaccard(q, _rel.tokens(text), idf_w),
            "anc": anc,
            "dom": _rel.domain_value(_field(ref, "domain", ""), domain),
            "task": 1.0 if (task_fp and ref_fp == str(task_fp)) else 0.0,
            "art": _rel.jaccard(cur_paths, _rel.paths(text)),
            "rec": _rel.recency_value(
                int(round_now or 0) - int(_field(ref, "last_round", 0) or 0)),
            "status": _rel.status_value(_field(ref, "status", ""),
                                        _field(ref, "failure_class", "")),
            "dup": _rel.jaccard(_rel.shingles(text), dup_sh),
        }
        items.append(_rel.ScoredItem(
            key=uid or f"seq{lo}", score=_rel.combine(parts, weights),
            parts=parts, chars=len(text), payload=(ref, lo, hi, text)))
    budget = int(max_chars or 0)
    # 仅在折叠量达到可压缩量级时套比例；小样本/短区间不饥饿
    if budget_ratio and folded_chars >= 2000:
        budget = min(budget,
                     max(0, int(folded_chars * float(budget_ratio))))
    picked, used_ranges, used_chars, takes = [], [], 0, {}
    ordered = sorted(items, key=lambda x: (-x.score, x.key))
    for item in ordered:                       # 祖先保底：不看分/预算
        if item.key not in ancestor_ids:
            continue
        _ref, lo, hi, text = item.payload
        picked.append(item)
        used_ranges.append((lo, hi))
        takes[item.key] = min(len(text), int(single_chars))
        used_chars += takes[item.key]
    dropped = []
    for item in ordered:
        if item.key in ancestor_ids:
            continue
        _ref, lo, hi, text = item.payload
        if float(item.parts.get("dup", 0.0)) >= float(dup_threshold or 1.0):
            dropped.append(_rel.DroppedItem(item.key, "dup_checkpoint"))
            continue
        if item.score < float(min_score or 0.0):
            dropped.append(_rel.DroppedItem(item.key, "below_min"))
            continue
        if any(not (hi < a or lo > b) for a, b in used_ranges):
            dropped.append(_rel.DroppedItem(item.key, "overlap"))
            continue
        take = min(len(text), int(single_chars),
                   max(0, budget - used_chars))
        if take <= 0:
            dropped.append(_rel.DroppedItem(item.key, "over_budget"))
            continue
        picked.append(item)
        used_ranges.append((lo, hi))
        takes[item.key] = take
        used_chars += take
    if dropped_out is not None:
        dropped_out.extend(dropped)
    picked.sort(key=lambda x: (-x.score, x.key))
    out = []
    for item in picked:
        ref, lo, hi, text = item.payload
        take = takes.get(item.key, min(len(text), int(single_chars)))
        out.append(Supplement(
            source="l1",
            session_id=str(_field(ref, "conversation_id", "") or ""),
            seq_start=lo, seq_end=hi, unit_ids=(item.key,),
            text=_rel.truncate_structured(text, take),
            priority=round(item.score * 100),
            score=item.score, parts=dict(item.parts), mode="structured"))
    return out


def select_supplements(rows, *, given, refs, ancestors, max_chars,
                       domain="", policy="folded_related",
                       scoring_enabled=False, query_text="",
                       current_deliverables=(), round_now=0,
                       ancestor_hops=None, dup_text="",
                       weights=None, min_score=0.45,
                       single_chars=_SCORED_SINGLE_CHARS,
                       budget_ratio=0.30, dup_threshold=0.60,
                       task_fp="", dropped_out=None):
    """given=(checkpoint_start, watermark)；只选 seq < checkpoint_start 的区间。

    scoring_enabled=False 时保持 2026-11-22 的旧语义（priority/seq 升序）。
    打分档：结构信号优先，按分数贪心；祖先保底；预算受 ratio 约束。
    """
    try:
        checkpoint_start = int((given or (0, 0))[0])
    except (TypeError, ValueError, IndexError):
        checkpoint_start = 0
    if checkpoint_start <= 0 or str(policy or "") == "off":
        return []
    picked = list(ancestors or ())
    if policy in ("folded_related", "folded_all"):
        picked += [r for r in (refs or ())
                   if str(_field(r, "domain", "")) == str(domain or "")]
    if policy == "folded_all":
        picked += [r for r in (refs or ())
                   if str(_field(r, "domain", "")) != str(domain or "")]
    candidates = []
    seen_units = set()
    for ref in picked:
        unit_id = str(_field(ref, "unit_id", "") or "")
        if not unit_id or unit_id in seen_units:
            continue
        seen_units.add(unit_id)
        rng = _range_of(ref)
        if rng is None or rng[1] >= checkpoint_start:
            continue
        candidates.append((str(_field(ref, "priority", 0) or 0), rng, ref))
    candidates.sort(key=lambda item: (int(item[0]), item[1][0],
                                      str(_field(item[2], "unit_id", ""))))
    if scoring_enabled:
        return _select_scored(
            rows, candidates, ancestors=ancestors, domain=domain,
            max_chars=max_chars, query_text=query_text,
            current_deliverables=current_deliverables,
            round_now=round_now, ancestor_hops=ancestor_hops,
            dup_text=dup_text, weights=weights, min_score=min_score,
            single_chars=single_chars, budget_ratio=budget_ratio,
            dup_threshold=dup_threshold, task_fp=task_fp,
            dropped_out=dropped_out)
    out = []
    used = []
    total = 0
    limit = max(0, int(max_chars if max_chars is not None
                       else _DEFAULT_TOTAL_CHARS))
    for priority, (lo, hi), ref in candidates:
        if any(not (hi < a or lo > b) for a, b in used):
            continue
        selected = _ranges(rows, [(lo, hi)])
        text = "\n".join(str((row.get("message") or {}).get("content", ""))
                         for row in selected)
        if not text:
            continue
        remain = limit - total
        if remain <= 0:
            break
        take = min(_SINGLE_MAX_CHARS, remain)
        text = text[:take]
        out.append(Supplement(
            source="l1",
            session_id=str(_field(ref, "conversation_id", "") or ""),
            seq_start=lo, seq_end=hi,
            unit_ids=(str(_field(ref, "unit_id", "") or ""),),
            text=text, priority=int(priority)))
        used.append((lo, hi))
        total += len(text)
    return out


def render_supplements(supplements, max_chars=_DEFAULT_TOTAL_CHARS) -> list:
    """补充块 → user 消息列表（仅参考；不伪造 system/tool 角色）。"""
    out = []
    total = 0
    limit = max(0, int(max_chars if max_chars is not None
                       else _DEFAULT_TOTAL_CHARS))
    for sup in supplements or ():
        text = str(_field(sup, "text", "") or "")
        if not text:
            continue
        remain = limit - total
        if remain <= 0:
            break
        # 唯一截断点在选择层（relevance.truncate_structured）；
        # 这里只做安全兜底，不再按 _SINGLE_MAX_CHARS 二次头截。
        body = text if len(text) <= remain else text[:remain]
        source = str(_field(sup, "source", "l1") or "l1")
        scope = "跨会话" if source == "l2" else "同会话"
        lo = int(_field(sup, "seq_start", 0) or 0)
        hi = int(_field(sup, "seq_end", 0) or 0)
        units = tuple(_field(sup, "unit_ids", ()) or ())
        header = f"[补充上下文 · {scope} · seq {lo}-{hi}]"
        if units:
            header += " 单元：" + "、".join(str(x) for x in units)
        out.append({
            "role": "user",
            "content": (header + "\n" + body +
                        "\n（仅参考 · 以当前指令与验收为准）"),
            "_supplement": True,
        })
        total += len(body)
    return out
