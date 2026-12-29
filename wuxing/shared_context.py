"""碎片间缓存共享（2026-09-06 用户核心愿景——快准省的协作杠杆）。

L1 FileCache：产物内容注入缓存（一次读取+截断——多碎片重复读同一产物免 I/O）。
L3 SharedContext：任务级共享区——已完成碎片的三要素（有向增量——只注入后续碎片）：
  - deliverable_analysis：交付物分析（收口文本截断 500）
  - tool_sequence：任务实现的工具调用顺序（logs [tool] 行）
  - fingerprint：碎片特征值（fragment hash + 域——供循迹）
全部确定性提取（机制裁决——不依赖 LLM）；容量上限（防 prompt 膨胀）。
"""
import hashlib
import pathlib
import threading


class FileCache:
    """产物内容缓存（L1：read+截断——进程内确定性；脏读语义=快照约束）。

    B5（审查）：缓存原语拆分——get/put（纯内存，路径由调用方正确解析——
    原 read(path) 直接读盘：相对路径无 workspace 语义（读 CWD——依赖注入
    全部失效）；read 保留向后兼容（截断语义），新路径走 get/put。
    """

    def __init__(self, max_chars: int = 1000, max_entries: int = 64):
        self.max_chars = max_chars
        self.max_entries = max_entries
        self._cache = {}
        self._lock = threading.Lock()

    def get(self, path: str) -> str | None:
        """只读缓存（不读盘——由调用方解析路径后填充）。"""
        with self._lock:
            return self._cache.get(path)

    def put(self, path: str, content: str) -> None:
        """写入缓存（LRU 逐出——容量不无界）。"""
        with self._lock:
            if len(self._cache) >= self.max_entries and path not in self._cache:
                self._cache.pop(next(iter(self._cache)))
            self._cache[path] = content

    def invalidate(self, path: str) -> None:
        """失效单条目（写入边界调用——保持脏读快照语义的同时避免跨单元
        陈旧读；真测 REAL-4：单元重写产物后后续注入必须读新内容）。"""
        with self._lock:
            self._cache.pop(path, None)

    def read(self, path: str) -> str | None:
        """（back-compat）读盘+截断缓存——相对路径无 workspace 语义，新代码用 get/put。"""
        with self._lock:
            if path in self._cache:
                return self._cache[path]
        try:
            content = pathlib.Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # 读不到/解码失败 → None（共享文件跳过，不注入）
            return None
        if len(content) > self.max_chars:
            content = content[:self.max_chars] + "…"
        with self._lock:
            if len(self._cache) >= self.max_entries and path not in self._cache:
                self._cache.pop(next(iter(self._cache)))
            self._cache[path] = content
        return content

    def clear(self):
        with self._lock:
            self._cache = {}


class SharedContext:
    """任务级共享区（L3——三要素；有向增量：仅已完成碎片 → 后续碎片）。"""

    ANALYZE_LIMIT = 500
    MEMBER_LIMIT = 5

    def __init__(self, max_chars: int = 2048, scoring_enabled: bool = False):
        self.max_chars = max_chars
        self.scoring_enabled = bool(scoring_enabled)
        self._seq = 0        # 单调记录序号（时近信号；不依赖外部轮次）
        self._records = []   # [{fragment_id, domain, deliverable_analysis, tool_sequence, fingerprint}]
        self._lock = threading.Lock()

    def record(self, result, fragment_key: str, ws=None, *, deps=(),
               domain=None) -> dict | None:
        """碎片完成后记录三要素（确定性提取；失败碎片也记录——归因供循迹）。

        deps/domain：DAG 依赖与域（打分档用于依赖先验；默认档不读）。
        """
        if result is None:
            return None
        # 工具顺序（logs [tool] 行）
        PREFIXES = ("[tool]", "[tool:error]", "[guard]", "[warn]")
        seq = [l for l in (getattr(result, "logs", None) or [])
               if l.startswith(PREFIXES)]
        # 交付物分析：真实交付物或契约产物内容（截断）
        analysis = ""
        candidates = list(getattr(result, "deliverables", None) or []) + \
            [a.path for a in (getattr(result, "artifacts", None) or [])]
        if candidates and ws is not None:
            try:
                content = ws.read(candidates[0]) or ""
            except (OSError, UnicodeDecodeError, ValueError):
                # 二进制/不可读产物：分析留空，记录仍保留（不丢经验）
                content = ""
            analysis = content[:self.ANALYZE_LIMIT]
        rec = {
            "fragment_id": getattr(result, "unit_id", ""),
            "domain": str(domain or getattr(result, "domain_id", "")),
            "status": getattr(result, "status", ""),
            "deps": tuple(str(d) for d in (deps or ()) if str(d)),
            "deliverable_analysis": analysis,
            "tool_sequence": "\n".join(seq[-self.MEMBER_LIMIT:]),
            "fingerprint": {
                "fragment": fragment_key or "",
                "hash": hashlib.sha256((fragment_key or "").encode("utf-8")).hexdigest()[:8],
                "domain": getattr(result, "domain_id", ""),
                "status": getattr(result, "status", ""),
            },
            "deliverables": tuple(str(p) for p in (candidates or ())),
            "failure_class": str(getattr(result, "failure_class", "") or ""),
            "round": 0,
        }
        from wuxing import relevance as _rel
        rec["tokens"] = _rel.tokens(analysis)
        rec["block_text"] = self._block_text(rec)
        with self._lock:
            self._seq += 1
            rec["round"] = self._seq
            self._records = [r for r in self._records
                             if r["fragment_id"] != rec["fragment_id"]]
            self._records.append(rec)
        return rec

    def _block_text(self, r) -> str:
        head = f"[碎片 {r['fragment_id']} {r['domain']}/{r['status']} 经验]"
        body = []
        if r["deliverable_analysis"]:
            body.append(f"交付物分析：{r['deliverable_analysis'][:200]}")
        if r["tool_sequence"]:
            body.append(f"工具顺序：{r['tool_sequence'][:200]}")
        if r["fingerprint"]["hash"]:
            body.append(f"特征值：{r['fingerprint']['hash']}（域 {r['domain']}）")
        return head + "\n" + "\n".join(body)

    def _block(self, r) -> str:
        return r.get("block_text") or self._block_text(r)

    def _render(self, rows, budget=None) -> str:
        parts, used = [], 0
        for r in rows:
            block = self._block(r)
            if budget is not None and parts and used + len(block) + 2 > budget:
                continue
            parts.append(block)
            used += len(block) + 2
        text = "\n\n".join(parts)
        limit = self.max_chars if budget is None else budget
        return text[:limit] if len(text) > limit else text

    def for_next(self, current_fragment_id: str, *, query_text: str = "",
                 deliverables=(), now_round: int = 0,
                 scoring_enabled=None, deps=(), domain: str = "",
                 referenced_paths=()) -> str:
        """共享段文本（供后续碎片注入——过滤自身/未完成；容量上限）。

        scoring_enabled=None 用实例默认（构造参数）；显式 True/False 优先。
        打分档：相关度（产物/词法/状态/时近）→ 分数降序；失败单元保底。
        """
        rows = [r for r in self._records
                if r["fragment_id"] != current_fragment_id
                and r.get("status") in ("ok", "failed")]
        enabled = self.scoring_enabled if scoring_enabled is None else bool(
            scoring_enabled)
        if not enabled:
            return self._render(rows)
        from wuxing import relevance as _rel
        # token 集合在 record 时已缓存——避免每次 for_next 重分词（O(n²)）
        idf_w = _rel.idf_sets([r.get("tokens") or _rel.tokens(
            r.get("deliverable_analysis", "")) for r in rows])
        q = _rel.tokens(query_text)
        cur = {str(p) for p in (deliverables or ())}
        # 依赖先验：records 的 deps 传递闭包（record 侧不带 DAG 时为空）
        dep_map = {str(r["fragment_id"]): tuple(r.get("deps") or ())
                   for r in rows}
        ancestors, queue = set(), [str(d) for d in (deps or ())]
        while queue:
            dep = queue.pop(0)
            if dep in ancestors:
                continue
            ancestors.add(dep)
            queue.extend(dep_map.get(dep, ()))
        items = []
        for r in rows:
            parts = {
                "art": _rel.jaccard(cur, set(r.get("deliverables") or ())),
                "lex": _rel.weighted_jaccard(
                    q, r.get("tokens") or _rel.tokens(
                        r.get("deliverable_analysis", "")), idf_w),
                "status": _rel.status_value(r.get("status", ""),
                                            r.get("failure_class", "")),
                "rec": _rel.recency_value(int(now_round or self._seq)
                                          - int(r.get("round", 0) or 0)),
                "dep": (1.0 if str(r["fragment_id"]) in ancestors
                        else 0.4 if (domain and str(r.get("domain", ""))
                                     == str(domain))
                        else 0.0),
            }
            score = round(0.30 * parts["art"] + 0.25 * parts["lex"]
                          + 0.15 * parts["status"] + 0.10 * parts["rec"]
                          + 0.20 * parts["dep"], 4)
            items.append(_rel.ScoredItem(
                key=str(r["fragment_id"]), score=score, parts=parts,
                chars=len(self._block(r)), payload=r))
        failed = {str(r["fragment_id"]) for r in rows
                  if r.get("status") == "failed"}
        # 被当前单元引用的产物产出者（含未声明依赖的读取路径）：硬需求
        refs_now = {str(p) for p in (referenced_paths or ())}
        referenced = {str(r["fragment_id"]) for r in rows
                      if (cur | refs_now)
                      & {str(p) for p in (r.get("deliverables") or ())}}
        picked, _ = _rel.select(
            items, self.max_chars, 600, 0.0,
            guarantee_keys=failed | ancestors | referenced)
        if not picked and items:
            # 极小 cap：至少保留分最高的一条（渲染层再按预算截断）
            picked = sorted(items, key=lambda x: (-x.score, x.key))[:1]
        by_id = {str(r["fragment_id"]): r for r in rows}
        # 保底项先渲染（依赖 > 被引用产出者 > 失败），避免被预算截掉
        groups = (ancestors, referenced - ancestors,
                  failed - ancestors - referenced)
        used_keys = set()
        ordered = []
        for group in groups:
            for item in picked:
                if item.key in group and item.key not in used_keys:
                    ordered.append(by_id[item.key])
                    used_keys.add(item.key)
        ordered += [by_id[x.key] for x in picked if x.key not in used_keys]
        return self._render(ordered, budget=self.max_chars)
