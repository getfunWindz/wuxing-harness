"""相关性打分原语（2026-12-05）：确定性、无 LLM、可解释。

只做四件事：分词与局部 IDF、加权 Jaccard、分量合成与量化、预算贪心与结构化截断。
消费方（L1 补充 / SharedContext / artifact_index）只提供信号与预算。
"""
from __future__ import annotations

import dataclasses
import math
import re

import jieba

DEFAULT_WEIGHTS = {
    "lex": 0.30, "anc": 0.20, "dom": 0.10, "task": 0.10,
    "art": 0.15, "rec": 0.08, "status": 0.07, "dup": 0.25,
}
_QUANT = 0.05

_PATH_RE = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,8}")

DOMAIN_ADJACENT = frozenset({
    ("plan", "execute"), ("execute", "verify"), ("verify", "user"),
})


def tokens(text) -> frozenset:
    """小写词元（jieba）；纯标点/空白丢弃。"""
    out = set()
    for word in jieba.lcut(str(text or "").lower()):
        w = word.strip()
        if w and any(ch.isalnum() for ch in w):
            out.add(w)
    return frozenset(out)


def idf(docs) -> dict:
    """局部 IDF（只在给定文档集上计算——无全局状态，确定性）。"""
    return idf_sets([tokens(d) for d in (docs or ())])


def idf_sets(token_sets) -> dict:
    """IDF 的已分词版本（消费方缓存 token 集合时避免重复分词）。"""
    rows = [set(r or ()) for r in (token_sets or ())]
    n = len(rows)
    if not n:
        return {}
    df: dict = {}
    for row in rows:
        for tok in row:
            df[tok] = df.get(tok, 0) + 1
    return {tok: math.log((n + 1) / (cnt + 1)) + 1.0
            for tok, cnt in df.items()}


def weighted_jaccard(a, b, idf_w=None) -> float:
    """IDF 加权 Jaccard；空集 → 0.0。"""
    sa, sb = set(a or ()), set(b or ())
    if not sa or not sb:
        return 0.0
    w = idf_w or {}
    # 排序后求和：跨进程哈希随机化不影响浮点累加顺序（确定性）
    inter = sum(w.get(t, 1.0) for t in sorted(sa & sb))
    union = sum(w.get(t, 1.0) for t in sorted(sa | sb))
    return inter / union if union > 0 else 0.0


def shingles(text, n: int = 5) -> frozenset:
    """字符 n-gram（去空白/标点）——用于摘要重复检测（标点漂移不影响）。"""
    s = "".join(ch for ch in str(text or "").lower()
                 if ch.isalnum())
    if not s:
        return frozenset()
    if len(s) <= n:
        return frozenset({s})
    return frozenset(s[i:i + n] for i in range(len(s) - n + 1))


def jaccard(a, b) -> float:
    sa, sb = set(a or ()), set(b or ())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def quantize(x, step: float = _QUANT) -> float:
    """分数量化（0.05）：浮点噪声不影响排序/测试。"""
    step = float(step or _QUANT)
    if step <= 0:
        return round(float(x), 4)
    return round(round(float(x) / step) * step, 4)


def recency_value(age_rounds, tau: int = 10) -> float:
    try:
        age = max(0, int(age_rounds or 0))
        t = max(1, int(tau or 10))
    except (TypeError, ValueError):
        # 非法轮次/尺度（None/非数）→ 无时效先验（不阻断打分）
        return 0.0
    return 1.0 / (1.0 + age / t)


def status_value(status, failure_class: str = "") -> float:
    s = str(status or "").lower()
    if str(failure_class or "").strip():
        return 1.0
    if s in ("failed", "error", "blocked"):
        return 1.0
    if s in ("ok", "done"):
        return 0.6
    if not s:
        return 0.5
    return 0.2


def domain_value(ref_domain, cur_domain) -> float:
    a, b = str(ref_domain or ""), str(cur_domain or "")
    if a and a == b:
        return 1.0
    return 0.5 if (a, b) in DOMAIN_ADJACENT or (b, a) in DOMAIN_ADJACENT else 0.2


def combine(parts: dict, weights=None) -> float:
    """分量加权（clamp 0..1）；`dup` 为惩罚项。"""
    w = dict(DEFAULT_WEIGHTS)
    w.update({k: float(v) for k, v in (weights or {}).items() if k in w})
    raw = sum(w[k] * float(parts.get(k, 0.0) or 0.0)
              for k in w if k != "dup")
    score = raw - w["dup"] * float(parts.get("dup", 0.0) or 0.0)
    return quantize(min(1.0, max(0.0, score)))


@dataclasses.dataclass(frozen=True)
class ScoredItem:
    key: str
    score: float
    parts: dict
    chars: int
    payload: object = None


@dataclasses.dataclass(frozen=True)
class DroppedItem:
    key: str
    reason: str


def select(items, budget_chars: int, single_cap: int, min_score: float,
           guarantee_keys=()) -> tuple:
    """预算贪心：保底预留预算 → 分数降序 → 单条 cap。

    保底项即使超预算也入选（硬需求，失败可见）。同分按 key 升序。
    返回 (picked, dropped)。
    """
    rows = sorted(items or (), key=lambda x: (-x.score, x.key))
    keep = {str(k) for k in (guarantee_keys or ())}
    limit = max(0, int(budget_chars or 0))
    cap = max(0, int(single_cap or 0))
    floor = float(min_score or 0.0)

    def size(item):
        n = max(0, int(item.chars or 0))
        return min(n, cap) if cap > 0 else n

    reserved = sum(size(it) for it in rows if it.key in keep)
    ceiling = max(limit, reserved)
    used = 0
    picked, dropped = [], []
    for item in rows:
        if item.key in keep:
            picked.append(item)
            used += size(item)
            continue
        if item.score < floor:
            dropped.append(DroppedItem(item.key, "below_min"))
            continue
        if used + size(item) > ceiling:
            dropped.append(DroppedItem(item.key, "over_budget"))
            continue
        picked.append(item)
        used += size(item)
    return picked, dropped


_INTENT_PREFIXES = ("用户意图：", "任务：", "目标：")
_STATUS_PREFIXES = ("[单元 ", "状态：", "结论：")
_ARTIFACT_PREFIXES = ("产物：", "错误：", "失败：", "证据：")
_TOOL_PREFIXES = ("[tool", "[工具", "工具顺序：", "参数：")


def _classify(line: str) -> int:
    s = line.lstrip()
    if s.startswith(_INTENT_PREFIXES):
        return 0
    if s.startswith(_STATUS_PREFIXES):
        return 1
    if s.startswith(_ARTIFACT_PREFIXES):
        return 2
    if s.startswith(_TOOL_PREFIXES):
        return 3
    return 4


def truncate_structured(text, limit: int) -> str:
    """结构化截断：意图 → 状态 → 产物/错误 → 工具摘要 → 正文头 60%+尾 40%。"""
    raw = str(text or "")
    limit = int(limit or 0)
    if limit <= 0 or len(raw) <= limit:
        return raw
    buckets = {0: [], 1: [], 2: [], 3: [], 4: []}
    for line in raw.splitlines():
        line = line.strip()
        if line:
            buckets[_classify(line)].append(line)
    head, used = [], 0
    for key in (0, 1, 2, 3):
        for line in buckets[key]:
            if used + len(line) + 1 > limit:
                break
            head.append(line)
            used += len(line) + 1
    remain = max(0, limit - used - 2)
    rest = "\n".join(buckets[4])
    if remain > 0 and rest:
        if len(rest) <= remain:
            head.append(rest)
        else:
            cut_head = int(remain * 0.6)
            cut_tail = max(0, remain - cut_head - 1)
            head.append(rest[:cut_head] + "…"
                        + (rest[-cut_tail:] if cut_tail else ""))
    out = "\n".join(head)
    return out[:limit - 1] + "…" if len(out) > limit else out


def paths(text) -> frozenset:
    """文本中的路径词元（产物/交付物信号）。"""
    return frozenset(m.group(0) for m in _PATH_RE.finditer(str(text or "")))
