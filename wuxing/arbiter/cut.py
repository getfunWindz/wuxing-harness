"""切割仲裁：相邻块候选、批量提问、阈值应用、机械兜底。

纪律：
- 候选由机械层生成；adapter 只能返回概率，不能新增块/节点；
- p>=high 合并；p<=low 保持边界；中间带 / 非法 / 超时 → 原 blocks；
- 合并只发生在相邻块且同域同交付物、窗口与工时上限内；
- 决策日志命中 → 直接复用 answers（不联网），模型/标准变化自动失效。
"""
from __future__ import annotations

import time

from wuxing.arbiter.journal import canonical_hash
from wuxing.arbiter.protocol import MergeDecision, MergeQuestion, decide_action

CUT_CRITERIA_VERSION = "cut-v1"


def _ceiling(cfg) -> float:
    from golden_ratio.effort import effort_bounds

    interval = getattr(cfg, "effort_interval", (8.0, 80.0))
    try:
        ceiling = min(
            effort_bounds(cfg, getattr(cfg, "_total_effort", 200.0))[1]
            * float(getattr(cfg, "effort_ceiling", 1.15)),
            float(interval[1]))
    except AttributeError:
        # 精简配置（测试/外部调用）缺 effort_bounds 所需字段 → 绝对上限兜底
        ceiling = float(interval[1])
    return ceiling + 1e-6


def _effort(meta_by_id: dict, ids) -> float:
    return sum(float(meta_by_id.get(i, {}).get("effort", 0.0)) for i in ids)


def candidate_pairs(blocks: list, metas: list, cfg,
                    level: int = 1) -> list:
    """相邻块、同域同交付物、合并后不破窗口/工时上限的边界候选。"""
    meta_by_id = {m["id"]: m for m in metas}
    windows = getattr(cfg, "merge_window_by_level", {}) or {}
    window = int(windows.get(level, 3))
    ceiling = _ceiling(cfg)
    out = []
    for i in range(len(blocks) - 1):
        left, right = blocks[i], blocks[i + 1]
        if not left or not right:
            continue
        last_meta = meta_by_id.get(left[-1], {})
        first_meta = meta_by_id.get(right[0], {})
        if last_meta.get("domain") != first_meta.get("domain"):
            continue
        if last_meta.get("deliverable") != first_meta.get("deliverable"):
            continue
        if len(left) + len(right) > window:
            continue
        if _effort(meta_by_id, list(left) + list(right)) > ceiling:
            continue
        out.append(MergeQuestion(f"b{i}-b{i + 1}", tuple(left), tuple(right)))
    return out


def apply_merges(blocks: list, decisions: list, high: float = 0.7):
    """按阈值应用合并；返回 (blocks, applied)。

    pair_id 对应**原始相邻边界**（b{i}-b{i+1}）。一旦 b{i}-b{i+1} 合并，
    后续涉及同一批节点的边界决策自然失效（不再相邻）。
    """
    by_pair = {d.pair_id: d for d in decisions or ()}
    out, applied = [], {}
    i = 0
    while i < len(blocks):
        pair_id = f"b{i}-b{i + 1}"
        decision = by_pair.get(pair_id)
        if (i + 1 < len(blocks) and decision is not None
                and decision.action == "merge"
                and float(decision.probability) >= float(high)):
            out.append(list(blocks[i]) + list(blocks[i + 1]))
            applied[pair_id] = "merge"
            i += 2
            continue
        if decision is not None:
            applied[pair_id] = decision.action
        out.append(list(blocks[i]))
        i += 1
    return out, applied


def make_cut_hook(arbiter, cfg=None, journal=None, run_id: str = "",
                  unit_id: str = "", shadow: bool = False,
                  state: str = ""):
    """返回 `segment(cut_hook=...)` 兼容回调；任何异常回退原 blocks。"""

    def _thresholds() -> tuple:
        high = float(getattr(cfg, "arbiter_merge_high", 0.7)
                     if cfg is not None else 0.7)
        low = float(getattr(cfg, "arbiter_merge_low", 0.3)
                    if cfg is not None else 0.3)
        return high, low

    max_calls = int(getattr(cfg, "arbiter_max_calls_per_task", 2)
                    if cfg is not None else 2)
    max_tokens = int(getattr(cfg, "arbiter_max_input_tokens_per_task", 60000)
                     if cfg is not None else 60000)
    used = {"calls": 0, "tokens": 0}

    def hook(blocks, metas, algo_cfg, task_text: str = "", level: int = 1):
        try:
            pairs = candidate_pairs(blocks, metas, algo_cfg, level=level)
            if not pairs:
                return blocks
            state_text = state or task_text
            high, low = _thresholds()
            model = str(getattr(arbiter, "model", "mock"))
            state_hash = canonical_hash(state_text)
            questions_hash = canonical_hash(
                [(q.pair_id, list(q.left), list(q.right)) for q in pairs])
            criteria_hash = canonical_hash(
                {"version": CUT_CRITERIA_VERSION, "high": high, "low": low})

            decisions, source, latency_ms = None, "arbiter", 0.0
            if journal is not None:
                cached = journal.lookup(model, state_hash, questions_hash,
                                        criteria_hash)
                if cached and isinstance(cached.get("answers"), dict):
                    answers = cached["answers"]
                    decisions = []
                    for q in pairs:
                        probability = answers.get(q.pair_id, 0.5)
                        decisions.append(MergeDecision(
                            q.pair_id, float(probability),
                            decide_action(probability, high, low),
                            source="journal"))
                    source = "journal"
            if decisions is None:
                estimate = max(1, (
                    len(state_text)
                    + sum(len(str(q.left)) + len(str(q.right))
                          for q in pairs)) // 4)
                if (used["calls"] >= max_calls
                        or used["tokens"] + estimate > max_tokens):
                    return blocks
                used["calls"] += 1
                used["tokens"] += estimate
                started = time.perf_counter()
                decisions = arbiter.decide_merges(pairs, state_text)
                latency_ms = round((time.perf_counter() - started) * 1000, 1)

            merged, applied = apply_merges(blocks, decisions, high)
            if journal is not None and bool(getattr(cfg, "arbiter_journal",
                                                    True)):
                journal.append({
                    "run_id": run_id, "unit_id": unit_id, "model": model,
                    "state_hash": state_hash,
                    "questions_hash": questions_hash,
                    "criteria_hash": criteria_hash,
                    "answers": {d.pair_id: d.probability for d in decisions},
                    "applied": applied,
                    "fallback": [d.pair_id for d in decisions
                                 if d.action == "fallback"],
                    "source": source, "latency_ms": latency_ms,
                    "usage": {}, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
            return blocks if shadow else merged
        except Exception:  # 仲裁是辅助层，失败不阻断
            return blocks

    return hook
