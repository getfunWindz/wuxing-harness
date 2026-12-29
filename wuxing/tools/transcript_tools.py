"""transcript 取回工具（设计 v0.2 §11：看到/省略/如何取回）。"""
from __future__ import annotations

import json

from wuxing.protocols import Tool, ToolResult

_MAX_CHARS = 20000


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def _entry_text(row: dict) -> str:
    for key in ("text", "goal", "summary", "phase", "reason"):
        value = row.get(key)
        if value:
            return str(value)
    return ""


class _TranscriptTool(Tool):
    def __init__(self, get_recorder):
        self._get = get_recorder

    def permission(self):
        return {"read": True, "write": False, "execute": False,
                "network": False, "destructive": False}

    def _recorder(self):
        return self._get() if callable(self._get) else self._get

    def _missing(self):
        return ToolResult(status="error", tool_name=self.name(),
                          error="transcript 未启用")


class TranscriptReadTool(_TranscriptTool):
    """读取 transcript 条目或 content_ref 大内容（受控只读通道）。"""

    def name(self):
        return "transcript_read"

    def description(self):
        return ("读取当前任务 transcript：seq 读条目，ref 读大内容（content_ref）。"
                "这是读取 .wuxing/transcripts 的受控通道；需要被省略的上下文时使用。")

    def input_schema(self):
        return {"type": "object", "properties": {
            "seq": {"type": "integer"},
            "ref": {"type": "string"}}}

    def execute(self, ref="", seq=0, **kw):
        rec = self._recorder()
        if rec is None:
            return self._missing()
        if ref:
            try:
                text = rec.store.read_content(str(ref))
            except (OSError, ValueError) as exc:
                return ToolResult(status="error", tool_name=self.name(),
                                  error=str(exc))
            if len(text) > _MAX_CHARS:
                text = text[:_MAX_CHARS] + "\n…（已截断；可分段读取）"
            return ToolResult(status="ok", tool_name=self.name(), content=text)
        target = _as_int(seq)
        if target <= 0:
            return ToolResult(status="error", tool_name=self.name(),
                              error="seq 或 ref 必填")
        row = next((r for r in rec.store.read()
                    if _as_int(r.get("seq")) == target), None)
        if row is None:
            return ToolResult(status="ok", tool_name=self.name(),
                              content=f"(no transcript entry: {target})")
        return ToolResult(status="ok", tool_name=self.name(),
                          content=json.dumps(row, ensure_ascii=False)[:_MAX_CHARS])


class TranscriptSearchTool(_TranscriptTool):
    """检索 transcript（子串；新→旧；只读）。"""

    def name(self):
        return "transcript_search"

    def description(self):
        return ("检索当前任务 transcript（子串、新→旧）：返回 seq/kind/unit/片段；"
                "用于找回被省略或不在当前投影里的上下文。")

    def input_schema(self):
        return {"type": "object", "properties": {
            "query": {"type": "string"},
            "kind": {"type": "string"},
            "limit": {"type": "integer"}}, "required": ["query"]}

    def execute(self, query="", kind="", limit=0, **kw):
        rec = self._recorder()
        if rec is None:
            return self._missing()
        q = str(query or "").strip().lower()
        if not q:
            return ToolResult(status="error", tool_name=self.name(),
                              error="empty query")
        cap = max(1, min(_as_int(limit, 10), 50))
        out = []
        for row in reversed(rec.store.read()):
            if kind and str(row.get("kind") or "") != str(kind):
                continue
            text = _entry_text(row)
            idx = text.lower().find(q)
            if idx < 0:
                continue
            snippet = text[max(0, idx - 60):idx + len(q) + 90]
            out.append(
                f"#{row.get('seq')} · {row.get('kind')} · "
                f"{row.get('unit_id') or '-'} · {row.get('domain') or '-'}："
                f"…{snippet}…")
            if len(out) >= cap:
                break
        if not out:
            return ToolResult(status="ok", tool_name=self.name(),
                              content="No matching transcript entries")
        return ToolResult(status="ok", tool_name=self.name(),
                          content="\n".join(out))


class RequestContextTool(_TranscriptTool):
    """显式请求 transcript 区间（审计留痕；只读）。"""

    def name(self):
        return "request_context"

    def description(self):
        return ("显式请求 transcript 的条目区间（seq_from/seq_to；不填=最近 5 条），"
                "用于取回被投影省略的内容；请求会写入 transcript 审计。")

    def input_schema(self):
        return {"type": "object", "properties": {
            "reason": {"type": "string"},
            "seq_from": {"type": "integer"},
            "seq_to": {"type": "integer"},
            "layer": {"type": "string"}}, "required": ["reason"]}

    def execute(self, reason="", seq_from=0, seq_to=0, layer="", **kw):
        rec = self._recorder()
        if rec is None:
            return self._missing()
        if not str(reason or "").strip():
            return ToolResult(status="error", tool_name=self.name(),
                              error="reason 不能为空")
        lo, hi = _as_int(seq_from), _as_int(seq_to)
        rec.request_context(reason=reason, seq_from=lo, seq_to=hi, layer=layer)
        rows = rec.store.read()
        if lo or hi:
            selected = [r for r in rows
                        if (not lo or _as_int(r.get("seq")) >= lo)
                        and (not hi or _as_int(r.get("seq")) <= hi)]
        else:
            selected = rows[-5:]
        if not selected:
            return ToolResult(status="ok", tool_name=self.name(),
                              content="（指定区间内无 transcript 条目）")
        content = "\n".join(json.dumps(r, ensure_ascii=False) for r in selected)
        if len(content) > _MAX_CHARS:
            content = content[:_MAX_CHARS] + "\n…（已截断）"
        return ToolResult(status="ok", tool_name=self.name(), content=content)
