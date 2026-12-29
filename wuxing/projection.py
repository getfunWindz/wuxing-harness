"""每调用投影（设计 v0.2 §5）：纯函数、层大小、prefix_fp。"""
from __future__ import annotations

import dataclasses
import hashlib
import json

from wuxing.context_preview import estimate_tokens

PROFILES = {
    "design": ("system", "capability", "task", "plan", "unit", "tail"),
    "plan": ("system", "capability", "task", "plan", "unit", "tail"),
    "execute": ("system", "capability", "task", "plan", "unit", "tail"),
    "verify": ("system", "capability", "task", "plan", "acceptance", "unit", "tail"),
    "user": ("system", "capability", "task", "plan", "unit", "tail"),
}
_STABLE = ("system", "capability", "task", "plan")


@dataclasses.dataclass(frozen=True)
class ProjectionSpec:
    profile: str = "execute"
    domain: str = "execute"
    unit_id: str = ""
    phase: str = "execute"
    max_input_tokens: int = 0
    reserve_output: int = 0


@dataclasses.dataclass
class ProjectionResult:
    messages: list
    layer_sizes: dict
    prefix_fp: str
    omitted: list
    over_budget: bool = False


def _trim_prefix(text, budget_tokens: int, estimator) -> tuple:
    """保留开头、截断尾部；返回 (text, trimmed_chars)。"""
    s = str(text or "")
    if budget_tokens <= 0:
        return "", len(s)
    if estimator(s) <= budget_tokens:
        return s, 0
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimator(s[:mid]) <= budget_tokens:
            lo = mid
        else:
            hi = mid - 1
    return s[:lo], len(s) - lo


def _fp(values) -> str:
    raw = json.dumps(list(values), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def project(spec: ProjectionSpec, *, system: str, capability: str,
            task_brief: str, plan: str, unit_state: str,
            tail, acceptance: str = "") -> ProjectionResult:
    tail_items = []
    for item in (tail or ()):
        if isinstance(item, dict):
            row = dict(item)
            row["content"] = str(row.get("content", ""))
            tail_items.append(row)
        else:
            tail_items.append({"role": "user", "content": str(item)})
    layers = {"system": system, "capability": capability, "task": task_brief,
              "plan": plan, "acceptance": acceptance, "unit": unit_state}
    sizes = {k: estimate_tokens(v) for k, v in layers.items()}
    sizes["tail"] = sum(estimate_tokens(m["content"]) for m in tail_items)
    omitted = []
    if spec.max_input_tokens > 0:
        total = sum(sizes.values()) + spec.reserve_output
        while total > spec.max_input_tokens and tail_items:
            tail_items.pop()
            sizes["tail"] = sum(estimate_tokens(m["content"])
                                for m in tail_items)
            omitted.append("tail")
            total = sum(sizes.values()) + spec.reserve_output
        if total > spec.max_input_tokens and str(unit_state):
            layers["unit"] = ""
            sizes["unit"] = 0
            omitted.append("unit")
            total = sum(sizes.values()) + spec.reserve_output
        if total > spec.max_input_tokens and str(plan):
            others = sum(v for k, v in sizes.items() if k != "plan")
            left = max(0, spec.max_input_tokens - others
                       - spec.reserve_output)
            trimmed, cut = _trim_prefix(layers["plan"], left, estimate_tokens)
            if cut:
                layers["plan"] = trimmed
                sizes["plan"] = estimate_tokens(trimmed)
                omitted.append("plan")
    prefix_fp = _fp(layers[k] for k in _STABLE)
    messages = [{"role": ("system" if k == "system" else "user"),
                 "content": layers[k]}
                for k in PROFILES.get(spec.profile, PROFILES["execute"])
                if layers.get(k)]
    messages += tail_items
    over = bool(spec.max_input_tokens > 0
                and sum(sizes.values()) + spec.reserve_output
                > spec.max_input_tokens)
    if over:
        omitted.append("budget_exceeded")
    return ProjectionResult(messages=messages, layer_sizes=sizes,
                            prefix_fp=prefix_fp, omitted=omitted,
                            over_budget=over)


def compare_projections(old_messages, projected_messages, *, layer_sizes,
                        prefix_fp, manifest) -> dict:
    """影子对比（只记录；不改变输入）。"""
    old_tokens = sum(estimate_tokens(str(m.get("content", "")))
                     for m in old_messages)
    # projected_messages 已含 manifest 尾注——不得再加 manifest.total_tokens（防双计）
    new_tokens = sum(estimate_tokens(str(m.get("content", "")))
                     for m in projected_messages)
    return {"old_tokens": old_tokens, "new_tokens": new_tokens,
            "delta": new_tokens - old_tokens,
            "old_messages": len(old_messages),
            "new_messages": len(projected_messages),
            "layer_sizes": dict(layer_sizes), "prefix_fp": prefix_fp,
            "manifest": manifest.to_dict()}


def shadow_report(*, system_text: str, skill_text: str, history_text: str,
                  digest_text: str, shared_text: str, prompt_text: str,
                  profile: str = "execute", capability_text: str = "",
                  task_text: str = "", plan_text: str = "") -> dict:
    """影子投影报告（只记录；prefix_fp 与 project() 同口径）。

    prefix_complete=False 表示稳定前缀层（task/plan）未提供，指纹仅作诊断。
    """
    sizes = {
        "system": estimate_tokens(system_text),
        "skills": estimate_tokens(skill_text),
        "history": estimate_tokens(history_text),
        "digest": estimate_tokens(digest_text),
        "shared": estimate_tokens(shared_text),
        "prompt": estimate_tokens(prompt_text),
    }
    layers = {"system": system_text,
              "capability": capability_text or skill_text,
              "task": task_text, "plan": plan_text}
    prefix = _fp([layers[k] for k in _STABLE])
    return {"profile": profile, "layer_sizes": sizes,
            "prefix_fp": prefix,
            "prefix_scope": "+".join(_STABLE),
            "prefix_complete": all(bool(layers[k]) for k in _STABLE),
            "total_est_tokens": sum(sizes.values())}
