"""缓存前缀诊断（P0，2026-11-22）：实际发送前缀的指纹与首个断层。

为什么需要它（审计 F4/F5）：既有 `prefix_fp` 只覆盖声明层（system/task/plan）
或 `system+header+T1` 文本，**不含 tools schema，也不等于 provider 实际 payload**；
缓存 miss 无法归因到 tools/ledger/扩展段。

本模块是纯函数：
- `snapshot(system, tools, messages)`：规范化实际 payload（message 内部 `_` 键剥除）；
- `prefix_fingerprint(system, tools, messages)`：规范化 JSON + sha256[:16]；
- `first_diff(prev, cur)`：按 system → tools → messages 顺序找首个断层，
  返回 `{break_layer, first_diff_index}`（无差异 = `none/None`）。

不改变消息字节；调用点只把结果写入 trace。
"""
from __future__ import annotations

import hashlib
import json

__all__ = ["first_diff", "prefix_fingerprint", "snapshot"]


def _canonical(value) -> str:
    """稳定序列化（键排序、紧凑分隔；不可序列化值降级 str——诊断不阻断）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _clean_messages(messages) -> list:
    """剥除 message 顶层内部键（`_` 开头）——与 provider 实际入参同口径。"""
    out = []
    for message in messages or ():
        if not isinstance(message, dict):
            out.append(message)
            continue
        out.append({k: v for k, v in message.items()
                    if not str(k).startswith("_")})
    return out


def snapshot(system, tools, messages) -> dict:
    """实际 payload 快照（规范化后；供 fingerprint / first_diff 复用）。"""
    return {
        "system": str(system or ""),
        "tools": list(tools or ()),
        "messages": _clean_messages(messages),
    }


def prefix_fingerprint(system, tools, messages) -> str:
    """实际前缀指纹：system + tools schema + messages 的 sha256[:16]。"""
    raw = _canonical(snapshot(system, tools, messages))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def first_diff(prev, cur) -> dict:
    """首个断层：层名 + 消息索引；无差异 → `{"break_layer": "none", ...}`。

    system/tools 层没有消息索引，`first_diff_index` 为 None；messages 层为
    首个内容不同的消息下标，纯追加时为旧消息长度（即新消息起点）。
    """
    if not isinstance(prev, dict) or not isinstance(cur, dict):
        return {"break_layer": "none", "first_diff_index": None}
    for layer in ("system", "tools"):
        if _canonical(prev.get(layer)) != _canonical(cur.get(layer)):
            return {"break_layer": layer, "first_diff_index": None}
    prev_msgs = _clean_messages(prev.get("messages") or ())
    cur_msgs = _clean_messages(cur.get("messages") or ())
    for index, (old, new) in enumerate(zip(prev_msgs, cur_msgs)):
        if _canonical(old) != _canonical(new):
            return {"break_layer": "messages", "first_diff_index": index}
    if len(prev_msgs) != len(cur_msgs):
        return {"break_layer": "messages",
                "first_diff_index": min(len(prev_msgs), len(cur_msgs))}
    return {"break_layer": "none", "first_diff_index": None}
