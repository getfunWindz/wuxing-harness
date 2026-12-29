"""厂商模型预设（2026-11-14）——context/max_tokens/effort/字段名的单一事实来源。

解析链：用户覆盖 > 精确模型 id > pattern > provider fallback > 无预设。
未知模型不猜：返回 None，调用方不得用预设值填充。

设计：docs/WUXING_模型预设_设计_2026-11-14.md
数据：wuxing/resources/model_presets.json（scripts/gen_model_presets.py 生成）
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_CATALOG_PATH = Path(__file__).with_name("resources") / "model_presets.json"
_EMPTY = {"version": 0, "defaults": {}, "providers": {}, "models": {}, "patterns": []}


@lru_cache(maxsize=4)
def load_catalog(path: str | None = None) -> dict:
    """加载预设；缺失/损坏 → 空目录（未知模型语义，不静默猜值）。"""
    target = Path(path) if path else _CATALOG_PATH
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(_EMPTY)


def normalize_model_id(model: str) -> str:
    """规范化模型 id：小写、去空白、取最后一段（中转站 vendor/ 前缀）。"""
    text = str(model or "").strip().lower()
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    return text.strip()


def _merge(base: dict | None, extra: dict | None) -> dict | None:
    if base is None:
        return extra
    if extra is None:
        return base
    return {**base, **{k: v for k, v in extra.items() if v is not None}}


def lookup(model: str, provider_id: str | None = None,
           catalog: dict | None = None) -> dict | None:
    """按 id 查预设：精确 → provider 精确 → pattern → provider fallback。"""
    cat = catalog if catalog is not None else load_catalog()
    mid = normalize_model_id(model)
    if not mid:
        return None
    exact = (cat.get("models") or {}).get(mid)
    provider = (cat.get("providers") or {}).get(provider_id or "") or {}
    provider_exact = (provider.get("models") or {}).get(mid)
    if exact or provider_exact:
        hit = _merge(exact, provider_exact)
        return {**(hit or {}), "known": True}
    for rule in cat.get("patterns") or []:
        try:
            if re.search(str(rule.get("match") or ""), mid):
                preset = dict(rule.get("preset") or {})
                preset["known"] = True
                preset.setdefault("source", "pattern")
                return preset
        except re.error:
            continue  # 预设文件坏规则 → 跳过（不影响其余规则）
    fallback = provider.get("fallback")
    if fallback:
        return {**fallback, "known": True}
    return None


def middle_effort(efforts) -> str | None:
    """默认思考档：取模型支持档位的中间一档（奇数取正中，偶数取偏下的中间）。

    `off/none` 是「关闭思考」而非强度档，不计入中间位（与 pi 的默认档语义区分）。
    """
    tiers = [e for e in (efforts or []) if e in LEVELS and e != "none"]
    if not tiers:
        return None
    return tiers[(len(tiers) - 1) // 2]


def clamp_effort(efforts, requested: str) -> str | None:
    """pi 同款收敛：命中即用；否则先向更高档找，再向更低档找。"""
    supported = [e for e in (efforts or []) if e in LEVELS]
    if not supported:
        return None
    if requested in supported:
        return requested
    if requested not in LEVELS:
        return supported[0]
    start = LEVELS.index(requested)
    for level in LEVELS[start:]:
        if level in supported:
            return level
    for level in reversed(LEVELS[:start]):
        if level in supported:
            return level
    return supported[0]


def effective_settings(model: str, provider_id: str | None = None,
                       overrides: dict | None = None,
                       catalog: dict | None = None) -> dict:
    """合并预设与用户显式值；返回请求/窗口所需的有效设置。

    - 用户显式 reasoning_effort → 原样发送（尊重自定义；UI 已限制合法档位）。
    - 未显式 → 取模型支持档位的中间一档（奇数正中/偶数偏上，off 不计）。
    - 无预设 → 全部 None（不猜）。
    """
    cat = catalog if catalog is not None else load_catalog()
    overrides = overrides or {}
    preset = lookup(model, provider_id, cat)
    out = {"context_window": None, "max_tokens": None, "temperature": None,
           "reasoning_effort": None, "max_tokens_field": "max_tokens",
           "efforts": [], "known": bool(preset), "source": None}
    if preset:
        for key in ("context_window", "max_tokens", "temperature",
                    "max_tokens_field", "efforts", "source"):
            if preset.get(key) is not None:
                out[key] = preset[key]
    explicit_effort = overrides.get("reasoning_effort")
    if explicit_effort:
        out["reasoning_effort"] = str(explicit_effort)
    elif out["efforts"]:
        # 用户口径（2026-11-14）：默认取支持档位的中间一档
        out["reasoning_effort"] = middle_effort(out["efforts"])
    for key in ("context_window", "max_tokens", "temperature", "max_tokens_field"):
        if overrides.get(key) is not None:
            out[key] = overrides[key]
    return out
