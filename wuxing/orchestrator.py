"""DAG 编排（Q4：按 Fragment 依赖图调度，无依赖并行——P16 多手并行落地）。

原始构想（用户）：LLM 多出几双手，每双手少拿一些东西，同时处理任务——
不增加成本（调用数不变）增快效率（墙钟时间按依赖链摊薄）。
P1 串行简化 → P16 并行改造：就绪集（deps 满足）并发执行（max_parallel_units）；
每碎片独立 Runner 实例（独立会话上下文——Q3 双层混合）；三处锁（workspace/cache/ledger）。
"""
import logging
import pathlib
import time
from concurrent.futures import (
    FIRST_COMPLETED,
    ThreadPoolExecutor,
    as_completed,
    wait,
)
from dataclasses import replace

from wuxing import confirm_copy
from wuxing.artifact_index import rank_deliverables
from wuxing.events import (
    ArtifactWritten,
    FscAudit,
    FscSwitch,
    UnitAutoRetry,
    UnitDone,
    UnitNeedsConfirm,
    UnitStarted,
)
from wuxing.protocols import UnitResult

logger = logging.getLogger(__name__)

# #2（用户裁决 2026-09-11）：并行硬上限 10（目标 8——Cursor 参考，机制特殊略缩）
MAX_PARALLEL_UNITS = 10

# G（2026-09-11 报告 #6）：注入上限按域——verify 验收对象必须完整
# （planner「正文被截断」类拒绝的根因是 800 字符注入）；其余域维持 800
_INJECT_MAX = {"verify": 8000}

# P0-1 D（评估方向）：verify 验收对象定位——工作区真实交付物索引
# （已抽到 `wuxing/artifact_index.py`；此处只在 verify/user 域拼提示块）。


def _precheck_blocked_dep(done: dict, frag: dict) -> str:
    """C2：依赖里的 precheck verify 失败/不通过 → 返回该 dep id（否则空）。"""
    for dep in frag.get("deps") or ():
        unit = done.get(dep)
        if unit is None or not getattr(unit, "precheck", False):
            continue
        if (str(getattr(unit, "status", "")) != "ok"
                or bool(getattr(unit, "verdict_fail", False))):
            return str(dep)
    return ""


def _precheck_blocks(done: dict, frag: dict, *, enabled: bool = True) -> bool:
    if not enabled:
        return False
    return bool(_precheck_blocked_dep(done, frag))


class Orchestrator:
    def __init__(self, cfg, registry, workspace, llm, tools, llm_for=None,
                 llm_candidate_count=None,
                 confirm_gate=None, auto_confirm=True, reply_cache=None,
                 brain_memory=None, provenance=None, skills=None, shared=None,
                 trace=None, file_cache=None, conversation=None,
                 session_pool=None, ext_segments=None,
                 skills_disabled=None, hook_collect=None, state_root=None,
                 session_transcript=None):
        self.cfg = cfg
        self.confirm_gate = confirm_gate
        self.registry = registry
        self.ws = workspace
        # E3-1/R5（T2）：状态根（会话存档/上下文来源等账本→state_root；缺省=ws.root）
        self.state_root = (pathlib.Path(state_root) if state_root
                           else workspace.root)
        self.llm = llm
        self.tools = tools
        self.llm_for = llm_for
        self.llm_candidate_count = llm_candidate_count  # S1-A/L2：(domain)->候选数
        self.auto_confirm = auto_confirm
        self.reply_cache = reply_cache
        self.brain_memory = brain_memory
        # P2-C：任务级成功闸（Engine 注入；None=旧行为）
        self.brain_gate = None
        self.provenance = provenance
        self.skills = skills  # SK：SkillRegistry（透传 Runner——渐进披露）
        self.shared = shared  # L3：任务级共享区（透传 Runner——碎片间协作）
        self.trace = trace  # L1-1：trace（透传 Runner——每碎片同写一文件，锁互斥）
        self.file_cache = file_cache  # B5（审查）：L1 产物内容缓存（依赖注入免重复 IO）
        self.conversation = conversation  # B 模式：会话历史段（透传 Runner）
        self.session_pool = session_pool  # FSC（2026-09-11）：跨轮会话延续池
        self.ext_segments = list(ext_segments or ())  # E2-1：扩展提示词段
        self.skills_disabled = set(skills_disabled or ())  # E2-4：预设技能禁用
        # E3-2（P1）：钩子收集器（Engine 注入 dispatcher.dispatch_collect）
        self.hook_collect = hook_collect
        # 2026-11-09 设计 v0.2：任务级 transcript-t2 记录器（Engine 注入；None=关）
        self.transcript = None
        # 2026-11-18：会话级 transcript-t1（主、模型可见；Engine 注入；None=关）
        self.session_transcript = session_transcript
        # FSC 轮次计数（每次 run 一次任务轮）；持久化恢复时从池的 round_base 续号。
        self._task_round = int(getattr(session_pool, "round_base", 0) or 0)
        self._task_fp = ""
        # 保留单 Runner（兼容：engine.confirm_unit 单单位路径）——并发路径用 _make_runner 工厂
        self.runner = self._make_runner()
        self.runner.emit_event = None  # 由 run() 注入事件发射器

    def _make_runner(self):
        """P16：每碎片独立 Runner（独立会话状态——并发安全前提）。"""
        from wuxing.runner import Runner
        return Runner(self.cfg, self.registry, self.ws, self.llm, self.tools,
                      llm_for=self.llm_for, confirm_gate=self.confirm_gate,
                      auto_confirm=self.auto_confirm, reply_cache=self.reply_cache,
                      brain_memory=self.brain_memory, provenance=self.provenance,
                      skills=self.skills, shared=self.shared, trace=self.trace,
                      conversation=self.conversation,
                      ext_segments=self.ext_segments,
                      skills_disabled=self.skills_disabled,
                      hook_collect=self.hook_collect,
                      state_root=self.state_root,
                      transcript=self.transcript,
                      session_transcript=self.session_transcript,
                      brain_gate=self.brain_gate)

    def run(self, fragments: list, task_text: str, on_event=None,
            seed_done: dict | set | None = None,
            resume_sessions: dict | None = None,
            cancel=None, references_text: str = "") -> list:
        """fragments: [{"fragment_id","domain","deps"}] → [UnitResult]

        P16 并行：就绪集并发（max_parallel_units）；依赖链保持拓扑序；
        on_event: 可选回调（P3 事件流）。
        seed_done: 已完成单位集（P6 resume——依赖满足条件）。
          - dict：完整 UnitResult（带 artifacts——P0 T5 恢复链：下游需读产物内容）
          - set：兼容旧语义（空壳——依赖满足而已）
        resume_sessions: P4 T3 消息级断点 {fragment_id: [messages]}——存续跑。
        """
        def emit(e):
            if on_event:
                on_event(e)
        from wuxing.provenance import task_hash
        self._task_fp = task_hash(task_text)
        self._task_round += 1  # FSC：任务轮序号（保留轮龄判据）
        # A5（2026-11-22）：崩溃恢复——重放未提交的 T1 缓冲（幂等）。
        if self._t1_active() and self.transcript is not None:
            try:
                _store = getattr(self.transcript, "store", None)
                if _store is not None:
                    self._recover_t1_from_t2(self.session_transcript,
                                             _store.read())
            except Exception as exc:
                logger.debug("T1 缓冲重放失败（不阻断）：%s", exc)
        # 重大优化清单 #2：确认卡位置感（共 N 步 / 第 i 步——按任务计划顺序）
        self._frag_positions = {
            str(f.get("fragment_id", "")): (i + 1, len(fragments))
            for i, f in enumerate(fragments)}
        self._frag_deps = {
            str(f.get("fragment_id", "")):
                [str(x) for x in (f.get("deps") or ())]
            for f in fragments}
        if isinstance(seed_done, dict):
            done = dict(seed_done)
        else:
            done = {uid: UnitResult(unit_id=uid, domain_id="", status="ok")
                    for uid in (seed_done or set())}
        results = []
        # 2026-11-09：seed_done 中的碎片不再重复调度（计划记忆/断点恢复）
        remaining = [f for f in fragments
                     if f.get("fragment_id") not in done]
        # L4/GLM 差分发现：plan 域碎片隐式全局前置——计划是全任务依赖；
        # 两阶段调度：plan 阶段（内部并行——P16 多手）→ 其他域阶段（等计划产物注入）
        plan_frags = [f for f in remaining if f.get("domain") == "plan"]
        other_frags = [f for f in remaining if f.get("domain") != "plan"]
        if self.transcript is not None:
            self.transcript.phase("plan")
        # B8（审查）：统一调度函数——原 _schedule_stage 与主 while 复制粘贴
        # （且 _schedule_stage 的 other_frags 参数从未使用——漂移风险）
        # 2026-09-11 修复（真实测试暴露）：plan 碎片依赖其他域时，plan 阶段
        # 无就绪 → 以前被误判 cycle 判死；修复：defer 到第二阶段调度
        results, done, deferred = self._schedule(
            plan_frags, task_text, emit, done, results, resume_sessions,
            defer=True, cancel=cancel, references_text=references_text)
        rest = list(other_frags) + list(deferred)
        if self.transcript is not None:
            self.transcript.phase("execute")
        if self.session_pool is not None and rest:
            # C 全形态（A 阶段）：plan 工作流标签 → 碎片继承（工作流键）
            self._inject_plan_labels(rest, results, done)
        results, done, _ = self._schedule(
            rest, task_text, emit, done, results, resume_sessions,
            cancel=cancel, references_text=references_text)
        # 乱序完成 → 按输入碎片顺序聚合（报告/状态稳定）
        order = {f["fragment_id"]: i for i, f in enumerate(fragments)}
        results.sort(key=lambda r: order.get(r.unit_id, 0))
        if self.session_pool is not None and self.trace is not None:
            self.trace.log("fsc_stats", "", "",
                           **self.session_pool.snapshot_stats(self._task_round))
        if self.session_pool is not None:
            self.session_pool.persist()
        if self.transcript is not None:
            self.transcript.phase("done")
        return results

    def _inject_plan_labels(self, frags: list, results: list,
                            done: dict | None = None) -> None:
        """C 全形态（A 阶段）：plan 输出的『工作流：xxx』标签注入碎片。

        旁路字段 _fsc_labels（仅并入工作流键——不改 prompt，保持 FSC on/off
        对照纯净）。plan 文本源：单元 logs（LLM 文本）+ 产物内容（限 20000
        字符）。仅 FSC 启用时由 run() 调用。
        """
        from wuxing.session_pool import assign_tags, extract_tag_contexts
        units = [u for u in list(results) + list((done or {}).values())
                 if getattr(u, "domain_id", "") == "plan"]
        texts = []
        for u in units:
            texts.extend(str(x) for x in (getattr(u, "logs", None) or []))
            for p in (list(getattr(u, "deliverables", None) or [])
                      + [a.path for a in (getattr(u, "artifacts", None) or [])]):
                c = self._read(p)
                if c:
                    texts.append(c[:20000])
        if not texts or not frags:
            return
        items = extract_tag_contexts("\n".join(texts))
        if not items:
            return
        mapping = assign_tags(frags, items)
        for frag in frags:
            tags = mapping.get(frag.get("fragment_id")) or []
            if tags:
                frag["_fsc_labels"] = tags

    @staticmethod
    def _parallel_limit(cfg) -> int:
        """并行度收敛（#2）：下限 1、硬上限 MAX_PARALLEL_UNITS（10）。"""
        try:
            val = int(getattr(cfg, "max_parallel_units", 8))
        except (TypeError, ValueError):
            val = 8
        return max(1, min(val, MAX_PARALLEL_UNITS))

    def _schedule(self, frags: list, task_text: str, emit, done: dict,
                  results: list, resume_sessions, defer: bool = False,
                  cancel=None, references_text: str = "") -> tuple:
        """就绪集调度（串行保序/并行多手）——单实现，两阶段共用（B8）。

        defer=True：本阶段无就绪碎片时不判失败，返回未解决集（跨阶段依赖
        延后到下一阶段——2026-09-11 真实测试修复：plan 依赖其他域被误判环）；
        defer=False：无就绪 = 真环/依赖缺失 → 标记 failed（不阻塞其他碎片）。
        返回 (results, done, unresolved)。
        """
        remaining = list(frags)
        limit = self._parallel_limit(self.cfg)
        if (bool(getattr(self.cfg, "continuous_scheduling_enabled", False))
                and limit > 1):
            return self._schedule_continuous(
                frags, task_text, emit, done, results, resume_sessions,
                defer=defer, cancel=cancel, references_text=references_text)
        _defer_t1 = self._t1_active()
        weighted = bool(getattr(self.cfg, "weighted_scheduling_enabled", False))
        shadow = bool(getattr(self.cfg, "weighted_scheduling_shadow", True))
        fragment_index = {str(f.get("fragment_id", "")): i
                          for i, f in enumerate(frags)}

        def _num(frag: dict, key: str) -> float:
            try:
                return float(frag.get(key) or 0.0)
            except (TypeError, ValueError):
                # 权重缺失/非法视为 0（排序是辅助信号，不阻断调度）
                return 0.0

        wave = 0
        while remaining:
            if cancel is not None and cancel.is_set():
                # 壳 P1 对齐项②：取消——剩余碎片全部记 cancelled（不再调度）
                for frag in remaining:
                    res = UnitResult(unit_id=frag["fragment_id"],
                                     domain_id=frag["domain"],
                                     status="cancelled",
                                     error="cancelled by user")
                    results.append(res)
                    done[frag["fragment_id"]] = res
                break
            def _dep_ready(frag: dict) -> bool:
                """真测裁决 W3：挂起不满足依赖（挂起=DAG 调度一等状态）；
                require_ok_deps（票据）额外要求依赖验收通过（ok 且非 verdict_fail）。"""
                for d in frag["deps"]:
                    u = done.get(d)
                    if u is None:
                        return False
                    if str(getattr(u, "status", "")) in ("needs_confirm",
                                                            "needs_answer"):
                        return False
                    if frag.get("require_ok_deps") and (
                            getattr(u, "status", "") != "ok"
                            or getattr(u, "verdict_fail", False)):
                        return False
                return True
            for frag in list(remaining):
                _blocked = (_precheck_blocked_dep(done, frag)
                            if bool(getattr(self.cfg,
                                            "precheck_gate_enabled", True))
                            else "")
                if not _blocked:
                    continue
                _res = UnitResult(unit_id=frag["fragment_id"],
                                  domain_id=frag["domain"], status="failed",
                                  error=f"precheck_failed:{_blocked}")
                results.append(_res)
                done[frag["fragment_id"]] = _res
                remaining.remove(frag)
                if self.trace is not None:
                    self.trace.log("precheck_gate", frag["fragment_id"],
                                   frag["domain"], dep=_blocked)
            ready = [f for f in remaining if _dep_ready(f)]
            if ready and (weighted or shadow):
                current_ids = [str(f.get("fragment_id", "")) for f in ready]
                ordered = sorted(
                    ready,
                    key=lambda f: (-_num(f, "path_weight"),
                                   -_num(f, "weight"),
                                   fragment_index.get(
                                       str(f.get("fragment_id", "")), 10**9)))
                ordered_ids = [str(f.get("fragment_id", "")) for f in ordered]
                if weighted:
                    ready = ordered
                    if self.trace is not None:
                        self.trace.log("schedule_priority", "", "", wave=wave,
                                       order=ordered_ids, applied=True)
                elif shadow and self.trace is not None and ordered_ids != current_ids:
                    self.trace.log("schedule_priority_shadow", "", "", wave=wave,
                                   current=current_ids, suggested=ordered_ids,
                                   applied=False)
            l2_snapshot = None
            if (ready and self.session_pool is not None
                    and bool(getattr(self.cfg, "fsc_connected_enabled", False))):
                from wuxing.fsc_connected import L2Snapshot
                # 波次快照在提交前冻结：当前波尚无会话入池，不能按 unit_id
                # 排除（unit_id 跨轮复用会误删历史会话）。
                _records = self.session_pool.connected_records()
                _resolver = (self._t1_ref_messages
                             if self._t1_active() else None)
                l2_snapshot = L2Snapshot(
                    _records, self.cfg, resolver=_resolver,
                    scope=str(getattr(self.cfg, "fsc_connected_scope",
                                      "conversation")),
                    current_conversation_id=self._scope_conversation_id(),
                    closures=self._l2_closures())
                if self.trace is not None:
                    self.trace.log("fsc_l2_snapshot", "", "", wave=wave,
                                   nodes=len(_records), excluded=0)
            # A4（2026-11-22）：波次开始冻结 T1 水位；同波共用同一前缀。
            t1_watermark = (self.session_transcript.last_seq()
                            if self._t1_active() else None)
            if ready and self.transcript is not None:
                _l2_sources = []
                if l2_snapshot is not None:
                    _l2_sources = [str(getattr(sess, "conversation_id", ""))
                                   for sess, _locked in l2_snapshot.sessions]
                self.transcript.wave(
                    wave_id=f"w{wave}",
                    ready_ids=[str(f.get("fragment_id", "")) for f in ready],
                    deps={str(f.get("fragment_id", "")): list(f.get("deps") or ())
                          for f in ready},
                    t1_watermark=t1_watermark,
                    l2_sources=_l2_sources, limit=limit)
            if self.trace is not None and ready:
                self.trace.log(
                    "schedule_wave", "", "", wave=wave,
                    ready=len(ready), limit=limit,
                    overflow=max(0, len(ready) - limit), done=len(done),
                    ready_ids=[str(f.get("fragment_id", "")) for f in ready])
                for f in ready:
                    bad = [str(d) for d in (f.get("deps") or [])
                           if str(getattr(done.get(d), "status", "")) in
                           ("failed", "cancelled")]
                    if bad:
                        self.trace.log("dep_failed_start",
                                       str(f.get("fragment_id", "")),
                                       str(f.get("domain", "")), deps=bad)
            if not ready:
                if defer:
                    return results, done, remaining
                blocked_by_pending = any(
                    any(str(getattr(done.get(d), "status", "")) in
                        ("needs_confirm", "needs_answer")
                        for d in f["deps"]) for f in remaining)
                if blocked_by_pending:
                    # 挂起导致的下游等待：保留待续（确认后由引擎续跑），不判失败
                    return results, done, remaining
                # 死锁/坏依赖：跳过并标记 failed（不阻塞其他）
                for frag in remaining:
                    results.append(UnitResult(unit_id=frag["fragment_id"],
                                              domain_id=frag["domain"],
                                              status="failed",
                                              error="orchestrator: unsatisfied deps (cycle)"))
                break
            wave_results: list = []
            if limit <= 1 or len(ready) == 1:
                for frag in ready:
                    # A2 修复（2026-09-11 审查）：提交前对 done 快照——当前单元
                    # 执行期间后续单元完成会修改共享 done；worker 迭代 done.values()
                    # 时字典变更 → RuntimeError（并行批次由其突出）
                    _run_kw = {"cancel": cancel,
                               "references_text": references_text,
                               "l2_snapshot": l2_snapshot}
                    if t1_watermark is not None:
                        _run_kw["t1_watermark"] = t1_watermark
                    if _defer_t1:
                        _run_kw["defer_t1_commit"] = True
                        _run_kw["wave_id"] = f"w{wave}"
                    res = self._run_one(frag, task_text, emit, dict(done),
                                        (resume_sessions or {}).get(
                                            frag["fragment_id"]),
                                        **_run_kw)
                    results.append(res)
                    wave_results.append(res)
                    done[frag["fragment_id"]] = res
                    remaining.remove(frag)
            else:
                workers = min(limit, len(ready))
                # A2 修复：批次快照在提交前（无并发修改）——就绪集内互相无依赖
                # （deps 已全部在 done），快照语义等价且消除跨线程迭代竞态
                batch_done = dict(done)
                _run_kw = {"cancel": cancel,
                           "references_text": references_text,
                           "l2_snapshot": l2_snapshot}
                if t1_watermark is not None:
                    _run_kw["t1_watermark"] = t1_watermark
                if _defer_t1:
                    _run_kw["defer_t1_commit"] = True
                    _run_kw["wave_id"] = f"w{wave}"
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    futs = {ex.submit(self._run_one, frag, task_text, emit,
                                      batch_done,
                                      (resume_sessions or {}).get(
                                          frag["fragment_id"]),
                                      **_run_kw): frag
                            for frag in ready}
                    for fut in as_completed(futs):
                        frag = futs[fut]
                        res = fut.result()
                        results.append(res)
                        wave_results.append(res)
                        done[frag["fragment_id"]] = res
                        remaining.remove(frag)
            if _defer_t1 and wave_results:
                _ranges = self._commit_wave_t1(
                    self.session_transcript, wave_results,
                    order=fragment_index, wave_id=f"w{wave}",
                    t2=self.transcript)
                for _res in wave_results:
                    self._retain_unit_ref(
                        _res, _ranges.get(str(getattr(_res, "unit_id", ""))))
                self._maybe_t1_checkpoint()
            wave += 1
        return results, done, []

    def _schedule_continuous(self, frags: list, task_text: str, emit,
                             done: dict, results: list, resume_sessions,
                             defer: bool = False, cancel=None,
                             references_text: str = "") -> tuple:
        """连续调度（2026-11-20 速度批次）：完成一个立即补位，不等整波。

        语义与 `_schedule` 对齐：依赖/挂起/取消/环判定一致；唯一差异是
        不再等 `ready` 整批完成后再派发下一批。默认 off（flag 控制）。
        """
        remaining = list(frags)
        limit = self._parallel_limit(self.cfg)
        weighted = bool(getattr(self.cfg, "weighted_scheduling_enabled", False))
        shadow = bool(getattr(self.cfg, "weighted_scheduling_shadow", True))
        fragment_index = {str(f.get("fragment_id", "")): i
                          for i, f in enumerate(frags)}

        def _num(frag: dict, key: str) -> float:
            try:
                return float(frag.get(key) or 0.0)
            except (TypeError, ValueError):
                # 权重缺失/非法视为 0（排序辅助信号）
                return 0.0

        def _dep_ready(frag: dict) -> bool:
            for dep in frag["deps"]:
                unit = done.get(dep)
                if unit is None:
                    return False
                if str(getattr(unit, "status", "")) in ("needs_confirm",
                                                        "needs_answer"):
                    return False
                if frag.get("require_ok_deps") and (
                        getattr(unit, "status", "") != "ok"
                        or getattr(unit, "verdict_fail", False)):
                    return False
            return True

        def _ordered(ready: list) -> list:
            if not ready or not (weighted or shadow):
                return ready
            current_ids = [str(f.get("fragment_id", "")) for f in ready]
            ordered = sorted(
                ready,
                key=lambda f: (-_num(f, "path_weight"),
                               -_num(f, "weight"),
                               fragment_index.get(
                                   str(f.get("fragment_id", "")), 10**9)))
            ordered_ids = [str(f.get("fragment_id", "")) for f in ordered]
            if weighted:
                if self.trace is not None:
                    self.trace.log("schedule_priority", "", "", wave=0,
                                   order=ordered_ids, applied=True)
                return ordered
            if self.trace is not None and ordered_ids != current_ids:
                self.trace.log("schedule_priority_shadow", "", "", wave=0,
                               current=current_ids, suggested=ordered_ids,
                               applied=False)
            return ready

        wave = 0
        futures: dict = {}
        with ThreadPoolExecutor(max_workers=limit) as executor:
            while remaining or futures:
                if cancel is not None and cancel.is_set() and remaining:
                    for frag in list(remaining):
                        result = UnitResult(
                            unit_id=frag["fragment_id"],
                            domain_id=frag["domain"], status="cancelled",
                            error="cancelled by user")
                        results.append(result)
                        done[frag["fragment_id"]] = result
                        remaining.remove(frag)
                for frag in list(remaining):
                    _blocked = (
                        _precheck_blocked_dep(done, frag)
                        if bool(getattr(self.cfg,
                                        "precheck_gate_enabled", True))
                        else "")
                    if not _blocked:
                        continue
                    _res = UnitResult(unit_id=frag["fragment_id"],
                                      domain_id=frag["domain"], status="failed",
                                      error=f"precheck_failed:{_blocked}")
                    results.append(_res)
                    done[frag["fragment_id"]] = _res
                    remaining.remove(frag)
                    if self.trace is not None:
                        self.trace.log("precheck_gate", frag["fragment_id"],
                                       frag["domain"], dep=_blocked)
                ready = _ordered([f for f in remaining if _dep_ready(f)])
                free = limit - len(futures)
                if ready and free > 0:
                    batch = ready[:free]
                    l2_snapshot = None
                    if (self.session_pool is not None
                            and bool(getattr(self.cfg,
                                             "fsc_connected_enabled", False))):
                        from wuxing.fsc_connected import L2Snapshot
                        _resolver = (self._t1_ref_messages
                                     if self._t1_active() else None)
                        l2_snapshot = L2Snapshot(
                            self.session_pool.connected_records(), self.cfg,
                            resolver=_resolver,
                            scope=str(getattr(self.cfg, "fsc_connected_scope",
                                              "conversation")),
                            current_conversation_id=self._scope_conversation_id(),
                            closures=self._l2_closures())
                    if self.trace is not None:
                        self.trace.log(
                            "schedule_wave", "", "", wave=wave,
                            ready=len(ready), limit=limit,
                            overflow=max(0, len(ready) - free),
                            done=len(done),
                            dispatched=[str(f.get("fragment_id", ""))
                                        for f in batch],
                            continuous=True)
                    for frag in batch:
                        futures[executor.submit(
                            self._run_one, frag, task_text, emit, dict(done),
                            (resume_sessions or {}).get(frag["fragment_id"]),
                            cancel, references_text=references_text,
                            l2_snapshot=l2_snapshot)] = frag
                        remaining.remove(frag)
                    wave += 1
                    continue
                if not futures:
                    if defer:
                        return results, done, remaining
                    blocked_by_pending = any(
                        any(str(getattr(done.get(dep), "status", "")) in
                            ("needs_confirm", "needs_answer")
                            for dep in f["deps"]) for f in remaining)
                    if blocked_by_pending:
                        return results, done, remaining
                    for frag in remaining:
                        results.append(UnitResult(
                            unit_id=frag["fragment_id"],
                            domain_id=frag["domain"], status="failed",
                            error="orchestrator: unsatisfied deps (cycle)"))
                    break
                finished, _ = wait(futures, return_when=FIRST_COMPLETED)
                for future in finished:
                    frag = futures.pop(future)
                    result = future.result()
                    results.append(result)
                    done[frag["fragment_id"]] = result
        return results, done, []

    def _read(self, path: str) -> str | None:
        """B5（审查）：产物内容统一读入口——file_cache 优先（进程内免重复 IO），
        未接缓存回退 ws.read（存在性/逃逸语义一致——FileCache miss 时读盘）。
        注意：路径解析必须经 ws（workspace 相对语义）——FileCache 只做内存缓存。
        """
        if self.file_cache is not None:
            c = self.file_cache.get(path)
            if c is not None:
                return c
        content = self.ws.read(path)
        if content is not None and self.file_cache is not None:
            self.file_cache.put(path, content)
        return content

    def _inject_single(self, path: str, frag: dict, u, plan_text: str,
                       result_text: str, paths: list, max_len: int,
                       include_content: bool = True) -> tuple:
        """注入单个产物（内容+路径）到对应字段（S-C 共享注入逻辑）。

        真测 REAL-13(b)：空产物（如空 result）不注入幽灵条目——避免下游只看到
        路径没有正文而误判「产物缺失」。
        """
        if path in paths:
            return plan_text, result_text, paths
        content = self._read(path)
        if content is None:
            return plan_text, result_text, paths
        if not include_content:
            paths.append(path)
            return plan_text, result_text, paths
        if not content.strip():
            return plan_text, result_text, paths
        paths.append(path)
        if len(content) > max_len:
            content = content[:max_len] + "…"
        if frag.get("domain") == "verify":
            result_text = f"{result_text}\n{content}" if result_text else content
        elif u.domain_id == "plan" and frag.get("domain") == "execute":
            plan_text = f"{plan_text}\n{content}" if plan_text else content
        else:
            result_text = f"{result_text}\n{content}" if result_text else content
        return plan_text, result_text, paths

    def _confirm_impact(self, frag: dict) -> dict:
        """确认门影响清单（M7 #7 · A2）：工具白名单/交付类型/依赖碎片/摘要。

        数据源均在位：域定义 tool_whitelist（registry）+ 碎片元数据（deps/deliverables）。
        """
        tools: list = []
        try:
            reg = getattr(self.confirm_gate, "registry", None)
            if reg is not None:
                defn = reg.get(str(frag.get("domain", "")))
                tools = [str(t) for t in (getattr(defn, "tool_whitelist", ()) or ())]
        except Exception:
            tools = []
        return {
            "tools": tools,
            "deliverables": [str(d) for d in (frag.get("deliverables") or [])],
            "depends": [str(d) for d in (frag.get("deps") or [])],
            "summary": str(frag.get("text", ""))[:160],
        }

    def _confirm_view(self, frag: dict, trigger: str,
                      position: tuple | None = None) -> dict:
        """确认卡四要素视图（A′：机制侧结构化——壳侧统一渲染）。"""
        if position is None:
            position = getattr(self, "_frag_positions", {}).get(
                str(frag.get("fragment_id", "")), (None, None))
        index, total = position if position else (None, None)
        return confirm_copy.unit_confirm_view(
            impact=self._confirm_impact(frag), trigger=trigger,
            index=index, total=total)

    def _dep_context(self, done: dict, frag: dict,
                     max_len: int | None = None,
                     include_content: bool | None = None) -> tuple:
        """P0 参数接线（S4）+ 冒烟修复：依赖产物【内容+路径】按【当前域】注入。

        max_len=None → 按域默认（verify 8000 / 其余 800——G）。

        冒烟实证：verify 只收内容不收路径 → 盲猜路径 read not found →
        "只在勘察" → budget 耗尽（契约无收敛指令）。修正：paths 参数 = 依赖产物路径。
        """
        if max_len is None:
            max_len = _INJECT_MAX.get(frag.get("domain"), 800)
        if include_content is None:
            include_content = True
        plan_text, result_text, paths = "", "", []
        for dep in frag.get("deps", []):
            u = done.get(dep)
            if u is None:
                continue
            # S-C：真实交付物优先（写工具实际写出的文件——验收对象是物不是叙述）
            # 真测 REAL-13(b)：空内容产物跳过（继续注入其它真实产物）
            real = [p for p in getattr(u, "deliverables", [])
                    if p and (self._read(p) or "").strip()]
            if real:
                for p in real[:2]:
                    plan_text, result_text, paths = self._inject_single(
                        p, frag, u, plan_text, result_text, paths, max_len,
                        include_content=include_content)
                continue
            # 回退：契约产物（叙述文本）
            for a in (u.artifacts or [])[:1]:
                plan_text, result_text, paths = self._inject_single(
                    a.path, frag, u, plan_text, result_text, paths, max_len)
        # L4 真跑发现：计划产物全局注入——计划是任务级上下文（无依赖的分析型
        # 碎片无路径提示 → 模型 ls 探索 3 轮——注入即免探索）
        for u in done.values():
            if u.domain_id != "plan" or u.status != "ok" or u.unit_id in frag.get("deps", []):
                continue
            real = [p for p in getattr(u, "deliverables", [])
                    if p and (self._read(p) or "").strip()]
            cand = real[:1] or [a.path for a in (u.artifacts or [])][:1]
            for p in cand:
                plan_text, result_text, paths = self._inject_single(
                    p, frag, u, plan_text, result_text, paths, max_len,
                    include_content=include_content)
        # P0-1 D（评估方向）：verify 验收对象定位——附「工作区真实交付物索引」
        # （依赖注入可能只有摘要/结果文档；真实代码/数据在工作区——给可读路径）
        # O2-3：条件扩展 verify → ("verify", "user")——user 体验审查同样
        # 需要真实交付物视野（防盲猜路径）
        # 批6 收尾（2026-11-29）：pipeline+T1 双开时索引改由 artifact_index
        # 固定层提供（T1 路径），此处不再重复拼进 prompt。
        _pipeline_index = bool(
            getattr(self.cfg, "context_pipeline_enabled", False)
            and getattr(self.cfg, "session_transcript_enabled", False))
        if (frag.get("domain") in ("verify", "user")
                and not _pipeline_index):
            idx = [(p, k) for p, k in rank_deliverables(
                self.ws, limit=10,
                scoring_enabled=bool(getattr(
                    self.cfg, "artifact_index_scoring_enabled", False)),
                query_text=str(frag.get("text") or "")
                + "\n" + str(result_text or ""),
                verify_paths=tuple(paths or ()))
                if p not in paths]
            if idx:
                head = ("[工作区交付物索引] 以下真实交付物可用 read_file 读取"
                        "（验收对象以文件正文为准；摘要/结果文档仅作索引）：")
                lines = [head]
                lines += [f"- {p}（{k}）" for p, k in idx]
                block = "\n".join(lines)
                result_text = f"{result_text}\n{block}" if result_text else block
        return plan_text, result_text, "\n".join(paths)

    def _run_one(self, frag: dict, task_text: str, emit, done: dict,
                 resume_session: list | None = None,
                 cancel=None, references_text: str = "",
                 l2_snapshot=None,
                 t1_watermark: int | None = None,
                 defer_t1_commit: bool = False,
                 wave_id: str = "") -> UnitResult:
        """S1-A：自动恢复环——attempts 仅计一次；provider 类失败有界重试/降级。

        每候选 = 1 次初跑 + provider_retry_max 次同候选重试；候选序来自
        llm_candidate_count（缺省 1——零行为变化）；不占 fragment_max_attempts。
        """
        frag["attempts"] = int(frag.get("attempts") or 0) + 1
        retry_cap = max(0, int(getattr(self.cfg, "provider_retry_max", 1) or 0))
        backoff = max(0.0, float(
            getattr(self.cfg, "provider_retry_backoff_s", 15.0) or 0.0))
        n_cand = (int(self.llm_candidate_count(frag["domain"]))
                  if self.llm_candidate_count is not None else 1)
        retry, candidate = 0, 0
        prior_failure = None
        while True:
            _run_kw = {
                "candidate_index": candidate,
                "emit_started": (retry == 0 and candidate == 0),
                "l2_snapshot": l2_snapshot,
                "prior_failure": prior_failure,
            }
            if t1_watermark is not None:
                _run_kw["t1_watermark"] = t1_watermark
                _run_kw["wave_id"] = wave_id
            res = self._attempt_unit(frag, task_text, emit, done, resume_session,
                                     cancel, references_text, **_run_kw)
            if getattr(res, "failure_class", "") != "provider":
                break
            if cancel is not None and cancel.is_set():
                break
            if retry < retry_cap:
                retry += 1
                prior_failure = {
                    "failure_class": "provider",
                    "error": str(getattr(res, "error", "") or ""),
                    "status": str(getattr(res, "status", "") or ""),
                    "attempts": retry,
                }
                self._note_auto_retry(emit, frag, kind="retry", attempt=retry,
                                      candidate=candidate,
                                      model=self._candidate_name(frag, candidate))
                if backoff > 0:
                    time.sleep(backoff)
                continue
            if candidate + 1 < n_cand:
                candidate += 1
                retry = 0
                prior_failure = {
                    "failure_class": "provider",
                    "error": str(getattr(res, "error", "") or ""),
                    "status": str(getattr(res, "status", "") or ""),
                    "attempts": 0,
                }
                self._note_auto_retry(emit, frag, kind="fallback", attempt=0,
                                      candidate=candidate,
                                      model=self._candidate_name(frag, candidate))
                continue
            break
        # T1：单元收口（最终结果——重试不重复写入）；波次调度由 A5 波末提交
        if not defer_t1_commit:
            _range = self._append_t1_unit(frag, res)
            self._retain_unit_ref(res, _range)
        return res

    def _t1_active(self) -> bool:
        """主 transcript 是否生效（T1 存在 + 开关开）。"""
        return (bool(getattr(self.cfg, "session_transcript_enabled", False))
                and self.session_transcript is not None)

    def _scope_conversation_id(self) -> str:
        """D2：当前会话 id（T1 优先；T1 off 从 conversation 路径派生）。"""
        if self._t1_active():
            return str(self.session_transcript.session_id)
        conv = getattr(self, "conversation", None)
        path = getattr(conv, "path", None) if conv is not None else None
        if not path:
            return ""
        from wuxing.task_identity import conversation_id
        try:
            return conversation_id(path)
        except Exception:
            # 会话 key 解析失败 → 空（不阻断匹配）
            return ""

    def _l2_closures(self) -> tuple:
        """批6b：L2 的 closure 候选（默认 off；只读 digest）。"""
        if not bool(getattr(
                self.cfg, "fsc_connected_closure_enabled", False)):
            return ()
        try:
            from wuxing.closure import load_closures
            rows = load_closures(self.state_root)
        except Exception as exc:  # closure 读取失败不阻断匹配
            logger.debug("L2 closure 读取失败：%s", exc)
            return ()
        if self.trace is not None:
            try:
                self.trace.log("fsc_l2_closure_snapshot", "", "",
                               count=len(rows))
            except Exception as trace_exc:
                logger.debug("L2 closure trace 失败：%s", trace_exc)
        return tuple(rows)

    def _t1_ref_messages(self, ref) -> list:
        """B1：L2 digest 从 FragmentRef ranges 物化（默认 conversation scope）。"""
        t1 = self.session_transcript
        if t1 is None:
            return []
        conv = str(getattr(ref, "conversation_id", "") or "")
        if conv and conv != str(t1.session_id):
            return []  # 跨会话不读；workspace scope 需显式实现
        ranges = []
        for rng in (getattr(ref, "seen_range", ()),
                    getattr(ref, "own_range", ())):
            try:
                lo, hi = int(rng[0]), int(rng[1])
            except (TypeError, IndexError, ValueError):
                continue
            if hi >= lo:
                ranges.append((lo, hi))
        if not ranges:
            return []
        out = []
        for row in t1.rows():
            if row.get("kind") != "message":
                continue
            message = row.get("message")
            if not isinstance(message, dict):
                continue
            seq = int(row.get("seq") or 0)
            if any(lo <= seq <= hi for lo, hi in ranges):
                out.append(dict(message))
        return out

    def _ancestor_refs(self, unit_id: str, refs) -> list:
        """B3：DAG 传递祖先的 FragmentRef（去重，BFS）。"""
        deps_map = getattr(self, "_frag_deps", {})
        by_unit = {str(getattr(r, "unit_id", "")): r for r in refs}
        seen: set = set()
        out = []
        queue = list(deps_map.get(str(unit_id), ()))
        while queue:
            dep = str(queue.pop(0))
            if dep in seen:
                continue
            seen.add(dep)
            ref = by_unit.get(dep)
            if ref is not None:
                out.append(ref)
            queue.extend(deps_map.get(dep, ()))
        return out

    def _ancestor_hops(self, unit_id: str) -> dict:
        """DAG 祖先跳数（1 起步；非祖先不在表中）。"""
        deps_map = getattr(self, "_frag_deps", {})
        dist, queue = {}, [(str(d), 1) for d in deps_map.get(str(unit_id), ())]
        while queue:
            dep, hop = queue.pop(0)
            if dep in dist and dist[dep] <= hop:
                continue
            dist[dep] = hop
            queue.extend((str(x), hop + 1)
                         for x in deps_map.get(dep, ()) if hop < 3)
        return dist

    def _t1_supplements(self, frag: dict, t1_watermark) -> list:
        """B3：T1 on 时从折叠区间选补充（无 checkpoint 自动为空）。"""
        if self.session_pool is None or self.session_transcript is None:
            return []
        from wuxing.fsc_select import select_supplements
        t1 = self.session_transcript
        given = t1.visible_range(t1_watermark)
        _conv = str(t1.session_id)
        refs = [r for r in self.session_pool.refs()
                if str(getattr(r, "conversation_id", "")) == _conv]
        _dup = ""
        for row in reversed(t1.rows() or ()):
            if row.get("kind") == "checkpoint":
                _dup = str(row.get("summary") or "")
                break
        _dropped: list = []
        out = select_supplements(
            t1.rows(), given=given, refs=refs,
            ancestors=self._ancestor_refs(
                str(frag.get("fragment_id", "")), refs),
            domain=str(frag.get("domain", "")),
            policy=str(getattr(self.cfg, "fsc_l1_supplement_policy",
                               "folded_related")),
            max_chars=int(getattr(
                self.cfg, "fsc_supplement_max_chars", 8000) or 8000),
            scoring_enabled=bool(getattr(
                self.cfg, "fsc_l1_scoring_enabled", False)),
            query_text=str(frag.get("text") or ""),
            current_deliverables=tuple(frag.get("deliverables") or ()),
            round_now=int(self._task_round or 0),
            ancestor_hops=self._ancestor_hops(
                str(frag.get("fragment_id", ""))),
            dup_text=_dup,
            task_fp=str(getattr(self, "_task_fp", "") or ""),
            weights=getattr(self.cfg, "fsc_l1_scoring_weights", None) or None,
            min_score=float(getattr(self.cfg, "fsc_l1_min_score", 0.45) or 0),
            single_chars=int(getattr(
                self.cfg, "fsc_l1_supplement_single_chars", 2000) or 2000),
            budget_ratio=float(getattr(
                self.cfg, "fsc_l1_supplement_budget_ratio", 0.30) or 0),
            dup_threshold=float(getattr(
                self.cfg, "fsc_l1_dup_jaccard", 0.60) or 0),
            dropped_out=_dropped)
        self._last_supplement_dropped = _dropped
        return out

    def _retain_unit_ref(self, res, own_range):
        """B3：单元提交后写 L1 FragmentRef（T1 range，不存 messages）。"""
        pool = getattr(self, "session_pool", None)
        t1 = getattr(self, "session_transcript", None)
        if pool is None or t1 is None or own_range is None:
            return None
        key = getattr(res, "_fsc_key", None)
        seen = getattr(res, "_fsc_seen_range", None)
        if key is None or seen is None:
            return None
        return pool.retain_ref(
            key, domain=str(getattr(res, "domain_id", "")),
            unit_id=str(getattr(res, "unit_id", "")),
            conversation_id=str(getattr(res, "_fsc_conversation_id", "")
                                or t1.session_id),
            seen_range=seen, own_range=own_range,
            current_round=self._task_round,
            wave_id=str(getattr(res, "_fsc_wave_id", "") or ""),
            task_fp=self._task_fp,
            profile=getattr(res, "_fsc_profile", ()) or (),
            deliverables=getattr(res, "_fsc_deliverables", ()) or (),
            scope_round=self._fsc_scope_round(),
            chars=t1.chars_in_range(own_range),
            status=str(getattr(res, "status", "") or ""),
            failure_class=str(getattr(res, "failure_class", "") or ""))

    def _fsc_scope_round(self):
        """FSC-L1 同轮 scope：T1 生效时强制同轮（禁跨轮续接——防双重历史）。"""
        if bool(getattr(self.cfg, "fsc_round_scope", False)) or self._t1_active():
            return self._task_round
        return None

    def _append_t1_unit(self, frag: dict, res) -> None:
        """把单元最终结果立即写入 transcript-t1（单单元/连续调度路径）。"""
        t1 = self.session_transcript
        if t1 is None:
            return
        from wuxing.closure import is_internal_artifact
        from wuxing.session_transcript import append_unit_summary
        unit_id = str(frag.get("fragment_id", ""))
        domain = str(frag.get("domain", ""))
        attempt = int(frag.get("attempts") or 1)
        task_id = str(getattr(self.transcript, "task_id", "") or "")
        start = t1.last_seq() + 1
        try:
            for message in getattr(res, "t1_delta", None) or ():
                clean = {k: v for k, v in message.items()
                         if not str(k).startswith("_")}
                t1.append_message(clean, lineage={
                    "task_id": task_id,
                    "fragment_id": unit_id, "unit_id": unit_id,
                    "attempt": attempt, "wave_id": "",
                    "kind": str(message.get("_t1_kind") or "assistant_text")})
            append_unit_summary(
                t1,
                lineage={"task_id": task_id,
                         "fragment_id": unit_id, "unit_id": unit_id,
                         "attempt": attempt, "wave_id": "",
                         "kind": "unit_summary"},
                unit_id=unit_id,
                domain=domain,
                status=str(getattr(res, "status", "")),
                artifacts=[a.path for a in (getattr(res, "artifacts", None)
                                            or [])
                           if not is_internal_artifact(a)],
                deliverables=[p for p in
                              (getattr(res, "deliverables", None) or [])
                              if not is_internal_artifact({"path": p})],
                reply=str(getattr(res, "reply", "") or ""),
                verdict_fail=bool(getattr(res, "verdict_fail", False)),
                failure_class=str(getattr(res, "failure_class", "") or ""),
                error=str(getattr(res, "error", "") or ""),
                logs=list(getattr(res, "logs", None) or []),
                attempts=int(frag.get("attempts") or 0),
                reply_limit=int(getattr(
                    self.cfg, "session_transcript_summary_reply_chars", 240)
                    or 240),
                tool_ref_limit=int(getattr(
                    self.cfg, "session_transcript_tool_refs", 3) or 3))
            self._maybe_t1_checkpoint(unit_id, domain)
            return (start, t1.last_seq())
        except Exception as exc:
            logger.debug("transcript-t1 单元收口写入失败（不阻断）：%s", exc)
            if self.trace is not None:
                try:
                    self.trace.log("session_transcript_t1_write_failed",
                                   unit_id, domain,
                                   error=f"{type(exc).__name__}: {exc}")
                except Exception as trace_exc:
                    logger.debug("T1 写入失败留痕失败（忽略）：%s", trace_exc)

    def _maybe_t1_checkpoint(self, unit_id: str = "",
                             domain_id: str = "") -> int | None:
        """2026-12-11 退役：旧「每单元收口 + 窗口驱动」折叠不再触发。

        新语义：当前轮 50k 局部压缩在任务终态（`SessionTranscript.freeze_round`）；
        单次调用总上下文 ≥70% 窗口的 T2 全局压缩在 `RunnerContext`
        （`_maybe_global_t1_compress`）。保留方法签名兼容旧调用。
        """
        return None

    @staticmethod
    def _commit_wave_t1(t1, results, *, order, wave_id, t2=None):
        """A5：波末按拓扑序提交 T1（raw delta + unit summary）。

        先把 delta 写入 T2 `unit_t1` 缓冲（durable）；崩溃后可由
        `_recover_t1_from_t2` 重放未提交 wave。返回 {unit_id: (start, end)}。
        """
        if t1 is None:
            return {}
        from wuxing.closure import is_internal_artifact
        from wuxing.session_transcript import render_unit_summary

        def _value(res, key, default=None):
            if isinstance(res, dict):
                return res.get(key, default)
            return getattr(res, key, default)

        def _paths(items):
            out = []
            for item in items or ():
                if isinstance(item, str):
                    path, kind = item, ""
                elif isinstance(item, dict):
                    path, kind = item.get("path"), item.get("kind", "")
                else:
                    path, kind = (getattr(item, "path", ""),
                                  getattr(item, "kind", ""))
                if (path and not is_internal_artifact(
                        {"path": str(path), "kind": str(kind or "")})):
                    out.append(str(path))
            return out

        def _order(res):
            return (order.get(str(_value(res, "unit_id", "")), 10**9),
                    str(_value(res, "unit_id", "")))

        task_id = str(getattr(t2, "task_id", "") or "")
        if t2 is not None:
            for res in results:
                unit_id = str(_value(res, "unit_id", ""))
                t2.unit_t1(
                    wave_id=wave_id, unit_id=unit_id,
                    topo_index=int(order.get(unit_id, 10**9)),
                    messages=list(_value(res, "t1_delta", ()) or ()))
        ranges: dict = {}
        for res in sorted(results, key=_order):
            unit_id = str(_value(res, "unit_id", ""))
            attempt = int(_value(res, "attempt", 1) or 1)
            start = t1.last_seq() + 1
            for message in _value(res, "t1_delta", ()) or ():
                clean = {k: v for k, v in message.items()
                         if not str(k).startswith("_")}
                t1.append_message(clean, lineage={
                    "task_id": task_id,
                    "fragment_id": unit_id, "unit_id": unit_id,
                    "attempt": attempt, "wave_id": str(wave_id),
                    "kind": str(message.get("_t1_kind") or
                                "assistant_text")})
            summary = render_unit_summary(
                unit_id=unit_id,
                domain=str(_value(res, "domain", "")),
                status=str(_value(res, "status", "")),
                artifacts=_paths(_value(res, "artifacts", ())),
                deliverables=_paths(_value(res, "deliverables", ())),
                reply=str(_value(res, "reply", "") or ""),
                verdict_fail=bool(_value(res, "verdict_fail", False)),
                failure_class=str(_value(res, "failure_class", "") or ""),
                error=str(_value(res, "error", "") or ""))
            t1.append_message(summary, lineage={
                "task_id": task_id,
                "fragment_id": unit_id, "unit_id": unit_id,
                "attempt": attempt, "wave_id": str(wave_id),
                "kind": "unit_summary"})
            ranges[unit_id] = (start, t1.last_seq())
        if t2 is not None:
            t2.wave_end(wave_id=wave_id, results=list(ranges), recheck={})
        return ranges

    @staticmethod
    def _recover_t1_from_t2(t1, t2_rows):
        """A5：崩溃恢复——把未提交的 unit_t1 缓冲按 wave/topo 顺序重放进 T1。

        以 T2 行的 task_id 做跨任务隔离（同会话 unit_id 会复用，仅靠
        unit_id 会把新任务的 pending 误判为已提交）。
        """
        if t1 is None:
            return []
        rows = list(t2_rows or ())
        pending_rows = [r for r in rows if r.get("kind") == "unit_t1"]
        task_ids = {str(r.get("task_id") or "") for r in pending_rows}
        done = set()
        for row in t1.rows():
            if row.get("kind") != "message":
                continue
            lineage = row.get("lineage") or {}
            if str(lineage.get("task_id") or "") not in task_ids:
                continue
            done.add(str(lineage.get("unit_id") or ""))
        pending = [r for r in pending_rows
                   if str(r.get("unit_id") or "") not in done]
        pending.sort(key=lambda r: (str(r.get("wave_id") or ""),
                                    int(r.get("topo_index") or 0),
                                    str(r.get("unit_id") or "")))
        for row in pending:
            unit_id = str(row.get("unit_id") or "")
            task_id = str(row.get("task_id") or "")
            for message in row.get("messages") or ():
                clean = {k: v for k, v in message.items()
                         if not str(k).startswith("_")}
                t1.append_message(clean, lineage={
                    "task_id": task_id,
                    "fragment_id": unit_id, "unit_id": unit_id,
                    "attempt": 1, "wave_id": str(row.get("wave_id") or ""),
                    "kind": str(message.get("_t1_kind") or
                                "assistant_text")})
        return pending

    def _note_auto_retry(self, emit, frag, kind, attempt, candidate, model=""):
        """S1-A：自动恢复记账（trace 审计 + 壳可见事件；失败不阻断）。"""
        if self.trace is not None:
            self.trace.log(
                "provider_fallback" if kind == "fallback" else "provider_retry",
                frag["fragment_id"], frag["domain"],
                kind=kind, attempt=attempt, candidate=candidate, model=model)
        try:
            emit(UnitAutoRetry(unit_id=frag["fragment_id"],
                               domain_id=frag["domain"], kind=kind,
                               attempt=attempt, candidate=candidate,
                               model=model))
        except Exception as exc:
            logger.debug("自动恢复事件发送失败（不阻断）：%s", exc)

    def _candidate_name(self, frag, candidate: int) -> str:
        """候选 provider 名（仅展示用；解析失败返回空——不阻断）。"""
        if self.llm_for is None:
            return ""
        try:
            p = self.llm_for(frag["domain"], frag.get("text"), candidate)
            return str(p.name()) if hasattr(p, "name") else ""
        except Exception:
            # 仅展示用（候选名解析失败不阻断任务）
            return ""

    def _attempt_unit(self, frag: dict, task_text: str, emit, done: dict,
                      resume_session: list | None = None,
                      cancel=None, references_text: str = "",
                      candidate_index: int = 0,
                      emit_started: bool = True,
                      l2_snapshot=None, prior_failure=None,
                      t1_watermark: int | None = None,
                      wave_id: str = "") -> UnitResult:
        """单次尝试（并发 worker 体；done 只读——依赖已满足才进就绪集）。"""
        if cancel is not None and cancel.is_set():
            # 壳 P1 对齐项②：已提交的 worker 也不得再开跑（取消优先）
            return UnitResult(unit_id=frag["fragment_id"],
                              domain_id=frag["domain"], status="cancelled",
                              error="cancelled by user")
        if bool(getattr(self.cfg, "completion_gate_enabled", False)):
            from wuxing.completion import missing_dependency_paths
            missing = missing_dependency_paths(done, frag, self.ws.root)
            if missing:
                return UnitResult(
                    unit_id=frag["fragment_id"], domain_id=frag["domain"],
                    status="failed",
                    error="dependency: missing " + "；".join(missing[:5]))
        runner = self._make_runner()
        runner.emit_event = emit  # P4 T1：状态机事件注入（原死属性接线）
        _t1_on = self._t1_active()
        plan_text, result_text, paths_str = self._dep_context(
            done, frag, include_content=not (_t1_on
                                            and frag.get("domain") == "verify"))
        params = {
            "goal": frag.get("text", task_text),
            "task": task_text,
            "references": references_text,   # 阶段 5（⑧）：任务级参考文件
            "plan": plan_text,
            "result": result_text,
            "paths": paths_str,
            "granularity": frag.get("granularity"),
            "fragment_key": frag.get("text", task_text),
            # L4 真跑发现：交付物语义注入（模型未知交付类型→探索不止）
            "deliverables": frag.get("deliverables") or [],
        }
        from wuxing import completion
        params["dependency_paths"] = "\n".join(
            completion.dependency_paths(done, frag))
        if frag.get("goal"):
            params = completion.augment_params(params, frag, self.ws)
        # 2026-11-20：失败/恢复上下文（重试优先；否则用 resume 带入的上次失败）
        _failure = (prior_failure if isinstance(prior_failure, dict)
                    else frag.get("_last_failure"))
        if isinstance(_failure, dict) and _failure:
            from wuxing.failure_context import build_failure_context
            params["failure_context"] = build_failure_context(
                failure_class=_failure.get("failure_class", ""),
                error=_failure.get("error", ""),
                attempts=int(_failure.get("attempts")
                             or frag.get("attempts") or 0),
                status=_failure.get("status", ""),
                source="retry" if prior_failure else "resume",
                language=str(getattr(self.cfg, "prompt_language", "zh")))
        # FSC（2026-09-11 设计）：匹配→同键锁→执行→retain；窗口机制（审计/切换）
        # B2（六轮审查）：延续段全程受 try 保护——match/审计/trace 异常也必须
        # 释放同键锁（原实现锁在 try 外获取——异常即永久占锁）
        # A1（2026-09-22）：来源开关——prefix=false 不匹配也不 retain
        from wuxing.context_sources import resolve as _resolve_sources
        _conv_name = ""
        try:
            _conv = getattr(self, "conversation", None)
            if _conv is not None:
                _conv_name = _conv.path.name
        except AttributeError:
            _conv_name = ""
        _src = _resolve_sources(
            self.state_root, conversation=_conv_name, unit=frag["fragment_id"],
            default_budget=int(getattr(self.cfg, "context_budget_tokens", 0) or 0))
        key = cont = None
        cont_msgs = None
        started = False
        locked = False
        if _src["prefix"] and self.session_pool is not None:
            from wuxing.session_pool import fsc_key
            # C 通道（A 阶段）：标签旁路注入——只并入键源（不改 prompt）
            _lbl = " ".join(f"工作流：{t}" for t in (frag.get("_fsc_labels") or []))
            _key_src = frag.get("text", "") + (("\n" + _lbl) if _lbl else "")
            key = fsc_key(frag["domain"], _key_src, paths_str)
            self.session_pool.note_fragment(key is not None)  # A2 覆盖率口径
        try:
            if self.session_pool is not None and key is not None:
                self.session_pool.acquire_key(key)  # 同键串行 + 持锁线程登记
                locked = True
                cont = (None if _t1_on else self.session_pool.match(
                    frag["domain"], key, self._task_round,
                    task_fp=self._task_fp,
                    scope_round=self._fsc_scope_round()))
                if self.trace is not None:
                    self.trace.log(
                        "fsc_l1_lookup", frag["fragment_id"], frag["domain"],
                        keyed=True, hit=cont is not None,
                        age=(self._task_round - cont.last_round) if cont else None,
                        chars=(cont.chars if cont else 0),
                        reuse=(cont.reuse if cont else 0))
                switch_ratio = None
                for ev in self.session_pool.drain_events():
                    if (ev.get("event") == "session_switched"
                            and ev.get("key") == key):
                        switch_ratio = ev.get("ratio")   # 阶段 4（⑩）：切换事件透出
                    if self.trace is not None:
                        # B3（六轮审查）：用事件自身键（事件可能被其它键的
                        # 单元 drain——用当前单位键会错配归属）
                        ev_key = ev.get("key") or key
                        self.trace.log(ev["event"], frag["fragment_id"],
                                       frag["domain"],
                                       key="|".join(sorted(ev_key[1])),
                                       ratio=ev.get("ratio"))
                if cont is not None:
                    cont_msgs = [dict(m) for m in cont.messages]
                    if getattr(cont, "stale", False):
                        _age = max(0, self._task_round - int(cont.last_round))
                        cont_msgs.insert(0, {
                            "role": "user",
                            "content": (
                                f"[FSC 陈旧提示] 此会话上次使用于 {_age} 轮前；"
                                "（或任务指纹已变化）；若与当前任务/计划/验收冲突，"
                                "以当前任务/计划/验收为准。")})
                    # A2（2026-09-22）：碎片消息三键裁剪（投影层；池/存档零改写）
                    from wuxing.context_edits import apply_unit_edits
                    from wuxing.context_sources import load_unit_edits
                    _edits = load_unit_edits(self.state_root, frag["fragment_id"])
                    if _edits:
                        cont_msgs, _skipped = apply_unit_edits(cont_msgs, _edits)
                        if self.trace is not None:
                            if _skipped:
                                self.trace.log("context_edit_skipped",
                                               frag["fragment_id"],
                                               frag["domain"],
                                               reason="fp_mismatch",
                                               count=len(_skipped))
                            if len(_skipped) < len(_edits):
                                self.trace.log("context_edit_applied",
                                               frag["fragment_id"],
                                               frag["domain"],
                                               applied=len(_edits) - len(_skipped))
                    if getattr(cont, "audit_pending", False):
                        # 60%：严格审查（方案 A——机制指令自查，一次）
                        w = max(1, self.session_pool.context_window)
                        cont_msgs.append({
                            "role": "user",
                            "content": f"[会话审计] 本会话已使用约 "
                                       f"{int(cont.chars / w * 100)}% 上下文——"
                                       f"请核对已有结论与产物的一致性，"
                                       f"确认无误后再继续。"})
                        self.session_pool.mark_audited(key)
                        emit(FscAudit(unit_id=frag["fragment_id"],
                                      domain_id=frag["domain"],
                                      ratio=round(cont.chars / w, 3)))
                        if self.trace is not None:
                            self.trace.log("session_audit", frag["fragment_id"],
                                           frag["domain"],
                                           key="|".join(sorted(key[1])))
                elif not _t1_on and self.session_pool.consume_switched(key):
                    # 阶段 4（⑩）：切换事件透出（auto_confirm 下同样可见）
                    emit(FscSwitch(unit_id=frag["fragment_id"],
                                   domain_id=frag["domain"],
                                   ratio=switch_ratio or 0.0))
                    if not self.auto_confirm:
                        # B4（六轮审查）：80% 切换需用户确认（设计 §4）——挂起该单元；
                        # 批准后续跑（新会话——旧会话已归档，匹配自然走新会话）
                        emit(UnitNeedsConfirm(unit_id=frag["fragment_id"],
                                              domain_id=frag["domain"],
                                              reason="会话窗口切换待确认",
                                              view=self._confirm_view(
                                                  frag, "session_switch"),
                                              impact=self._confirm_impact(frag)))
                        return UnitResult(unit_id=frag["fragment_id"],
                                          domain_id=frag["domain"],
                                          status="needs_confirm",
                                          error="confirm: 会话上下文窗口达到切换阈值")
            # FSC-L2（2026-11-15）：跨键只读连通层；不改源会话。
            # 2026-11-18：T1 生效时只监听（match/日志），不注入——防双重历史。
            _observe_only = self._t1_active()
            _l2_prefix = None
            _l2_digests = []
            if l2_snapshot is not None and _src["prefix"]:
                try:
                    _l2_cands = l2_snapshot.match(
                        key, frag["domain"], frag.get("domain_profile") or {},
                        frag.get("deliverables") or (),
                        allow_prefix=cont is None,
                        task_fp=self._task_fp)
                except Exception as exc:  # L2 是辅助层，失败不阻断
                    logger.debug("L2 匹配失败（不阻断）：%s", exc)
                    _l2_cands = []
                if (not _l2_cands and l2_snapshot.sessions
                        and self.trace is not None):
                    self.trace.log(
                        "fsc_l2_reject", frag["fragment_id"], frag["domain"],
                        keyed=key is not None,
                        key_parts=sorted(key[1]) if key else [],
                        profile=frag.get("domain_profile") or {},
                        nodes=len(l2_snapshot.sessions))
                for c in _l2_cands:
                    if self.trace is not None:
                        self.trace.log(
                            "fsc_l2_match", frag["fragment_id"], frag["domain"],
                            source=str(getattr(c.session, "unit_id", "")),
                            score=c.score, mode=c.mode, reason=c.reason,
                            locked=c.locked, profile_sim=c.profile_sim,
                            key_overlap=c.key_overlap,
                            stale=("stale" in c.reason),
                            same_domain=(str(getattr(c.session, "domain", ""))
                                         == str(frag["domain"])))
                if cont is not None:
                    # L1 已命中同一会话：按对象身份去重（unit_id 跨轮复用，
                    # 不能按 unit_id 过滤，否则会误删历史兄弟会话）。
                    _l2_cands = [c for c in _l2_cands
                                 if c.session is not cont]
                _prefix = next((c for c in _l2_cands
                                if c.mode == "prefix"
                                and getattr(c.session, "messages", None)), None)
                if cont is None and _prefix is not None and not _observe_only:
                    _src_key = _prefix.session.key
                    _copy_ok = False
                    if key is not None and _src_key == key:
                        # 当前单元已持同键锁（同线程）：快照只读复制安全。
                        cont_msgs = [dict(m) for m in _prefix.session.messages]
                        _copy_ok = True
                    elif self.session_pool.acquire_key(_src_key, blocking=False):
                        # 短临界区：持源锁复制，随后立即释放；不跨 run_unit。
                        try:
                            cont_msgs = [dict(m)
                                         for m in _prefix.session.messages]
                        finally:
                            self.session_pool.release_key(_src_key)
                        _copy_ok = True
                    if _copy_ok:
                        _l2_prefix = _prefix
                        if self.trace is not None:
                            self.trace.log("fsc_l2_prefix", frag["fragment_id"],
                                           frag["domain"],
                                           source=str(getattr(_prefix.session,
                                                              "unit_id", "")),
                                           score=_prefix.score)
                    else:
                        if self.trace is not None:
                            self.trace.log("fsc_l2_prefix_blocked",
                                           frag["fragment_id"], frag["domain"],
                                           source=str(getattr(_prefix.session,
                                                              "unit_id", "")))
                        if bool(getattr(self.cfg, "fsc_connected_locked_digest",
                                        True)):
                            _l2_digests = [replace(
                                _prefix, mode="digest",
                                reason="prefix_locked", locked=True)]
                else:
                    _l2_digests = [c for c in _l2_cands if c.mode == "digest"]
            if _observe_only and (_l2_prefix is not None or _l2_digests):
                if self.trace is not None:
                    self.trace.log(
                        "fsc_l2_observe_only", frag["fragment_id"],
                        frag["domain"],
                        prefix=bool(_l2_prefix),
                        digests=len(_l2_digests),
                        reason="session_transcript_t1")
                _l2_prefix = None
                _l2_digests = []
            if _l2_prefix is not None:
                params["result"] = (
                    str(params.get("result") or "") + "\n\n"
                    + l2_snapshot.label(_l2_prefix)
                    + "（前缀会话；若与当前任务冲突，以当前任务/计划/验收为准。）"
                ).strip()
            if _l2_digests:
                _l2_text = "\n\n".join(
                    t for t in (l2_snapshot.digest(c) for c in _l2_digests) if t)
                _l2_cap = max(200, int(getattr(
                    self.cfg, "fsc_connected_digest_chars", 4000)))
                if len(_l2_text) > _l2_cap:
                    _l2_text = _l2_text[:_l2_cap] + "…"
                if _l2_text:
                    params["result"] = (
                        str(params.get("result") or "") + "\n\n" + _l2_text
                    ).strip()
                    if self.trace is not None:
                        self.trace.log("fsc_l2_digest", frag["fragment_id"],
                                       frag["domain"],
                                       sources=[str(getattr(c.session, "unit_id", ""))
                                                for c in _l2_digests],
                                       chars=len(_l2_text))
            if emit_started:
                emit(UnitStarted(unit_id=frag["fragment_id"],
                                 domain_id=frag["domain"]))
            started = True
            if self.transcript is not None:
                self.transcript.unit_start(
                    unit_id=frag["fragment_id"], domain=frag["domain"],
                    goal=frag.get("text", task_text),
                    deps=frag.get("deps") or [],
                    deliverables=frag.get("deliverables") or [],
                    profile=frag["domain"], phase=frag["domain"])
            supplements = None
            if _t1_on:
                supplements = self._t1_supplements(frag, t1_watermark)
                if self.trace is not None:
                    self.trace.log(
                        "fsc_supplement", frag["fragment_id"], frag["domain"],
                        count=len(supplements),
                        chars=sum(len(s.text) for s in supplements),
                        policy=str(getattr(self.cfg,
                                           "fsc_l1_supplement_policy", "")),
                        items=[{"unit_id": s.unit_ids[0] if s.unit_ids else "",
                                "score": float(s.score),
                                "parts": dict(s.parts or {}),
                                "chars": len(s.text), "mode": s.mode}
                               for s in (supplements or ())],
                        dropped=[{"unit_id": d.key, "reason": d.reason}
                                 for d in getattr(
                                     self, "_last_supplement_dropped", ())],
                        budget={"total": int(getattr(
                                    self.cfg, "fsc_supplement_max_chars",
                                    8000) or 0),
                                "used": sum(len(s.text)
                                            for s in (supplements or ())),
                                "ratio": float(getattr(
                                    self.cfg,
                                    "fsc_l1_supplement_budget_ratio", 0) or 0)})
            _run_kw = {
                "resume_session": resume_session,
                "continue_from": cont_msgs,
                "cancel": cancel,
                "llm_candidate": candidate_index,
            }
            if frag.get("goal") and frag.get("_forced"):
                # 引擎插入的终态目标验收：机制必需，不挂起等人工确认
                _run_kw["bypass_confirm"] = True
            if t1_watermark is not None:
                _run_kw["t1_watermark"] = t1_watermark
            if supplements:
                _run_kw["supplements"] = supplements
            if _t1_on and frag.get("domain") == "verify":
                _vpaths = [p for p in str(paths_str or "").splitlines() if p]
                if _vpaths:
                    _run_kw["verify_paths"] = _vpaths
                _vplan = next((str(getattr(u, "unit_id", ""))
                               for u in done.values()
                               if getattr(u, "domain_id", "") == "plan"), "")
                if _vplan:
                    _run_kw["verify_plan_unit"] = _vplan
            res = runner.run_unit(frag["fragment_id"], frag["domain"], params,
                                  **_run_kw)
            res.precheck = bool(frag.get("precheck"))
            res.terminal = bool(frag.get("terminal"))
            if _t1_on:
                res._fsc_key = key
                res._fsc_seen_range = self.session_transcript.visible_range(
                    t1_watermark)
                res._fsc_wave_id = wave_id
                res._fsc_conversation_id = self.session_transcript.session_id
                res._fsc_profile = frag.get("domain_profile") or ()
                res._fsc_deliverables = frag.get("deliverables") or ()
        finally:
            if _src["prefix"] and self.session_pool is not None and key is not None:
                if started and not _t1_on:
                    try:
                        rec = self.session_pool.retain(
                            key, frag["domain"], getattr(runner, "_messages", []),
                            unit_id=frag["fragment_id"],
                            current_round=self._task_round, reused=cont is not None,
                            task_fp=self._task_fp,
                            profile=frag.get("domain_profile") or (),
                            deliverables=frag.get("deliverables") or (),
                            scope_round=self._task_round)
                        if self.trace is not None:
                            self.trace.log(
                                "session_reused" if cont is not None
                                else "session_created",
                                frag["fragment_id"], frag["domain"],
                                key="|".join(sorted(key[1])),
                                session_chars=(rec.chars if rec else 0),
                                reuse=(rec.reuse if rec else 0),
                                **({"session_src": cont.unit_id} if cont else {}))
                    except Exception as exc:
                        logger.debug("会话池记录失败（不阻断）：%s", exc)
                if locked:
                    self.session_pool.release_key(key)
        if self.transcript is not None:
            self.transcript.unit_end(
                unit_id=frag["fragment_id"], status=res.status,
                artifacts=[a.path for a in (res.artifacts or [])],
                evidence=list(getattr(res, "deliverables", None) or []),
                verdict=str(getattr(res, "verdict_fail", "")),
                failure_class=str(getattr(res, "failure_class", "") or ""),
                error=str(getattr(res, "error", "") or ""))
            if frag["domain"] == "plan" and res.status == "ok":
                _art = next((a.path for a in (res.artifacts or [])
                             if getattr(a, "kind", "") == "plan"), "")
                self.transcript.plan(plan_id=frag["fragment_id"],
                                     artifact=_art,
                                     unit_id=frag["fragment_id"],
                                     summary=str(getattr(res, "reply", "") or ""))
        if res.status == "needs_confirm":
            emit(UnitNeedsConfirm(unit_id=frag["fragment_id"],
                                  domain_id=frag["domain"],
                                  reason="关键碎片待确认",
                                  view=self._confirm_view(
                                      frag,
                                      self.runner.confirm_trigger(frag["domain"])),
                                  impact=self._confirm_impact(frag)))
        if res.status == "needs_answer":
            # E2-5（A10）：提问挂起事件（内容级信息补充——壳问题卡）
            from wuxing.events import UnitNeedsAnswer
            _pq = dict(getattr(res, "pending_question", None) or {})
            emit(UnitNeedsAnswer(unit_id=frag["fragment_id"],
                                 domain_id=frag["domain"],
                                 question_id=str(_pq.get("question_id", "")),
                                 questions=list(_pq.get("questions") or []),
                                 reason="执行中提问——请答复后继续",
                                 kind=str(_pq.get("kind", ""))))
        emit(UnitDone(unit_id=frag["fragment_id"], domain_id=frag["domain"],
                      status=res.status,
                      failure_class=getattr(res, "failure_class", "") or ""))
        for a in res.artifacts:
            emit(ArtifactWritten(unit_id=frag["fragment_id"], path=a.path, kind=a.kind))
        # 真测修复（REAL-4）：单元可能重写了产物——失效其缓存条目，后续单元的
        # 依赖注入必须读最新内容（FileCache 自身脏读/快照语义不变）
        self._invalidate_written(res)
        return res

    def _invalidate_written(self, res) -> None:
        """单元写出的路径 → 失效 file_cache 条目（REAL-4 跨单元陈旧读根因）。"""
        if self.file_cache is None or res is None:
            return
        invalidate = getattr(self.file_cache, "invalidate", None)
        if invalidate is None:
            return  # 测试樁/自定义缓存可不实现
        paths = list(getattr(res, "deliverables", None) or [])
        paths += [getattr(a, "path", "")
                  for a in (getattr(res, "artifacts", None) or [])]
        for p in paths:
            if p:
                try:
                    invalidate(str(p))
                except Exception as exc:
                    logger.debug("缓存失效失败（不阻断）：%s", exc)
