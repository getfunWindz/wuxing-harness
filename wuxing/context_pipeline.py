"""ContextPipeline（批6b-part2a）：固定层顺序 + 预算 + 失败可见。

纯装配器：只决定层顺序、预算裁剪与观测数据，不修改消息内容；
调用方负责把 `PipelineResult.messages` 送入模型并记录 trace。
"""
from __future__ import annotations

import dataclasses

# 固定层顺序（设计 2026-11-17 §3/§4）：稳定前缀在前，当前指令最后。
# 批6 收尾（2026-11-29）：t1 之后追加 handoff（closure 结构化契约）→
# supplements → artifact_index → shared → extensions → manifest；
# shared/extensions 保持 T1 旧次序（均在 t1 后，不影响稳定前缀）。
ORDER = ("system", "header", "skills", "t1", "handoff", "supplements",
         "artifact_index", "shared", "extensions", "manifest", "prompt")

# 永不因预算裁剪的层：system/header/prompt。
PINNED = frozenset({"system", "header", "prompt"})

# 永不整层丢弃的层：t1 是当前任务唯一历史；只能通过 layer_caps 裁剪。
ALWAYS_KEEP = frozenset({"t1"})

# 层内裁剪时永不丢弃的消息标记（pins/ledger/checkpoint/resume 是硬上下文）。
_PROTECT_KEYS = ("_pinned", "_pinned_ledger", "_checkpoint", "_resume")


@dataclasses.dataclass(frozen=True)
class PipelineLayer:
    """一层上下文：name 必须属于 ORDER；priority 越小越先被裁。"""

    name: str
    messages: tuple
    priority: int = 0


@dataclasses.dataclass(frozen=True)
class PipelineResult:
    messages: tuple
    layer_tokens: dict
    omitted: tuple
    over_budget: bool
    order: tuple
    trimmed: dict = dataclasses.field(default_factory=dict)
    layer_caps: dict = dataclasses.field(default_factory=dict)

    def to_trace(self) -> dict:
        return {
            "order": list(self.order),
            "omitted": list(self.omitted),
            "over_budget": bool(self.over_budget),
            "layer_tokens": dict(self.layer_tokens),
            "trimmed": {name: dict(info)
                        for name, info in self.trimmed.items()},
            "layer_caps": dict(self.layer_caps),
        }


def _estimate(text, estimator) -> int:
    if estimator is not None:
        return max(0, int(estimator(str(text or ""))))
    from wuxing.context_preview import estimate_tokens
    return max(0, int(estimate_tokens(str(text or ""))))


def _message_tokens(message, estimator) -> int:
    return _estimate((message or {}).get("content", ""), estimator)


def _trim_layer(messages, cap: int, estimator):
    """层内裁剪：从最旧的非保护消息开始丢；返回 (kept, dropped, tokens, over_cap)。"""
    rows = list(messages or ())
    tokens = [_message_tokens(message, estimator) for message in rows]
    total = sum(tokens)
    dropped = dropped_tokens = 0
    if cap > 0 and total > cap:
        for idx, message in enumerate(rows):
            if total <= cap:
                break
            if any(bool((message or {}).get(key)) for key in _PROTECT_KEYS):
                continue
            total -= tokens[idx]
            dropped += 1
            dropped_tokens += tokens[idx]
            rows[idx] = None
    kept = tuple(message for message in rows if message is not None)
    return kept, dropped, dropped_tokens, bool(cap > 0 and total > cap)


def assemble(layers, *, budget_tokens: int = 0,
             estimator=None, layer_caps=None) -> PipelineResult:
    """按固定顺序装配；先按 layer_caps 裁层内，再按优先级丢可选层。

    - 未知/重复层名 → ValueError（防漂移）；未知/PINNED 层 cap → ValueError；
    - 预算只在 budget_tokens > 0 时生效；cap 只在 layer_caps[name] > 0 时生效；
    - `t1` 与已配 cap 的层不参与整层丢弃；保护消息永不裁；
    - 全部裁剪/丢弃后仍超预算 → `over_budget=True`（失败可见，不静默）。
    """
    by_name: dict = {}
    for layer in layers or ():
        name = str(layer.name)
        if name not in ORDER:
            raise ValueError(f"unknown context layer: {name}")
        if name in by_name:
            raise ValueError(f"duplicate context layer: {name}")
        by_name[name] = layer
    order = tuple(name for name in ORDER if name in by_name)
    # 结构不变量（批6 收尾）：代替旧“与 legacy 逐条等价”守卫。
    # 扩展层语义必然改变消息集合，但稳定前缀与尾部指令的位置不得漂移。
    if "system" in order and order[0] != "system":
        raise ValueError("system must be the first context layer")
    if "prompt" in order and order[-1] != "prompt":
        raise ValueError("prompt must be the last context layer")
    caps: dict = {}
    for name, value in (layer_caps or {}).items():
        name = str(name)
        if name not in ORDER:
            raise ValueError(f"unknown context layer cap: {name}")
        cap = max(0, int(value or 0))
        if cap and name in PINNED:
            raise ValueError(f"cap not allowed on pinned layer: {name}")
        caps[name] = cap
    layer_tokens = {
        name: sum(_estimate((m or {}).get("content", ""), estimator)
                  for m in (by_name[name].messages or ()))
        for name in order
    }
    trimmed: dict = {}
    kept_messages: dict = {}
    for name in order:
        messages = by_name[name].messages or ()
        cap = caps.get(name, 0)
        if cap > 0 and layer_tokens[name] > cap:
            messages, dropped, dropped_tokens, over_cap = _trim_layer(
                messages, cap, estimator)
            layer_tokens[name] = sum(
                _message_tokens(message, estimator) for message in messages)
            trimmed[name] = {"dropped": dropped, "tokens": dropped_tokens,
                             "over_cap": over_cap}
        kept_messages[name] = messages
    total = sum(layer_tokens.values())
    budget = max(0, int(budget_tokens or 0))
    capped = {name for name, cap in caps.items() if cap > 0}
    keep_whole = PINNED | ALWAYS_KEEP | capped
    omitted: list = []
    if budget > 0 and total > budget:
        candidates = sorted(
            (name for name in order if name not in keep_whole),
            key=lambda name: (int(by_name[name].priority),
                              -ORDER.index(name)))
        for name in candidates:
            if total <= budget:
                break
            total -= layer_tokens[name]
            omitted.append(name)
    dropped = set(omitted)
    messages: list = []
    for name in order:
        if name in dropped:
            continue
        messages.extend(dict(m) for m in (kept_messages[name] or ()))
    return PipelineResult(
        messages=tuple(messages),
        layer_tokens=layer_tokens,
        omitted=tuple(omitted),
        over_budget=bool(budget > 0 and total > budget),
        order=order,
        trimmed=trimmed,
        layer_caps={name: cap for name, cap in caps.items() if cap > 0})
