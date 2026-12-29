"""TaskHeader / PinnedLedger 渲染（2026-11-20 用户裁决）。"""
from __future__ import annotations

import hashlib
import json


def _field(obj, name, default=""):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _normalize(text, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[:limit] + "…"


def build_task_header(*, initial_task, session_id) -> dict | None:
    """会话级稳定任务头（放 system 之后；跨轮字节一致）。"""
    task = _normalize(initial_task)
    if not task:
        return None
    content = (f"[任务头] 会话初始任务：{task}；会话键：{session_id}；"
               "当前轮指令以最后一条用户消息为准。")
    return {"role": "user", "content": content, "_task_header": True}


def build_ledger_message(*, constraints=(), acceptance=(),
                         closure_id="") -> dict | None:
    """closure constraints/acceptance → 追加式常驻台账（无新项返回 None）。"""
    constraint_items = []
    for raw in constraints or ():
        text = _normalize(raw, limit=200)
        if text and text not in constraint_items:
            constraint_items.append(text)
    acceptance_items = []
    seen_ids: set = set()
    for item in acceptance or ():
        item_id = str(_field(item, "id", "") or "").strip()
        criterion = _normalize(_field(item, "criterion", ""), limit=200)
        if not item_id or not criterion or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        evidence = str(_field(item, "evidence_required", "") or "")
        acceptance_items.append((item_id, criterion, evidence))
    if not constraint_items and not acceptance_items:
        return None
    lines = [f"[常驻台账 {closure_id}]".strip()]
    if constraint_items:
        lines.append("约束：")
        lines.extend(f"- {text}" for text in constraint_items)
    if acceptance_items:
        lines.append("验收：")
        for item_id, criterion, evidence in acceptance_items:
            suffix = f"（{evidence}）" if evidence else ""
            lines.append(f"- {item_id} {criterion}{suffix}")
    key_payload = json.dumps(
        {"constraints": constraint_items,
         "acceptance": acceptance_items}, ensure_ascii=False, sort_keys=True)
    key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:12]
    return {"role": "user", "content": "\n".join(lines),
            "_pinned_ledger": True, "_ledger_key": key}
