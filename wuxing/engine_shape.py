"""Engine 形状化子系统（骨架分期 P4/F-3c：自 engine.py 提取的方法组 + 模块函数）。

来源：`wuxing/engine.py`（2026-10-06 迁移；方法体/函数体逐字节保持）。
理由：F-3 巨型文件分期——形状化/分割/路由面落隔离模块（S-2 mixin 裁定）；engine 只做类基接线。
依赖：经 `self` 访问引擎状态（cfg/llm/shape_cache/registry/trace）；**不得 import engine**（守卫）。
"""
import copy
import logging
import pathlib
import time

from golden_ratio.path_weight import path_weights
from wuxing.domain_table import route_domain
from wuxing.router import route_fragment

logger = logging.getLogger(__name__)


def _dep_reachable(deps_map: dict, start: str, target: str) -> bool:
    """依赖图可达性：start 是否（传递地）依赖 target。"""
    stack = [str(start)]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur == str(target):
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(str(x) for x in deps_map.get(cur, []))
    return False


# P0-2 B（评估）：拆分质量观察指标——机械可算，不依赖模型自评。
_SHAPE_CONSTRUCTION_VERBS = ("编写", "撰写", "创建", "实现", "开发", "构建",
                             "生成", "新增", "添加")


def _shape_quality(frags: list) -> dict:
    """拆分质量指标：规模/域分布/文本重叠峰值/verify 构造信号（REAL-3 类）。"""
    frags = list(frags or [])
    domains: dict[str, int] = {}
    sets = []
    verify_construction = 0
    for f in frags:
        d = str(f.get("domain") or "")
        domains[d] = domains.get(d, 0) + 1
        t = str(f.get("text") or "")
        if d == "verify" and any(k in t for k in _SHAPE_CONSTRUCTION_VERBS):
            verify_construction += 1
        s = "".join(t.split())[:400]
        sets.append({s[i:i + 2] for i in range(max(0, len(s) - 1))})
    best = 0.0
    pair: list[str] = []
    for i in range(len(sets)):
        for j in range(i + 1, len(sets)):
            a, b = sets[i], sets[j]
            if not a or not b:
                continue
            jac = len(a & b) / len(a | b)
            if jac > best:
                best = jac
                pair = [str(frags[i].get("fragment_id")),
                        str(frags[j].get("fragment_id"))]
    return {"nodes": len(frags), "domain_dist": domains,
            "text_overlap_max": round(best, 3),
            "text_overlap_pair": pair,
            "verify_construction": verify_construction}


def _shape_quality_note(sq: dict) -> str:
    """拆分质量注记（报告可见——仅信号出现时；不阻断）。"""
    if not sq:
        return ""
    signals = []
    if float(sq.get("text_overlap_max") or 0) >= 0.6:
        pair = "×".join(str(x) for x in (sq.get("text_overlap_pair") or []))
        signals.append(f"文本重叠峰值 {sq.get('text_overlap_max')}（{pair}）")
    if int(sq.get("verify_construction") or 0) > 0:
        signals.append(f"verify 构造信号 {sq['verify_construction']} 个节点")
    if not signals:
        return ""
    dist = "/".join(f"{k}:{v}" for k, v in (sq.get("domain_dist") or {}).items())
    return ("[拆分质量] 节点 " + str(sq.get("nodes")) + f"（{dist}）；"
            + "；".join(signals) + "——留意职责重叠/域归属")


class EngineShapeMixin:
    def _apply_tier_budget(self, effective: str) -> None:
        """G1（2026-11-22）：升档后以原始配置为底重放目标档预算/开关。

        只在 effective 与当前档不同时切换；以 `_base_cfg`（Engine 初始化前的
        配置）为底，保证 fast→normal 能回滚 4 轮/3 预算与 fast 专属开关，
        且不覆盖用户显式配置（normal overrides 为空）。
        """
        target = str(effective or "")
        if not target or target == str(getattr(self, "_speed_tier", "")):
            return
        base = getattr(self, "_base_cfg", None)
        if base is None:
            return
        import dataclasses

        from wuxing.speed_tiers import apply_speed_tier
        self.cfg = apply_speed_tier(
            dataclasses.replace(base, speed_tier=target))
        self._speed_tier = str(getattr(self.cfg, "speed_tier", target))

    def _dag_replay_fragments(self, task_text: str, conversation=None):
        """Wave3 Phase 3：消费账本最新 revision（默认 off；无完整 text 不回放）。"""
        if self.isolated or not bool(getattr(
                self.cfg, "dag_ledger_consume_enabled", False)):
            return None
        if not bool(getattr(self.cfg, "dag_ledger_enabled", False)):
            return None
        from wuxing.dag_ledger import current_revision, load_ledger
        path = None
        try:
            path = self._dag_ledger_path_for(task_text, conversation)
            ledger = load_ledger(path)
        except (ValueError, OSError) as exc:
            if self.trace is not None:
                self.trace.log("dag_ledger_error", "", "",
                               path=str(path or ""),
                               error=f"{type(exc).__name__}: {exc}")
            return None
        if not ledger:
            return None
        cur = current_revision(ledger) or {}
        raw = cur.get("fragments") or ()
        if not raw or any(not f.get("text") for f in raw):
            return None
        frags = [dict(f, _forced=True) for f in raw]
        if not frags:
            return None
        if self.trace is not None:
            self.trace.log("dag_fragments_replayed", "", "",
                           revision=cur.get("revision_id"),
                           seq=cur.get("seq"), owner=cur.get("owner"),
                           count=len(frags))
        return frags

    def _build_fragments(self, task_text: str, conversation=None,
                         ledger_task: str | None = None) -> list:
        """真实形态：golden_ratio 形状化（mock/真LLM）+ 分割 → Fragment → 域路由。

        B1 拆分（P13 审查行动项）：_shape_or_cached（形状化+缓存）/ _segment_to_frags（分割+路由）/
        _ensure_plan（补链）——单一职责。
        ledger_task：账本键的原始任务文本（theroad 的 shape 输入含地图摘要，不能用作键）。
        """
        from wuxing.usage_tracker import UsageTracker
        replay = self._dag_replay_fragments(ledger_task or task_text,
                                            conversation)
        _fixed = getattr(self, "_fixed_fragments", None)
        if replay is not None:
            frags = copy.deepcopy(replay)
        elif _fixed is not None:
            # 实验回放（2026-11-22 批4 A/B）：跳过形状化 LLM，但仍走档位/
            # simple_path/lint 后处理，保证固定形状与真实路径语义一致。
            frags = copy.deepcopy(list(_fixed))
        else:
            _ut = UsageTracker(self.llm)
            _t0 = time.perf_counter()
            _snap = _ut.snapshot()
            try:
                dag, shape, gr_llm = self._shape_or_cached(task_text)
                frags = self._segment_to_frags(dag, shape, gr_llm, task_text)
            finally:
                # E0-6：形状化+分割全过程 LLM 调用 → 辅助账目（缓存命中时为空）
                self._record_aux_call("shape", _ut.since(_snap), t0=_t0)
        # 2026-11-22 F2/F3：自动档位（默认 on）——决定域上限；fast 不补 plan
        # G2（2026-12-06）：域上限是硬约束，与 auto_tier 无关；auto_tier 只控制
        # 自动决策（decide_tier）。显式档位请求超出上限时仍须升级，不静默丢域。
        _tier_effective = None
        _tier = ""
        _signals = {}
        from wuxing.tier_policy import apply_tier_policy, decide_tier
        if bool(getattr(self.cfg, "auto_tier", False)):
            _tier, _signals = decide_tier(frags, task_text, self.cfg)
        else:
            from wuxing.speed_tiers import normalize_tier
            _tier = normalize_tier(getattr(self.cfg, "speed_tier", "fast"))
        frags, _tinfo = apply_tier_policy(frags, tier=_tier)
        _tier_effective = str(_tinfo.get("effective_tier") or "normal")
        self._apply_tier_budget(_tier_effective)
        if self.trace is not None:
            self.trace.log("shape_tier", "", "", tier=_tier,
                           effective=_tier_effective,
                           escalated=bool(_tinfo.get("escalated")),
                           budget=int(getattr(
                               self.cfg, "max_unit_budget", 0) or 0),
                           rounds=int(getattr(
                               self.cfg, "max_loop_rounds", 0) or 0),
                           signals=_signals)
        # 2026-11-20（速度批次）：简单任务快速路径——跳过冗余 plan
        _simple = None
        if bool(getattr(self.cfg, "simple_task_fast_path_enabled", False)):
            from wuxing.simple_path import plan_skip_candidate
            _simple = plan_skip_candidate(
                frags, skip_verify=bool(getattr(
                    self.cfg, "simple_task_skip_verify_enabled", False)))
            if _simple is not None:
                frags, _dropped = _simple
                if self.trace is not None:
                    self.trace.log("shape_simple_path", "", "",
                                   dropped=",".join(_dropped),
                                   units=len(frags))
        if _simple is None and _tier_effective != "fast":
            self._ensure_plan(frags, task_text)
        # P8.1 条件域语义扫描：user 专用短语命中 → 激活 user 域 → 重路由
        self._sync_conditional_domains(frags)
        if _tier_effective is not None:
            # 条件域激活可能新增 user 等域——再按档位上限收敛/升级一次
            from wuxing.tier_policy import apply_tier_policy
            frags, _tinfo2 = apply_tier_policy(
                frags, tier=_tier_effective)
            _tier_effective = str(_tinfo2.get("effective_tier")
                                  or _tier_effective)
            self._apply_tier_budget(_tier_effective)
            if (self.trace is not None and _tinfo2.get("escalated")):
                self.trace.log("shape_tier", "", "", tier=_tier,
                               effective=_tier_effective,
                               escalated=True,
                               budget=int(getattr(
                                   self.cfg, "max_unit_budget", 0) or 0),
                               rounds=int(getattr(
                                   self.cfg, "max_loop_rounds", 0) or 0),
                               signals=_signals)
        # P1-2（用户裁决 Q1=B）：拆分 lint——机械校验 + 防御性处置（失败不阻断）
        _lint_note = ""
        try:
            from wuxing.shape_lint import apply_shape_lint
            frags, _lint, _lint_note = apply_shape_lint(frags)
            if self.trace is not None and (
                    _lint.get("reroute_ids") or _lint.get("dangling")
                    or _lint.get("deliverable_overlaps")
                    or _lint.get("verify_anchored")
                    or int(_lint.get("components") or 0) > 1):
                self.trace.log(
                    "shape_lint", "", "",
                    rerouted=",".join(_lint.get("reroute_ids") or []),
                    deps_stripped=len(_lint.get("dangling") or {}),
                    deliverable_overlaps=len(
                        _lint.get("deliverable_overlaps") or []),
                    overlaps_serialized=len(
                        _lint.get("overlap_serialized") or []),
                    verify_anchored=len(_lint.get("verify_anchored") or {}),
                    components=int(_lint.get("components") or 0),
                    no_execute=bool(_lint.get("no_execute")))
        except Exception:
            _lint_note = ""
        # P0-2 B（评估）：拆分质量观察（trace + 报告注记——不阻断；lint 修复后度量）
        try:
            _sq = _shape_quality(frags)
            if self.trace is not None:
                self.trace.log("shape_quality", "", "", **_sq)
            self._shape_quality_note = _shape_quality_note(_sq)
        except Exception:
            self._shape_quality_note = ""
        if _lint_note:
            self._shape_quality_note = (
                _lint_note + ("\n\n" + self._shape_quality_note
                              if self._shape_quality_note else ""))
        frags = self._ensure_goal_verify(frags, ledger_task or task_text)
        return frags

    def _default_shape_llm(self):
        """默认模型的形状化客户端（2026-09-19 用户裁决：非域级、非供应商专用）。

        解析 cfg.llm（含 providers 引用）→ 凭据可用（env > 凭据存储）→ 适配引擎
        默认 provider；mock/未配置/无凭据/构造失败 → None（调用方降级 mock 并提示）。
        """
        spec = getattr(self.cfg, "llm", None)
        if not spec or str(spec).strip().lower() == "mock":
            return None
        try:
            from wuxing.llm.factory import resolve_api_key_for
            if not resolve_api_key_for(spec, getattr(self.cfg, "providers", None),
                                       allow_stored_credentials=not self.isolated):
                return None
            provider = getattr(self, "llm", None)
            if provider is None or type(provider).__name__ == "MockLlmProvider":
                return None
            from wuxing.llm.shape_adapter import DefaultModelShapeLlm
            return DefaultModelShapeLlm(provider, model_name=str(spec))
        except Exception:
            # 形状化模型不可用（凭据/构造失败）→ None（调用方降级 mock）
            return None

    def _shape_or_cached(self, task_text):
        """形状化 + 缓存（P9 R2）：命中直接取 DAG，未命中调用后写缓存。

        2026-09-18（用户裁决）：真实形状化默认开；无凭据 → mock 降级 +
        引导提示（_shape_notice）；降级结果不写缓存（配好凭据后可重跑真实形状化）。
        """
        from golden_ratio.calibrate import build_dag
        from golden_ratio.config import AlgorithmConfig
        from golden_ratio.difficulty import compute_shape
        from golden_ratio.llm import MockLLM as GrMockLLM
        cached = self.shape_cache.get(task_text) if hasattr(self, "shape_cache") else None
        if cached is None and hasattr(self, "shape_cache") \
                and self.shape_cache.similar_threshold > 0:
            # P1 T3：形状化语义复用（标点/空白微漂移——真 LLM 形状化昂贵，免调用）
            cached, _sim = self.shape_cache.similar_get(task_text)
        if cached:
            dag = build_dag(cached)
            return dag, compute_shape(dag, AlgorithmConfig()), GrMockLLM()
        fallback_mock = False
        if self.cfg.use_real_shape:
            gr_llm = self._default_shape_llm()
            if gr_llm is None:
                self._shape_notice = (
                    "[形状化提示] 真实形状化已开启，但默认模型不可用"
                    "（未选择模型或缺少凭据）——本次使用 mock 形状化。\n"
                    "配置：设置 → 模型与供应商（选择默认模型并保存其密钥）；\n"
                    "关闭本机制：设置 → 机制调优 → 真实形状化。"
                    "（形状化使用默认模型，与域级路由无关）")
                gr_llm = GrMockLLM()
                fallback_mock = True
        else:
            gr_llm = GrMockLLM()
        from golden_ratio.shape import shape_task
        dag, shape = shape_task(task_text, gr_llm)
        # 4B-2：mock 形状只留内存（供同进程/A-B 复用），不落盘——显式
        # use_real_shape=false 也会污染 shape_cache；无凭据降级连内存也不写。
        if hasattr(self, "shape_cache") and not fallback_mock:
            self.shape_cache.put(task_text, {
                "nodes": [{"id": n.id, "text": n.text,
                            "domain": dict(n.domain_dist),
                            "trades": list(n.trades),
                            "complexity": n.complexity,
                            "deliverable": n.deliverable,
                            "weight": n.color_weight}
                           for n in dag.nodes],
                "edges": [[a, b] for a, b in dag.edges],
            }, persist=not isinstance(gr_llm, GrMockLLM))
        return dag, shape, gr_llm

    def _cut_hook(self):
        """Phase 3：返回 segment 切割回调；默认 off / 无 key → None。

        缺 key 是配置错误：不静默吞掉——写日志并回退机械分割。
        """
        cfg = getattr(self, "cfg", None)
        if cfg is None or not bool(getattr(cfg, "arbiter_enabled", False)):
            return None
        points = tuple(getattr(cfg, "arbiter_choice_points", ()) or ())
        if "segment" not in points:
            return None
        from wuxing.arbiter.jev import ArbiterConfigError, JevArbiter
        try:
            arbiter = JevArbiter.from_config(cfg)
        except ArbiterConfigError as exc:
            logger.warning("仲裁未启用（回退机械分割）：%s", exc)
            return None
        if arbiter is None:
            return None
        from wuxing.arbiter.cut import make_cut_hook
        journal = None
        if bool(getattr(cfg, "arbiter_journal", True)):
            from wuxing.arbiter.journal import DecisionJournal
            root = getattr(self, "state_root", None)
            if root:
                journal = DecisionJournal(
                    pathlib.Path(root) / ".wuxing" / "arbiter"
                    / "decisions.jsonl")
        return make_cut_hook(
            arbiter, cfg=cfg, journal=journal,
            shadow=bool(getattr(cfg, "arbiter_shadow", True)))

    def _segment_to_frags(self, dag, shape, gr_llm, task_text) -> list:
        """分割 + 域路由：Fragment → dict 列表（B1 拆分）。"""
        from golden_ratio.segment import segment
        frags_gr = segment(dag, shape, gr_llm, cut_hook=self._cut_hook())
        pw = path_weights(dag)
        node_by_id = {n.id: n for n in dag.nodes}
        cfg = getattr(self, "cfg", None)
        use_router = bool(getattr(cfg, "domain_router_enabled", False))
        shadow = bool(getattr(cfg, "domain_router_shadow", True))
        prior = float(getattr(cfg, "domain_router_prior_weight", 0.25))
        margin = float(getattr(cfg, "domain_router_margin", 0.08))
        trace = getattr(self, "trace", None)
        frags = []
        for f in frags_gr:
            texts = " ".join(n.text for n in dag.nodes if n.id in f.node_ids)
            node_ids = list(f.node_ids)
            deliverables = sorted(set(f.deliverables))
            trades = sorted({
                str(t) for nid in node_ids
                for t in (getattr(node_by_id.get(nid), "trades", None) or [])
                if t
            })
            deliverable = deliverables[0] if len(deliverables) == 1 else ""
            old_domain = route_fragment(texts)
            decision = route_domain(
                texts, open_dist=f.domain_dist, deliverable=deliverable,
                trades=trades, prior_weight=prior, margin=margin)
            domain = decision["domain"] if use_router else old_domain
            if (shadow and not use_router and trace is not None
                    and old_domain != decision["domain"]):
                trace.log(
                    "domain_route_shadow", f.fragment_id, domain,
                    old=old_domain, new=decision["domain"],
                    profile=decision["profile"], margin=decision["margin"],
                    source=decision["source"])
            mass = sum(pw.get(nid, 0.0) for nid in node_ids)
            urgency = max((pw.get(nid, 0.0) for nid in node_ids), default=0.0)
            frags.append({
                "fragment_id": f.fragment_id,
                "domain": domain,
                "deps": list(f.upstream),
                "text": texts,
                # 智脑分级（三级参照表）：碎片粒度占比（segment size / shape total）
                "granularity": round(f.size / shape.total_size, 4)
                if getattr(shape, "total_size", 0) else None,
                # L4 真跑发现：交付物语义（模型未知交付类型→探索不止）
                "deliverables": deliverables,
                # Phase 1（2026-11-15）：确定性四域 profile 与路径权（默认仅携带）
                "domain_profile": decision["profile"],
                "domain_open_dist": dict(f.domain_dist),
                "domain_context": {"deliverable": deliverable,
                                   "trades": trades},
                "domain_source": decision["source"] if use_router else "keyword",
                "weight": round(mass, 6),
                "path_weight": round(urgency, 6),
            })
        return frags

    def _ensure_plan(self, frags: list, task_text: str):
        """plan 补链（规划总是需要——不机械补 verify，语义命中才启用）。"""
        domains = {x["domain"] for x in frags}
        if "plan" not in domains:
            frags.insert(0, {"fragment_id": "F-plan0", "domain": "plan",
                             "deps": [], "text": task_text, "_forced": True,
                             "domain_profile": {"plan": 1.0, "execute": 0.0,
                                                "verify": 0.0, "user": 0.0},
                             "domain_source": "forced",
                             "weight": 1.0, "path_weight": 1.0})
        # 2026-11-09 设计 v0.2：plan 依赖边（默认关；不改现有两阶段调度）
        if getattr(self.cfg, "plan_barrier_enabled", False):
            plan_ids = [f["fragment_id"] for f in frags
                        if f.get("domain") == "plan"]
            if plan_ids:
                deps_map = {f["fragment_id"]: list(f.get("deps") or [])
                            for f in frags}
                for f in frags:
                    if f.get("domain") not in ("execute", "verify", "user"):
                        continue
                    deps = list(f.get("deps") or [])
                    for pid in plan_ids:
                        if pid == f["fragment_id"] or pid in deps:
                            continue
                        # 若 plan 已（传递地）依赖本碎片，加边会成环——跳过
                        if _dep_reachable(deps_map, pid, f["fragment_id"]):
                            continue
                        deps.append(pid)
                        deps_map[f["fragment_id"]] = deps
                    f["deps"] = deps

    def _ensure_goal_verify(self, frags: list, task_text: str) -> list:
        """完成真实性门：每个 execute 任务补一个终态目标 verify（幂等）。

        既有 verify 不删除——它成为前置/中间验收；新碎片是唯一终态权威。
        目标产物契约（扩展名/显式路径/起始时间）随碎片持久化，resume 可复用。
        """
        if not bool(getattr(self.cfg, "completion_gate_enabled", False)):
            return frags
        frags = list(frags or [])
        if any(f.get("goal") for f in frags):
            return frags
        if not any(f.get("domain") == "execute" for f in frags):
            return frags
        from wuxing import completion

        goal = completion.requested_goal(
            task_text, since=float(getattr(self, "_task_started_at", 0) or 0))
        deps = [str(f.get("fragment_id")) for f in frags
                if f.get("fragment_id")]
        existing = set(deps)
        frag_id = "F-verify-goal"
        if frag_id in existing:
            frag_id = "F-verify-goal-2"
        frag = {
            "fragment_id": frag_id,
            "domain": "verify",
            "deps": deps,
            "text": ("请验收（任务目标终态验收）：" + str(task_text or "")[-1200:]
                     + "\n必须核对最终交付物是否真实完成用户目标；计划、方案、"
                       "报告、样片、验证记录都不得替代最终产物。"
                       "若依赖产物出现“未达成/未交付/不通过/status=failed”，"
                       "结论必须不通过。"),
            "granularity": 1.0,
            "deliverables": ["decision"],
            "domain_profile": {"plan": 0.0, "execute": 0.0,
                               "verify": 1.0, "user": 0.0},
            "domain_source": "engine",
            "weight": 0.1,
            "path_weight": 0.1,
            "attempts": 0,
            "terminal": True,
            "precheck": False,
            "_forced": True,
            "goal": goal,
        }
        frags.append(frag)
        if self.trace is not None:
            self.trace.log("completion_goal_verify_added", frag_id,
                           "verify",
                           extensions=",".join(goal.get("extensions") or []),
                           paths=len(goal.get("paths") or []),
                           deps=len(deps))
        return frags

    def _sync_conditional_domains(self, frags: list):
        """P8.1：条件域激活 + 重路由（命中未启用条件域 → 回退语义域）。"""
        # 扫描：原始语义命中（不带 active）——条件域命中 → 激活
        for f in frags:
            raw_d = route_fragment(f["text"])
            if self.registry.is_conditional(raw_d):
                self.registry.activate([raw_d])
        # 重路由（带启用集）；_forced 碎片（引擎决策）不被覆盖
        active = set(self.registry.active_ids())
        cfg = getattr(self, "cfg", None)
        use_router = bool(getattr(cfg, "domain_router_enabled", False))
        prior = float(getattr(cfg, "domain_router_prior_weight", 0.25))
        margin = float(getattr(cfg, "domain_router_margin", 0.08))
        for f in frags:
            if f.get("_forced"):
                continue
            if not use_router:
                f["domain"] = route_fragment(f["text"], active=active)
                continue
            ctx = f.get("domain_context") or {}
            decision = route_domain(
                f["text"], open_dist=f.get("domain_open_dist"),
                deliverable=str(ctx.get("deliverable") or ""),
                trades=ctx.get("trades") or (), prior_weight=prior,
                margin=margin, active=active)
            f["domain"] = decision["domain"]
            f["domain_profile"] = decision["profile"]
            f["domain_source"] = decision["source"]
