"""持续 transcript：append-only JSONL + content_ref（设计 v0.2 §3）。"""
from __future__ import annotations

import json
import pathlib
import time
import uuid

from wuxing.filelock import lock_for


class TranscriptStore:
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def read(self) -> list[dict]:
        if not self.path.is_file():
            return []
        rows = []
        with lock_for(self.path):
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
        return rows

    def _last_seq_unlocked(self) -> int:
        if not self.path.is_file():
            return 0
        last = 0
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                last = max(last, int(row.get("seq") or 0))
        return last

    def last_seq(self) -> int:
        with lock_for(self.path):
            return self._last_seq_unlocked()

    def append(self, kind: str, **fields) -> int:
        with lock_for(self.path):
            seq = self._last_seq_unlocked() + 1
            row = {"seq": seq, "kind": str(kind), "ts": round(time.time(), 3),
                   **fields}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return seq

    def write_content(self, text, *, name: str = "content.txt") -> str:
        safe = pathlib.Path(str(name)).name or "content.txt"
        with lock_for(self.path):
            seq = self._last_seq_unlocked() + 1
            target = (self.path.parent / "content"
                      / f"{seq}-{uuid.uuid4().hex[:8]}-{safe}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(text), encoding="utf-8")
        return str(target.relative_to(self.path.parent))

    def read_content(self, ref: str) -> str:
        base = self.path.parent.resolve()
        target = (base / str(ref)).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"content_ref 越界：{ref}")
        return target.read_text(encoding="utf-8")


CONTENT_PREVIEW_CHARS = 500
CONTENT_REF_THRESHOLD = 4000
SUMMARY_MAX_ENTRIES = 60
SUMMARY_KEEP_ENTRIES = 20
SUMMARY_TOKEN_BUDGET = 20000


class TranscriptRecorder:
    """运行态 transcript 写入器（append-only；失败不阻断任务）。"""

    def __init__(self, store: TranscriptStore, task_id: str, *, trace=None,
                 content_threshold: int = CONTENT_REF_THRESHOLD):
        self.store = store
        self.task_id = str(task_id)
        self.trace = trace
        self.content_threshold = max(1, int(content_threshold))
        self._last_phase = ""
        self._task_written = False
        # 4B-3：最近一次机械摘要（供 LLM 影子调用；无摘要时为 None）
        self.last_summary = None

    def _append(self, kind: str, **fields) -> int:
        try:
            return self.store.append(kind, task_id=self.task_id, **fields)
        except OSError as exc:
            # transcript 是状态源，但写入失败不阻断任务（trace 留痕）
            if self.trace is not None:
                try:
                    self.trace.log("transcript_error", "", "",
                                   kind=kind, error=f"{type(exc).__name__}: {exc}")
                except Exception:
                    # trace 自身失败 → 静默（transcript 错误已无法进一步上报）
                    pass
            return 0

    def _text_fields(self, text, *, name: str) -> dict:
        s = str(text or "")
        if len(s) > self.content_threshold:
            ref = self.store.write_content(s, name=name)
            return {"text": s[:CONTENT_PREVIEW_CHARS], "content_ref": ref,
                    "chars": len(s)}
        return {"text": s, "chars": len(s)}

    def task(self, *, text, fingerprint, workspace, mode) -> None:
        if self._task_written:
            return
        fp = str(fingerprint or "")
        if fp and any(
            r.get("kind") == "task"
            and str(r.get("fingerprint") or "") == fp
            for r in self.store.read()
        ):
            # 同任务谱系已有 task 头（多 run 复用同一文件）——不重复写
            self._task_written = True
            return
        self._task_written = True
        self._append("task", text=str(text or ""), fingerprint=fp,
                     workspace=str(workspace or ""), mode=str(mode or ""))

    def phase(self, phase: str) -> None:
        p = str(phase or "")
        if not p or p == self._last_phase:
            return
        self._last_phase = p
        self._append("phase", phase=p)

    def unit_start(self, *, unit_id, domain, goal, deps=(), deliverables=(),
                   profile="", phase="") -> None:
        self._append("unit_start", unit_id=str(unit_id), domain=str(domain),
                     goal=str(goal or "")[:2000], deps=list(deps or ()),
                     deliverables=list(deliverables or ()),
                     profile=str(profile or ""),
                     phase=str(phase or self._last_phase))

    def assistant(self, *, unit_id, round, text, tool_calls=()) -> None:
        fields = self._text_fields(text, name=f"{unit_id}-r{round}-assistant.txt")
        self._append("assistant", unit_id=str(unit_id), round=int(round),
                     tool_calls=[{
                         "name": str(c.get("name", "")),
                         "arguments": dict(c.get("arguments") or {}),
                     } for c in (tool_calls or ()) if isinstance(c, dict)],
                     **fields)

    def tool_result(self, *, unit_id, round, call_id, tool, status,
                    content="", error="", latency_ms=0) -> None:
        fields = self._text_fields(
            content, name=f"{unit_id}-r{round}-{tool}.txt")
        self._append("tool_result", unit_id=str(unit_id), round=int(round),
                     call_id=str(call_id), tool=str(tool), status=str(status),
                     error=str(error or "")[:2000], latency_ms=int(latency_ms),
                     **fields)

    def unit_end(self, *, unit_id, status, artifacts=(), evidence=(),
                 verdict="", failure_class="", error="") -> None:
        self._append("unit_end", unit_id=str(unit_id), status=str(status),
                     artifacts=list(artifacts or ()),
                     evidence=list(evidence or ()),
                     verdict=str(verdict or ""),
                     failure_class=str(failure_class or ""),
                     error=str(error or "")[:2000])

    def wave(self, *, wave_id, ready_ids, deps, t1_watermark,
             l2_sources=(), limit=0) -> int:
        """A4：波次开始冻结快照（同波所有单元共用 t1_watermark）。"""
        return self._append("wave", wave_id=str(wave_id),
                            ready_ids=list(ready_ids or ()),
                            deps=dict(deps or {}),
                            t1_watermark=int(t1_watermark or 0),
                            l2_sources=list(l2_sources or ()),
                            limit=int(limit or 0))

    def wave_end(self, *, wave_id, results, recheck) -> int:
        """A4：波末结果 + 复检（A5 提交 T1 后写）。"""
        return self._append("wave_end", wave_id=str(wave_id),
                            results=list(results or ()),
                            recheck=dict(recheck or {}))

    def unit_t1(self, *, wave_id, unit_id, topo_index, messages) -> int:
        """A5：波末 T1 提交前的 durable 缓冲（崩溃重放）。"""
        return self._append("unit_t1", wave_id=str(wave_id),
                            unit_id=str(unit_id),
                            topo_index=int(topo_index or 0),
                            messages=list(messages or ()))

    def plan(self, *, plan_id, artifact="", summary="", unit_id="") -> None:
        fields = self._text_fields(summary, name=f"{plan_id}-plan.txt")
        self._append("plan", plan_id=str(plan_id),
                     artifact=str(artifact or ""),
                     unit_id=str(unit_id or plan_id), **fields)

    def closure(self, *, closure_id, depth="", acceptance=0, conflicts=(),
                main_text="") -> int:
        """T2 旁路台账：任务收口 + 主/旁路冲突标记（只记录，不裁决）。"""
        fields = self._text_fields(main_text,
                                   name=f"{closure_id}-closure.txt")
        return self._append(
            "closure", closure_id=str(closure_id), depth=str(depth or ""),
            acceptance=int(acceptance or 0),
            conflicts=list(conflicts or ()), **fields)

    def summary(self, *, seq_from, seq_to, text, source="", prefix="",
                index_gap=None) -> int:
        fields = {}
        if prefix:
            fields["task_prefix"] = str(prefix)
        if index_gap:
            fields["index_gap"] = [list(rng) for rng in index_gap]
        return self._append("summary", range=[int(seq_from), int(seq_to)],
                            text=str(text or ""), source=str(source or ""),
                            **fields)

    def prefix_range(self, *, prefix, seq_start, seq_end, count=0, chars=0,
                     status="open", supersedes=(), unit_ids=()) -> int:
        """P3：T2 prefix 索引行（不复制正文；可回 T1 取原文）。"""
        return self._append(
            "prefix_range", task_prefix=str(prefix),
            seq_start=int(seq_start), seq_end=int(seq_end),
            count=int(count or 0), chars=int(chars or 0),
            status=str(status or "open"),
            supersedes=list(supersedes or ()),
            unit_ids=list(unit_ids or ()))

    def ensure_summary(self, *, max_entries: int = SUMMARY_MAX_ENTRIES,
                       keep_entries: int = SUMMARY_KEEP_ENTRIES,
                       token_budget: int = SUMMARY_TOKEN_BUDGET,
                       llm=None, apply_llm: bool = False,
                       unit_id: str = "", domain_id: str = ""):
        """超过条目/token 预算 → 写摘要；返回 seq 或 None。

        4B-3/最后一轮：apply_llm=True 且有 llm → 先尝试 LLM 摘要；成功则写入
        LLM 文本（source=llm），失败/空响应回落机械摘要（source=mechanical）。
        只写一条 summary，不产生重复区间。
        """
        self.last_summary = None
        from wuxing.context_preview import estimate_tokens
        from wuxing.transcript_summary import (
            apply_summaries,
            missing_seq_ranges,
            summarize_rows,
        )
        rows = self.store.read()
        if len(rows) <= keep_entries:
            return None
        active = apply_summaries(rows)
        total = sum(estimate_tokens(json.dumps(r, ensure_ascii=False))
                    for r in active)
        if len(active) <= max_entries and total <= token_budget:
            return None
        active_sorted = sorted(active, key=lambda r: int(r.get("seq") or 0))
        if len(active_sorted) <= keep_entries:
            return None
        cut_seq = int(active_sorted[-(keep_entries + 1)].get("seq") or 0)
        # P3（2026-12-06）：切点优先落在完整 unit_end 上——避免摘要区间结束在
        # 单元中间（保留区会留下半截单元）。无可用边界时保持原条目切点。
        for row in reversed(active_sorted):
            seq_i = int(row.get("seq") or 0)
            if seq_i > cut_seq:
                continue
            if row.get("kind") == "unit_end":
                cut_seq = seq_i
                break
        last_hi = 0
        for row in rows:
            if row.get("kind") != "summary":
                continue
            rng = row.get("range") or []
            if isinstance(rng, (list, tuple)) and len(rng) == 2:
                try:
                    last_hi = max(last_hi, int(rng[1]))
                except (TypeError, ValueError):
                    continue
        if cut_seq <= last_hi:
            return None
        lo = min(int(r.get("seq") or 0) for r in rows)
        gaps = missing_seq_ranges(rows, lo, cut_seq)
        text = summarize_rows(rows, lo, cut_seq, max_chars=1200)
        source = "mechanical"
        if apply_llm and llm is not None:
            from wuxing.transcript_summary import llm_summary_shadow
            out = llm_summary_shadow(
                llm, rows, seq_from=lo, seq_to=cut_seq, trace=self.trace,
                unit_id=unit_id, domain_id=domain_id,
                mechanical_chars=len(text), applied=True)
            if out.get("ok") and out.get("text"):
                text = str(out["text"])
                source = "llm"
        seq = self.summary(seq_from=lo, seq_to=cut_seq, text=text,
                           source=source, index_gap=gaps)
        self.last_summary = {"seq": seq, "range": [lo, cut_seq],
                             "text": text, "mechanical": source == "mechanical",
                             "source": source}
        return seq

    def request_context(self, *, reason, seq_from=0, seq_to=0, layer="") -> None:
        self._append("request_context", reason=str(reason or "")[:500],
                     seq_from=int(seq_from or 0), seq_to=int(seq_to or 0),
                     layer=str(layer or ""))
