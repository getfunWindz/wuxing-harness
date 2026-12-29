"""仲裁缝协议：候选由机械层生成，仲裁器只能选，不能造。

硬约束（设计 §6）：
- 只做切割（相邻块是否合并），不做域裁决、不生成 DAG、不改依赖边；
- 返回概率/选项而非自由文本；
- 非法/低置信/超时由调用方回退机械规则。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class MergeQuestion:
    """一个相邻边界的合并问题（pair_id 由机械层分配）。"""

    pair_id: str
    left: tuple
    right: tuple
    state: str = ""


@dataclass(frozen=True)
class MergeDecision:
    """仲裁结果：action ∈ {merge, split, fallback}。"""

    pair_id: str
    probability: float
    action: str          # merge | split | fallback
    source: str = "mechanical"


class Arbiter(Protocol):
    def decide_merges(self, questions: list, state: str = "",
                      **kwargs) -> list: ...


def _finite(probability) -> float | None:
    """只接受 [0,1] 的有限数；其余一律视为非法（不猜测）。"""
    try:
        value = float(probability)
    except (TypeError, ValueError):
        # 非数值 → 非法（调用方回退机械规则）
        return None
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        return None
    return value


def decide_action(probability, high: float = 0.7, low: float = 0.3) -> str:
    """阈值裁决：p>=high 合并；p<=low 保持边界；中间带机械兜底。"""
    value = _finite(probability)
    if value is None:
        return "fallback"
    try:
        hi, lo = float(high), float(low)
    except (TypeError, ValueError):
        # 阈值配置非法 → 保守回退机械规则
        return "fallback"
    if value >= hi:
        return "merge"
    if value <= lo:
        return "split"
    return "fallback"
