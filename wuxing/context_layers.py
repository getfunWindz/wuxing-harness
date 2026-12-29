"""ContextPipeline 层内容渲染（批6 收尾；纯函数，不改消息来源）。

设计依据：`docs/WUXING_会话连续与双层FSC重构_设计_2026-11-17.md` §3/§5。
- handoff：把 session 内最新 closure 的 side 结构化字段渲染成固定层；
  T1 里该 closure 的 `验收/产物/未决` 行由 `strip_closure_contract` 省略，
  避免同义重复（意图/约束/决策/冲突仍留在 closure 叙述）。
- artifact_index：产物路径索引（verify/user 工作区交付物 + verify 依赖路径）。
- manifest：每单元可见性清单（看到/省略/如何取回）。
"""
from __future__ import annotations

# closure 正文中由 handoff 层接管的行（精确行首；不误删普通正文）
_CONTRACT_PREFIXES = ("验收：", "产物：", "未决：")


def select_latest_closure(rows, session_id: str):
    """从 load_closures 的“新→旧”列表里取当前 session 的最新 closure。"""
    sid = str(session_id or "")
    if not sid:
        return None
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        if str(row.get("session_id") or "") != sid:
            continue
        if row.get("closure_id"):
            return row
    return None


def build_handoff_message(closure) -> str | None:
    """closure → `[任务交接]`（只放结构化字段；无字段返回 None）。"""
    if not isinstance(closure, dict):
        return None
    side = closure.get("side") or {}
    if not isinstance(side, dict):
        return None
    closure_id = str(closure.get("closure_id") or "")
    lines: list = [f"[任务交接] 来源：closure {closure_id[:8]}"]
    acceptance = side.get("acceptance") or []
    if acceptance:
        items = []
        for item in acceptance:
            if not isinstance(item, dict):
                continue
            text = f"{item.get('id') or '?'} {item.get('criterion') or ''}"
            evidence = str(item.get("evidence_required") or "")
            if evidence:
                text += f"（证据：{evidence}）"
            items.append(text)
        if items:
            lines.append("验收：" + "；".join(items))
    artifacts = side.get("artifacts") or []
    if artifacts:
        items = [
            f"{item.get('path')}（{item.get('kind') or '-'}）"
            for item in artifacts
            if isinstance(item, dict) and item.get("path")]
        if items:
            lines.append("产物：" + "；".join(items))
    assumptions = side.get("assumptions") or []
    if assumptions:
        lines.append("假设：" + "；".join(str(x) for x in assumptions))
    questions = side.get("open_questions") or []
    if questions:
        lines.append("未决：" + "；".join(str(x) for x in questions))
    if len(lines) == 1:
        return None
    return "\n".join(lines)


def strip_closure_contract(messages, closure_id: str):
    """省略指定 closure 的 验收/产物/未决 行（按 `_closure_id` 精确匹配）。

    生产路径 engine 追加 closure 消息时不带 lineage，`_t1_kind` 可能为空，
    因此不用 kind 作为匹配键。
    """
    cid = str(closure_id or "")
    if not cid:
        return tuple(messages or ())
    out: list = []
    for message in messages or ():
        if (isinstance(message, dict)
                and str(message.get("_closure_id") or "") == cid):
            kept = [
                line for line in str(message.get("content") or "").splitlines()
                if not line.startswith(_CONTRACT_PREFIXES)]
            message = {**message, "content": "\n".join(kept)}
        out.append(message)
    return tuple(out)


def build_artifact_index_message(entries, *, exclude=(), limit=10) -> str | None:
    """产物路径索引；`exclude` 为已由 handoff 层呈现的路径。"""
    cap = int(limit or 0)
    if cap <= 0:
        return None
    seen = {str(path) for path in (exclude or ()) if path}
    rows: list = []
    for entry in entries or ():
        if isinstance(entry, tuple):
            path, kind = entry
        else:
            path, kind = entry, ""
        path = str(path or "")
        kind = str(kind or "")
        if not path or path in seen:
            continue
        seen.add(path)
        rows.append((path, kind))
        if len(rows) >= cap:
            break
    if not rows:
        return None
    head = ("[产物索引] 以下路径可用 read_file 读取"
            "（验收对象以文件正文为准；摘要/结果文档仅作索引）：")
    body = [f"- {path}（{kind}）" if kind else f"- {path}"
            for path, kind in rows]
    return "\n".join([head, *body])


def render_manifest_message(manifest) -> str:
    """复用 ContextManifest.render()（看到/省略/如何取回）。"""
    return manifest.render()
