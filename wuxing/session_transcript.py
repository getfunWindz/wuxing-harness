"""transcript-t1（主）/ transcript-t2（旁路）中的 T1：模型可见的 append-only 会话。

命名（2026-11-18 用户裁决，对齐 FSC 的 T1/T2）：
- **transcript-t1**：本模块 `SessionTranscript`，会话级、消息级、模型可见；
- **transcript-t2**：`wuxing/transcript.py::TranscriptRecorder`，任务级事件台账、默认不可见。

设计：`docs/WUXING_会话连续与双层FSC重构_设计_2026-11-17.md`。
职责：
- 存 message（user/assistant/toolResult）与 checkpoint；
- checkpoint 之后的投影 = checkpoint + `first_kept_seq` 起保留的消息；
- 只读 API 供 projection 使用；不 import engine；不写 LLM 输入。

纪律：append-only；损坏行跳过；session_id 不匹配的行忽略；进程内路径锁。
"""
from __future__ import annotations

import json
import pathlib

from wuxing.filelock import lock_for

# 单元收口消息（assistant 角色）的渲染上限——只做引用，不塞全文
_UNIT_SUMMARY_MAX_CHARS = 240
_TOOL_REF_MAX = 3
_TOOL_REF_CHARS = 120

# 2026-11-22（A1）：T1 行级 schema；旧行无 schema_version → legacy
SCHEMA_VERSION = 2
_LINEAGE_KEYS = (
    "conversation_id", "task_id", "task_prefix", "fragment_id", "unit_id",
    "attempt", "tool_call_id", "wave_id", "kind",
)


def _clean_lineage(lineage):
    """只保留已知 lineage 键（内部元数据；不进入 provider payload）。"""
    if not isinstance(lineage, dict):
        return None
    out = {}
    for key in _LINEAGE_KEYS:
        out[key] = lineage.get(key, 0 if key == "attempt" else "")
    return out


def _drop_paths_from_content(content: str, paths: set) -> str:
    """剔除产物行中与旁路台账冲突的路径；空行丢弃。"""
    lines: list = []
    for line in str(content or "").splitlines():
        if not line.startswith("产物："):
            lines.append(line)
            continue
        kept = [path for path in line[len("产物："):].split("、")
                if path.strip() and path.strip() not in paths]
        if kept:
            lines.append("产物：" + "、".join(kept))
    return "\n".join(lines)


def _apply_side_authority(messages: list) -> list:
    """冲突时旁路台账优先：按最新 closure 的 conflicts 剔除主 transcript 不合理主张。

    仅剔除两类可机械判定的内容：失败单元消息（side 说 done）与
    side 不存在的产物路径；其他冲突保留（由 closure 叙述对照）。
    """
    closure_idx = -1
    for idx, message in enumerate(messages):
        if (message.get("_closure_id") and message.get("_authority") == "side"
                and message.get("_conflicts")):
            closure_idx = idx
    if closure_idx < 0:
        return messages
    drop_units: set = set()
    drop_paths: set = set()
    for conflict in messages[closure_idx].get("_conflicts") or ():
        kind = str(conflict.get("kind") or "")
        if kind == "failed_unit_vs_status":
            drop_units.update(str(x) for x in conflict.get("main") or ())
        elif kind == "artifact_not_in_side":
            drop_paths.update(str(x) for x in conflict.get("main") or ())
    if not drop_units and not drop_paths:
        return messages
    out: list = []
    for idx, message in enumerate(messages):
        if idx == closure_idx:
            out.append(message)
            continue
        if (message.get("_unit_id")
                and str(message.get("_unit_id")) in drop_units):
            continue
        content = str(message.get("content", ""))
        if drop_paths and content.startswith("[单元 "):
            cleaned = _drop_paths_from_content(content, drop_paths)
            if cleaned != content:
                message = {**message, "content": cleaned}
        out.append(message)
    return out


def _covers_for_rows(rows: list) -> list:
    """P3：折叠区间按 task_prefix 分组 → checkpoint covers。"""
    groups: dict = {}
    for row in rows or ():
        lineage = row.get("lineage") or {}
        prefix = str(lineage.get("task_prefix")
                     or row.get("task_prefix") or "")
        seq = int(row.get("seq") or 0)
        if not seq:
            continue
        lo, hi = groups.get(prefix, (seq, seq))
        groups[prefix] = (min(lo, seq), max(hi, seq))
    return [{"task_prefix": prefix, "seq_start": lo, "seq_end": hi}
            for prefix, (lo, hi) in sorted(groups.items())]


def _merge_covers(prior, new) -> list:
    """合并两次折叠的 covers（同 task_prefix 取区间并集）。"""
    groups: dict = {}
    for item in list(prior or ()) + list(new or ()):
        if not isinstance(item, dict):
            continue
        try:
            lo = int(item.get("seq_start", 0))
            hi = int(item.get("seq_end", 0))
        except (TypeError, ValueError):
            continue
        if lo <= 0 or hi < lo:
            continue
        prefix = str(item.get("task_prefix") or "")
        p_lo, p_hi = groups.get(prefix, (lo, hi))
        groups[prefix] = (min(p_lo, lo), max(p_hi, hi))
    return [{"task_prefix": prefix, "seq_start": lo, "seq_end": hi}
            for prefix, (lo, hi) in sorted(groups.items())]


def _merge_summary(prior: str, new: str, limit: int = 1200) -> str:
    """合并旧检查点摘要与新折叠摘要；优先保留新内容，空间足够时带旧摘要。"""
    prior = str(prior or "").strip()
    new = str(new or "").strip()
    if not prior:
        return new[:limit]
    if not new:
        return prior[:limit]
    if len(prior) + 1 + len(new) <= limit:
        return prior + "\n" + new
    room = max(0, limit - len(new) - 1)
    if room >= 80:
        return prior[:room].rstrip() + "\n" + new
    return new[:limit]


def _summarize_folded(rows: list, limit: int = 1200) -> str:
    """机械折叠摘要（无 LLM）：用户意图 + 单元状态/产物。"""
    intents: list = []
    units: list = []
    artifacts: list = []
    for row in rows:
        message = row.get("message") or {}
        content = str(message.get("content", ""))
        kind = str((row.get("lineage") or {}).get("kind")
                   or message.get("_t1_kind") or "")
        # A5：raw 工具/助手文本不是用户意图（避免折叠摘要把旧输出当指令）。
        if kind in ("assistant_text", "tool_result"):
            continue
        # 2026-12-24：DAG 快照不是用户意图（pinned 原样保留，不进摘要）
        if message.get("_dag"):
            continue
        if message.get("role") == "user" and not message.get("_checkpoint"):
            text = " ".join(content.split())
            if text and text not in intents:
                intents.append(text[:160])
            continue
        if message.get("role") != "assistant" or not message.get("_unit_id"):
            continue
        unit_id = str(message.get("_unit_id"))
        status = ""
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("[单元 ") and "状态：" in line:
                status = line.split("状态：", 1)[-1]
            elif line.startswith("产物："):
                for path in line[len("产物："):].split("、"):
                    path = path.strip()
                    if path and path not in artifacts:
                        artifacts.append(path)
        units.append(f"{unit_id}:{status or 'ok'}")
    lines = [f"[折叠摘要] 已折叠 {len(rows)} 条消息"]
    if intents:
        lines.append("用户意图：" + "；".join(intents[-3:]))
    if units:
        lines.append("单元：" + "；".join(units[-8:]))
    if artifacts:
        lines.append("产物：" + "、".join(artifacts[-8:]))
    return "\n".join(lines)[:limit]


def _unit_summary_fields(line: str) -> tuple:
    """从 unit summary 首行提取 (status, domain)。"""
    text = str(line or "")
    status = ""
    if "状态：" in text:
        tail = text.split("状态：", 1)[1].strip()
        status = tail.split()[0] if tail else ""
    domain = ""
    if text.startswith("[单元 ") and " · " in text:
        domain = text.split(" · ", 1)[1].split("]", 1)[0].strip()
    return status, domain


def render_t1_view(messages, *, unit_header_policy: str = "non_ok",
                   raw_labels: bool = True) -> list:
    """T1 视图：raw 轻量标签 + raw 单元的 header（一行）。

    - raw 单元：summary 不注入，按 policy 用首行 header 代替（non_ok 默认只给
      失败/verify）；header 插在该单元首条 raw 之前，保持时间序可读；
    - summary-only 单元：保留完整 summary（当前 T1 摘要流兼容）；
    - `assistant_text` → `[上轮助手] `，`tool_result` → `[工具结果] `；
      `user_turn` 不加标签。内部键由 provider 层剥除。
    """
    policy = str(unit_header_policy or "non_ok")
    summaries: dict = {}
    raw_units: set = set()
    for message in messages or ():
        kind = str(message.get("_t1_kind") or "")
        unit_id = str(message.get("_unit_id") or "")
        if not unit_id:
            continue
        if kind == "unit_summary":
            summaries[unit_id] = str(message.get("content") or "")
        elif kind in ("assistant_text", "tool_result"):
            raw_units.add(unit_id)
    headers: dict = {}
    if policy != "off":
        for unit_id in raw_units:
            first = str(summaries.get(unit_id) or "").splitlines()
            if not first:
                continue
            status, domain = _unit_summary_fields(first[0])
            if (policy == "all"
                    or status != "ok" or domain == "verify"):
                headers[unit_id] = first[0]
    out: list = []
    emitted: set = set()
    for message in messages or ():
        kind = str(message.get("_t1_kind") or "")
        unit_id = str(message.get("_unit_id") or "")
        if kind == "unit_summary":
            if unit_id in raw_units:
                continue
            out.append(dict(message))
            continue
        if (kind in ("assistant_text", "tool_result") and unit_id
                and unit_id in headers and unit_id not in emitted):
            out.append({"role": "assistant", "content": headers[unit_id],
                        "_unit_id": unit_id, "_t1_kind": "unit_header"})
            emitted.add(unit_id)
        if raw_labels and kind == "assistant_text":
            out.append({**message, "content": "[上轮助手] " +
                        str(message.get("content") or "")})
        elif raw_labels and kind == "tool_result":
            out.append({**message, "content": "[工具结果] " +
                        str(message.get("content") or "")})
        else:
            out.append(dict(message))
    return out


def _rows_to_messages(rows: list, *, include_summaries: bool = True) -> list:
    """message 行 → 投影消息（含 _t1_kind/_unit_id；默认 raw 优先于 summary）。"""
    raw_units: set = set()
    if not include_summaries:
        for row in rows or ():
            if row.get("kind") != "message":
                continue
            lineage = row.get("lineage") or {}
            if str(lineage.get("kind") or "") in ("assistant_text", "tool_result"):
                unit_id = str(lineage.get("unit_id") or "")
                if unit_id:
                    raw_units.add(unit_id)
    out: list = []
    for row in rows or ():
        if row.get("kind") != "message":
            continue
        message = row.get("message")
        if not isinstance(message, dict):
            continue
        lineage = row.get("lineage") or {}
        kind = str(lineage.get("kind") or "")
        unit_id = str(lineage.get("unit_id") or "")
        if (kind == "unit_summary" and not include_summaries
                and unit_id and unit_id in raw_units):
            continue
        projected = dict(message)
        if kind:
            projected.setdefault("_t1_kind", kind)
        if unit_id:
            projected.setdefault("_unit_id", unit_id)
        out.append(projected)
    return out


def render_dag_messages(frags, *, round_id: str = "", settled_at: str = "",
                        revision: int = 1, goal_limit: int = 80) -> list:
    """DAG 编排快照 → 稳定前缀消息（pinned；不折不压；append-only 数据源）。

    格式：`[DAG 编排 <round_id> · 第<revision>版 · <settled_at>]`
    + 每碎片一行 `- <fragment_id> · <domain> · deps=<a、b|无> · <目标节选>`。
    """
    items = [f for f in (frags or ()) if isinstance(f, dict)]
    header = (f"[DAG 编排 {round_id or 'r?'} · 第{int(revision or 1)}版 · "
              f"{settled_at or '-'}]")
    lines = [header]
    for f in items:
        fid = str(f.get("fragment_id") or "")
        if not fid:
            continue
        deps = [str(d) for d in (f.get("deps") or ()) if str(d)]
        text = " ".join(str(f.get("text") or "").split())[
            :max(0, int(goal_limit or 80))]
        domain = str(f.get("domain") or "")
        line = f"- {fid} · {domain} · deps={'、'.join(deps) or '无'}"
        if text:
            line += f" · {text}"
        lines.append(line)
    if len(lines) <= 1:
        return []
    return [{"role": "user", "content": "\n".join(lines),
             "_pinned": True, "_dag": True}]


def _compress_messages(messages: list, *, keep_tokens: int = 16384,
                       estimator=None) -> tuple:
    """checkpoint 边界折叠：机械摘要 + pinned + 最近 keep（不删原文）。"""
    if estimator is None:
        from wuxing.context_preview import estimate_tokens as estimator
    msgs = [dict(m) for m in (messages or ()) if isinstance(m, dict)]
    synthetic = [{"message": m,
                  "lineage": {"kind": str(m.get("_t1_kind") or ""),
                              "unit_id": str(m.get("_unit_id") or "")}}
                 for m in msgs]
    summary = _summarize_folded(synthetic)
    head = {"role": "user", "content": f"[会话检查点]\n{summary}",
            "_checkpoint": True}
    pinned = [m for m in msgs
              if m.get("_pinned") or m.get("_pinned_ledger")]
    rest = [m for m in msgs
            if not (m.get("_pinned") or m.get("_pinned_ledger"))
            and not m.get("_checkpoint")]
    kept: list = []
    total = 0
    keep = max(0, int(keep_tokens or 0))
    for m in reversed(rest):
        size = int(estimator(str(m.get("content", ""))) or 0)
        if total + size > keep:
            break
        kept.append(m)
        total += size
    kept.reverse()
    return [head] + pinned + kept, total


class SessionTranscript:
    def __init__(self, path, *, session_id: str):
        self.path = pathlib.Path(path)
        self.session_id = str(session_id)
        self._lock = lock_for(self.path)
        self._seq = self._last_seq()

    def _rows_unlocked(self) -> list:
        if not self.path.is_file():
            return []
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return []
        rows = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (not isinstance(row, dict)
                    or str(row.get("session_id") or "") != self.session_id):
                continue
            rows.append(row)
        return rows

    def _last_seq(self) -> int:
        with self._lock:
            rows = self._rows_unlocked()
        return max((int(r.get("seq") or 0) for r in rows), default=0)

    def _append(self, row: dict) -> int:
        with self._lock:
            # G8 并行纪律：seq 在锁内从文件重算（多实例同路径不撞号）
            rows = self._rows_unlocked()
            on_disk = max((int(r.get("seq") or 0) for r in rows), default=0)
            self._seq = max(self._seq, on_disk) + 1
            row = {**row, "seq": self._seq, "session_id": self.session_id}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            return self._seq

    def append_message(self, message: dict, *, lineage=None) -> int:
        if not isinstance(message, dict) or not message.get("role"):
            raise ValueError("message 必须是含 role 的 dict")
        if "content" not in message:
            raise ValueError("message 缺 content")
        return self._append({
            "kind": "message",
            "schema_version": SCHEMA_VERSION,
            "lineage": _clean_lineage(lineage),
            "message": dict(message),
        })

    def append_user_turn(self, text) -> int:
        """追加一个用户轮次；首条用户消息标记 `_pinned`（初始任务稳定层）。

        `_pinned` 只用于投影裁剪保护，provider 入参前由 runner 剥除。
        """
        body = str(text or "")
        if not body.strip():
            raise ValueError("用户轮次不能为空")
        message = {"role": "user", "content": body}
        if not self.messages():
            message["_pinned"] = True
        return self.append_message(message)

    def append_checkpoint(self, summary: str, *,
                          first_kept_seq: int = 0,
                          covers=None) -> int:
        if not str(summary or "").strip():
            raise ValueError("checkpoint summary 不能为空")
        fields: dict = {}
        items: list = []
        for item in covers or ():
            if not isinstance(item, dict):
                continue
            try:
                lo = int(item.get("seq_start", 0))
                hi = int(item.get("seq_end", 0))
            except (TypeError, ValueError):
                continue
            if lo <= 0 or hi < lo:
                continue
            items.append({"task_prefix": str(item.get("task_prefix") or ""),
                          "seq_start": lo, "seq_end": hi})
        if items:
            fields["covers"] = items
        return self._append({
            "kind": "checkpoint",
            "schema_version": SCHEMA_VERSION,
            "summary": str(summary),
            "first_kept_seq": max(0, int(first_kept_seq)),
            **fields,
        })

    def last_seq(self) -> int:
        """当前会话 T1 最大 seq（波次水位/测试用）。"""
        return self._last_seq()

    def visible_range(self, watermark=None) -> tuple:
        """当前 T1 可见区间 (checkpoint_start, watermark)；无 checkpoint 为 (0, end)。"""
        rows = self.rows()
        end = self.last_seq() if watermark is None else int(watermark)
        rows = [r for r in rows if int(r.get("seq") or 0) <= end]
        checkpoint = None
        for row in rows:
            if row.get("kind") == "checkpoint":
                checkpoint = row
        start = (max(0, int(checkpoint.get("first_kept_seq") or 0))
                 if checkpoint is not None else 0)
        return start, end

    def chars_in_range(self, *ranges) -> int:
        """指定 seq 区间集合的内容字符数（L1 ref 的 chars 由 T1 计算）。"""
        wanted: set = set()
        for lo, hi in ranges or ():
            lo, hi = int(lo), int(hi)
            if hi < lo:
                continue
            wanted.update(range(lo, hi + 1))
        if not wanted:
            return 0
        return sum(
            len(str((row.get("message") or {}).get("content", "")))
            for row in self.rows()
            if row.get("kind") == "message"
            and int(row.get("seq") or 0) in wanted)

    def rows(self) -> list:
        with self._lock:
            return self._rows_unlocked()

    def initial_task(self) -> str:
        """会话首条用户轮次（TaskHeader 稳定源；checkpoint/raw 不影响）。"""
        for row in self.rows():
            if row.get("kind") != "message":
                continue
            message = row.get("message")
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            kind = str((row.get("lineage") or {}).get("kind") or "")
            if kind and kind != "user_turn":
                continue
            return str(message.get("content") or "")
        return ""

    def ensure_checkpoint(self, *, max_chars: int = 0, keep_chars: int = 0,
                          max_tokens: int = 0, keep_tokens: int = 0,
                          estimator=None) -> int | None:
        """超过阈值时折叠旧消息为单检查点（保留最近 keep + 常驻层）。

        char 模式（max_chars/keep_chars）保留兼容；token 模式
        （max_tokens/keep_tokens）用于 P3/A5 的窗口驱动折叠。
        返回 checkpoint seq；未触发/无可折叠内容返回 None。
        """
        token_mode = int(max_tokens or 0) > 0
        if token_mode:
            if estimator is None:
                from wuxing.context_preview import estimate_tokens
                estimator = estimate_tokens

            def _size(message):
                return int(estimator(str(message.get("content", ""))) or 0)
            threshold = int(max_tokens or 0)
            keep = max(0, int(keep_tokens or 0))
        else:
            def _size(message):
                return len(str(message.get("content", "")))
            threshold = int(max_chars or 0)
            keep = max(0, int(keep_chars or 0))
        if threshold <= 0:
            return None
        rows = self.rows()
        messages = [r for r in rows if r.get("kind") == "message"
                    and isinstance(r.get("message"), dict)]
        # 2026-12-06：阈值按「投影视图」计量——已折叠消息不再计入，否则
        # raw transcript 持续增长会让同一 first_kept 反复折叠（64k flash 12 次）。
        last_cp = None
        for row in rows:
            if row.get("kind") == "checkpoint":
                last_cp = row
        first_kept = (int(last_cp.get("first_kept_seq") or 0)
                      if last_cp is not None else 0)

        def _visible(row) -> bool:
            message = row.get("message") or {}
            return (int(row.get("seq") or 0) >= first_kept
                    or bool(message.get("_pinned"))
                    or bool(message.get("_pinned_ledger")))

        visible = [r for r in messages if _visible(r)]
        summary_size = (_size({"content": str(last_cp.get("summary") or "")})
                        if last_cp is not None else 0)
        total = summary_size + sum(
            _size(r.get("message") or {}) for r in visible)
        if total <= threshold:
            return None
        oldest_kept = None
        kept_chars = 0
        for row in reversed(visible):
            message = row.get("message") or {}
            if message.get("_pinned") or message.get("_pinned_ledger"):
                continue
            size = _size(message)
            if kept_chars < keep:
                kept_chars += size
                oldest_kept = int(row.get("seq") or 0)
                continue
            break
        if oldest_kept is None:
            return None
        old_rows = [r for r in visible
                    if int(r.get("seq") or 0) < oldest_kept
                    and not ((r.get("message") or {}).get("_pinned")
                             or (r.get("message") or {}).get("_pinned_ledger"))]
        if not old_rows:
            return None
        summary = _summarize_folded(old_rows)
        covers = _covers_for_rows(old_rows)
        if last_cp is not None:
            summary = _merge_summary(
                str(last_cp.get("summary") or ""), summary)
            covers = _merge_covers(last_cp.get("covers") or (), covers)
        return self.append_checkpoint(
            summary, first_kept_seq=oldest_kept, covers=covers)

    def _projected(self, *, watermark=None, include_summaries=False) -> list:
        """按 watermark + checkpoint 投影；默认 raw 优先于同 unit 的 summary。"""
        rows = self.rows()
        if watermark is not None:
            limit = int(watermark)
            rows = [r for r in rows if int(r.get("seq") or 0) <= limit]
        raw_units: set = set()
        if not include_summaries:
            for row in rows:
                if row.get("kind") != "message":
                    continue
                lineage = row.get("lineage") or {}
                if str(lineage.get("kind") or "") in (
                        "assistant_text", "tool_result"):
                    unit_id = str(lineage.get("unit_id") or "")
                    if unit_id:
                        raw_units.add(unit_id)

        def _message(row):
            message = row.get("message")
            if not isinstance(message, dict):
                return None
            lineage = row.get("lineage") or {}
            kind = str(lineage.get("kind") or "")
            unit_id = str(lineage.get("unit_id") or "")
            if (kind == "unit_summary" and not include_summaries
                    and unit_id and unit_id in raw_units):
                return None
            out = dict(message)
            if kind:
                out.setdefault("_t1_kind", kind)
            if unit_id:
                out.setdefault("_unit_id", unit_id)
            return out

        checkpoint_idx = -1
        for idx, row in enumerate(rows):
            if row.get("kind") == "checkpoint":
                checkpoint_idx = idx
        if checkpoint_idx < 0:
            out = []
            for row in rows:
                if row.get("kind") != "message":
                    continue
                message = _message(row)
                if message is not None:
                    out.append(message)
            return out
        checkpoint = rows[checkpoint_idx]
        first_kept = max(0, int(checkpoint.get("first_kept_seq") or 0))
        out = [{
            "role": "user",
            "content": f"[会话检查点]\n{checkpoint.get('summary') or ''}",
            "_checkpoint": True,
        }]
        for row in rows[:checkpoint_idx]:
            if row.get("kind") != "message":
                continue
            message = row.get("message") or {}
            if (int(row.get("seq") or 0) >= first_kept
                    or message.get("_pinned")
                    or message.get("_pinned_ledger")):
                projected = _message(row)
                if projected is not None:
                    out.append(projected)
        for row in rows[checkpoint_idx + 1:]:
            if row.get("kind") != "message":
                continue
            projected = _message(row)
            if projected is not None:
                out.append(projected)
        return out

    # ---- 2026-12-11 T1 逐轮冻结 + 两级压缩 ---------------------------------

    def _frozen_rows(self, kind: str) -> list:
        return [r for r in self.rows() if r.get("kind") == kind]

    def frozen_chunks(self) -> list:
        """已冻结轮块（append-only；含被全局压缩消费的旧块，原文可审计）。"""
        return self._frozen_rows("frozen_chunk")

    # ---- 2026-12-24 DAG 编排快照（稳定前缀 append-only；pinned 不折）------

    def dag_snapshots(self) -> list:
        """DAG 编排快照行（append-only；永不压缩、不丢弃）。"""
        return self._frozen_rows("dag_snapshot")

    def last_dag_hash(self) -> str:
        rows = self.dag_snapshots()
        return str(rows[-1].get("dag_hash") or "") if rows else ""

    def append_dag_snapshot(self, *, frags, round_id: str = "",
                            settled_at: str = "",
                            task_id: str = "") -> dict | None:
        """DAG 确定/重排时追加快照；同一 DAG（同 hash）不重复追加。"""
        import hashlib

        revision = len(self.dag_snapshots()) + 1
        messages = render_dag_messages(
            frags, round_id=round_id, settled_at=settled_at,
            revision=revision)
        if not messages:
            return None
        payload = json.dumps(
            [{"fragment_id": str(f.get("fragment_id") or ""),
              "domain": str(f.get("domain") or ""),
              "deps": [str(d) for d in (f.get("deps") or ())],
              "text": " ".join(str(f.get("text") or "").split())[:80]}
             for f in (frags or ()) if isinstance(f, dict)],
            ensure_ascii=False, sort_keys=True)
        dag_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        if dag_hash == self.last_dag_hash():
            return None
        chars = len(str(messages[0].get("content", "")))
        seq = self._append({
            "kind": "dag_snapshot",
            "schema_version": SCHEMA_VERSION,
            "round_id": str(round_id or ""),
            "task_id": str(task_id or ""),
            "settled_at": str(settled_at or ""),
            "revision": revision,
            "dag_hash": dag_hash,
            "messages": messages,
            "chars": chars,
        })
        return {"seq": seq, "round_id": str(round_id or ""),
                "revision": revision, "dag_hash": dag_hash,
                "chars": chars, "messages": messages}

    def stable_prefix(self) -> list:
        """稳定前缀视图：最近 frozen_compaction + 其后按 seq 交错的
        dag_snapshot / frozen_chunk 行消息（append-only 单一流）。"""
        rows = self.rows()
        compaction = None
        for row in rows:
            if row.get("kind") == "frozen_compaction":
                compaction = row
        out: list = []
        through = 0
        if compaction is not None:
            out = [dict(m) for m in (compaction.get("messages") or [])
                   if isinstance(m, dict)]
            through = int(compaction.get("through_seq") or 0)
        for row in rows:
            if row.get("kind") not in ("dag_snapshot", "frozen_chunk"):
                continue
            if int(row.get("seq") or 0) <= through:
                continue
            out.extend(dict(m) for m in (row.get("messages") or [])
                       if isinstance(m, dict))
        return out

    def frozen_boundary_seq(self) -> int:
        """已冻结/已全局压缩覆盖的最后 message seq（当前未冻结行 = seq > 该值）。"""
        chunk_max = max((int(r.get("seq_end") or 0)
                         for r in self.frozen_chunks()), default=0)
        comp_max = 0
        for row in self.rows():
            if row.get("kind") == "frozen_compaction":
                comp_max = max(comp_max,
                               int(row.get("through_message_seq") or 0))
        return max(chunk_max, comp_max)

    def frozen_prefix(self) -> list:
        """冻结前缀视图：最近一次 frozen_compaction + 其后的 frozen_chunk。"""
        rows = self.rows()
        compaction = None
        for row in rows:
            if row.get("kind") == "frozen_compaction":
                compaction = row
        out: list = []
        through = 0
        if compaction is not None:
            out = [dict(m) for m in (compaction.get("messages") or [])
                   if isinstance(m, dict)]
            through = int(compaction.get("through_seq") or 0)
        for row in rows:
            if row.get("kind") != "frozen_chunk":
                continue
            if int(row.get("seq") or 0) <= through:
                continue
            out.extend(dict(m) for m in (row.get("messages") or [])
                       if isinstance(m, dict))
        return out

    def current_messages(self, *, include_summaries: bool = True,
                         watermark=None) -> list:
        """当前未冻结轮的消息（冻结边界之后的原始 message 行投影）。"""
        boundary = self.frozen_boundary_seq()
        limit = None if watermark is None else int(watermark)
        rows = [r for r in self.rows()
                if r.get("kind") == "message"
                and int(r.get("seq") or 0) > boundary
                and (limit is None or int(r.get("seq") or 0) <= limit)]
        return _rows_to_messages(rows, include_summaries=include_summaries)

    def freeze_round(self, *, task_id: str = "",
                     unit_header_policy: str = "non_ok",
                     raw_labels: bool = True,
                     threshold_tokens: int = 50000,
                     keep_tokens: int = 16384,
                     estimator=None) -> dict | None:
        """冻结当前轮 T1：渲染 → 计量 →（≥阈值）只压缩本轮 → 追加 frozen_chunk。

        - 只处理冻结边界之后的 message 行（过去冻结块不重渲染/不改写）；
        - 压缩沿用 checkpoint 边界折叠（机械摘要 + keep + pinned；T1 原始行零删除）；
        - threshold_tokens 常开（不提供 0=关闭语义）。
        """
        import hashlib

        boundary = self.frozen_boundary_seq()
        rows = [r for r in self.rows()
                if r.get("kind") == "message"
                and int(r.get("seq") or 0) > boundary]
        if not rows:
            return None
        if estimator is None:
            from wuxing.context_preview import estimate_tokens as estimator
        messages = _rows_to_messages(rows, include_summaries=True)
        messages = render_t1_view(messages,
                                  unit_header_policy=unit_header_policy,
                                  raw_labels=raw_labels)
        tokens_before = sum(int(estimator(str(m.get("content", ""))) or 0)
                            for m in messages)
        compressed = False
        out_messages = messages
        try:
            thr = int(threshold_tokens or 0)
            keep = max(0, int(keep_tokens or 0))
        except (TypeError, ValueError):
            thr, keep = 50000, 16384
        if thr > 0 and tokens_before >= thr:
            out_messages, _after = _compress_messages(
                messages, keep_tokens=keep, estimator=estimator)
            compressed = True
        tokens_after = sum(int(estimator(str(m.get("content", ""))) or 0)
                           for m in out_messages)
        round_seq = 0
        for r in rows:
            m = r.get("message") or {}
            kind = str((r.get("lineage") or {}).get("kind") or "")
            if m.get("role") == "user" and kind in ("", "user_turn"):
                round_seq = int(r.get("seq") or 0)
        round_id = f"r{round_seq}" if round_seq else (task_id or "r0")
        digest = hashlib.sha256(json.dumps(
            out_messages, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        seq = self._append({
            "kind": "frozen_chunk",
            "schema_version": SCHEMA_VERSION,
            "round_id": round_id,
            "task_id": str(task_id or ""),
            "seq_start": int(rows[0].get("seq") or 0),
            "seq_end": int(rows[-1].get("seq") or 0),
            "messages": out_messages,
            "hash": digest,
            "compressed": compressed,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
        })
        return {"seq": seq, "round_id": round_id, "compressed": compressed,
                "tokens_before": tokens_before, "tokens_after": tokens_after,
                "hash": digest,
                "seq_start": int(rows[0].get("seq") or 0),
                "seq_end": int(rows[-1].get("seq") or 0)}

    def compact_frozen_chunks(self, *, keep_tokens: int = 16384,
                              force: bool = False, max_tokens: int = 0,
                              include_current: bool = False,
                              estimator=None) -> dict | None:
        """T2 全局大幅度压缩：折叠冻结前缀（include_current 时含当前轮）。

        允许改写冻结视图（唯一例外），T1 原始 message 行零删除。
        """
        import hashlib

        chunks = self.frozen_chunks()
        current = (self.current_messages(include_summaries=True)
                   if include_current else [])
        if not chunks and not current:
            return None
        if estimator is None:
            from wuxing.context_preview import estimate_tokens as estimator
        flat = ([dict(m) for m in self.stable_prefix()]
                + [dict(m) for m in current])
        tokens_before = sum(int(estimator(str(m.get("content", ""))) or 0)
                            for m in flat)
        if not force and tokens_before <= max(0, int(max_tokens or 0)):
            return None
        out, _after = _compress_messages(
            flat, keep_tokens=max(0, int(keep_tokens or 0)),
            estimator=estimator)
        tokens_after = sum(int(estimator(str(m.get("content", ""))) or 0)
                           for m in out)
        through = max(
            (int(r.get("seq") or 0) for r in self.rows()
             if r.get("kind") in ("frozen_chunk", "dag_snapshot")),
            default=0)
        msg_rows = [r for r in self.rows() if r.get("kind") == "message"]
        through_msg = (max((int(r.get("seq") or 0) for r in msg_rows),
                           default=0) if current
                       else self.frozen_boundary_seq())
        digest = hashlib.sha256(json.dumps(
            out, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        seq = self._append({
            "kind": "frozen_compaction",
            "schema_version": SCHEMA_VERSION,
            "through_seq": through,
            "through_message_seq": through_msg,
            "messages": out,
            "hash": digest,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
        })
        return {"seq": seq, "through_seq": through,
                "through_message_seq": through_msg,
                "tokens_before": tokens_before, "tokens_after": tokens_after,
                "hash": digest, "folded_messages": len(flat)}

    def messages(self, max_chars: int = 0, *, watermark=None,
                 include_summaries: bool = False) -> list:
        """按 checkpoint + watermark 投影：最新 checkpoint + 保留消息。

        max_chars > 0 时保留尾部（最近优先），但 checkpoint 与 `_pinned`
        消息永不淘汰（初始任务稳定层）。默认 raw > summary：同一 unit 在可见
        区间有原始消息时不注入该 unit 的 summary；closure/冲突检测用
        `include_summaries=True` 单独读取。
        """
        out = _apply_side_authority(self._projected(
            watermark=watermark, include_summaries=include_summaries))
        limit = int(max_chars or 0)
        if limit <= 0:
            return out
        total = sum(len(str(m.get("content", ""))) for m in out)
        if total <= limit:
            return out
        head = out[0] if out and out[0].get("_checkpoint") else None
        body = out[1:] if head is not None else out
        pinned = [m for m in body if m.get("_pinned") or m.get("_pinned_ledger")]
        rest = [m for m in body
                if not (m.get("_pinned") or m.get("_pinned_ledger"))]
        base = sum(len(str(m.get("content", ""))) for m in pinned)
        if head is not None:
            base += len(str(head.get("content", "")))
        kept: list = []
        for message in reversed(rest):
            size = len(str(message.get("content", "")))
            if base + size > limit:
                break
            kept.append(message)
            base += size
        kept.reverse()
        return ([head] if head is not None else []) + pinned + kept


def render_unit_summary(*, unit_id: str, domain: str, status: str,
                        artifacts=(), deliverables=(), reply: str = "",
                        verdict_fail: bool = False, failure_class: str = "",
                        error: str = "", logs=(), attempts: int = 0,
                        reply_limit: int | None = None,
                        tool_ref_limit: int | None = None) -> dict:
    """单元结束 → 一条 assistant 消息（结果摘要 + 产物 + 工具引用）。"""
    lines = [f"[单元 {unit_id} · {domain}] 状态：{status}"]
    paths = []
    for path in list(artifacts or ()) + list(deliverables or ()):
        value = str(path or "")
        if value and value not in paths:
            paths.append(value)
    if paths:
        lines.append("产物：" + "、".join(paths))
    if verdict_fail:
        lines.append("验收：不通过")
    if failure_class:
        lines.append("失败分类：" + str(failure_class))
    if error:
        lines.append("错误：" + str(error)[:200])
    if attempts:
        lines.append(f"尝试：{int(attempts)} 次")
    text = " ".join(str(reply or "").split())
    reply_cap = (int(reply_limit) if reply_limit is not None
                 else _UNIT_SUMMARY_MAX_CHARS)
    if text:
        lines.append("结论：" + text[:max(0, reply_cap)])
    if (status in ("failed", "cancelled") or failure_class
            or verdict_fail):
        from wuxing.failure_context import next_step_for
        key = failure_class
        if not key and verdict_fail:
            key = "contract"
        lines.append("下一步：" + next_step_for(key))
    refs = [" ".join(str(x).split())[:_TOOL_REF_CHARS]
            for x in (logs or ()) if str(x).startswith("[tool")]
    if refs:
        ref_cap = (int(tool_ref_limit) if tool_ref_limit is not None
                   else _TOOL_REF_MAX)
        lines.append("工具（新→旧）：")
        for ref in list(reversed(refs))[:max(0, ref_cap)]:
            lines.append("- " + ref)
    return {"role": "assistant", "content": "\n".join(lines),
            "_unit_id": str(unit_id), "_domain": str(domain)}


def append_unit_summary(transcript, *, lineage=None, **kwargs):
    """T1 追加单元收口；transcript=None 或写入失败返回 None（调用方留痕）。"""
    if transcript is None:
        return None
    return transcript.append_message(render_unit_summary(**kwargs),
                                     lineage=lineage)
