"""Runner 装配/上下文子系统（骨架分期 P7/F-3f：自 runner.py 提取的方法组）。

来源：`wuxing/runner.py`（2026-10-06 迁移；方法体逐字节保持）。
理由：F-3 巨型文件分期——装配/上下文面落隔离模块（mixin 组合）；**不得 import engine**（守卫）。
"""

import logging

from wuxing.runner_support import _requires_test_run

logger = logging.getLogger(__name__)

# 批6b-part2b：T1 旧装配顺序（与 ContextPipeline.ORDER 独立——等价性守卫）。
_T1_LEGACY_ORDER = ("system", "header", "skills", "t1", "supplements",
                    "shared", "extensions", "prompt")


def _legacy_t1_messages(layers) -> tuple:
    """按旧 T1 顺序拼层（不复制 dict——与接线前行为一致）。"""
    by_name = {str(layer.name): layer for layer in layers}
    out: list = []
    for name in _T1_LEGACY_ORDER:
        layer = by_name.get(name)
        if layer is not None:
            out.extend(layer.messages or ())
    return tuple(out)


def _verify_t1_filter(messages: list, verify_plan_unit: str = "") -> list:
    """B4：verify 只留 plan/任务/失败 header；execute raw 不进验收视图。"""
    plan_units = ({str(verify_plan_unit)} if verify_plan_unit else set())
    kept: list = []
    for message in messages or ():
        kind = str(message.get("_t1_kind") or "")
        unit = str(message.get("_unit_id") or "")
        domain = str(message.get("_domain") or "")
        if (message.get("_checkpoint") or message.get("_pinned")
                or message.get("_pinned_ledger")):
            kept.append(message)
            continue
        if (kind in ("plan", "user_turn", "closure", "ledger", "unit_header")
                or message.get("_closure_id")):
            kept.append(message)
            continue
        if kind == "unit_summary":
            if (domain == "plan" or unit in plan_units
                    or "状态：ok" not in str(message.get("content") or "")):
                kept.append(message)
            continue
    return kept


class RunnerContextMixin:
    # ---- Q1 拆分：run_unit 子步骤（行为保持——逐字迁移） ----

    def _resolve_unit_mode(self, domain, domain_id) -> tuple:
        """模式解析 + 域工具白名单（pure 核心集过滤 + 检索选择）。

        返回 (whitelist, minimal, pure, conv_name)。
        """
        from wuxing.session_modes import resolve as _resolve_mode
        _conv_name = ""
        try:
            if self.conversation is not None:
                _conv_name = self.conversation.path.name
        except AttributeError:
            _conv_name = ""
        _mode = _resolve_mode(
            self.ws.root, conversation=_conv_name,
            default=getattr(self.cfg, "mode_default", "minimal-standard"))
        _minimal = _mode["mode"] == "minimal"
        _pure = _minimal and _mode["variant"] == "pure"
        whitelist = self.tools.filter(domain.tool_whitelist, domain_id=domain_id)
        if _pure:
            _core = set(getattr(self.cfg, "minimal_pure_tools", ()) or ())
            whitelist = [t for t in whitelist if t.name() in _core]
        # L2-3（FC 层2）→ C-3：工具检索输入改为**域级键**（同域碎片 tools 参数
        # 一致——跨碎片前缀稳定；碎片文本不参与——MCP 大集场景前缀优先）。
        # engine_level 工具强制保留；确定性选择（同输入同结果）
        whitelist = self._select_tools(
            whitelist, f"域 {domain_id} {domain.title}")
        return whitelist, _minimal, _pure, _conv_name

    def _apply_context_budget(self, llm, src, unit_id, domain_id,
                              sizes) -> None:
        """A3（2026-09-22）/G7（2026-09-26）：窗口预算强制（会话预算优先；
        自动链滞回；0=关闭；优先级裁剪；仅投影层——池/存档零改写）。
        """
        from wuxing.context_budget import apply_auto_trim, effective_budget
        from wuxing.context_preview import estimate_tokens
        _window = 0
        try:
            _spec = llm.spec() if hasattr(llm, "spec") else ""
        except Exception:
            _spec = ""
        from wuxing.context_window import resolve_context_window
        _window = resolve_context_window(
            _spec, getattr(self.cfg, "model_context_windows", None),
            getattr(self.cfg, "default_context_window", 200_000))
        _est_total = sum(estimate_tokens(str(m.get("content", "")))
                         for m in self._messages)
        _trigger = effective_budget(
            self.cfg, _window,
            session_budget=int(src.get("budget_tokens") or 0))
        if (_trigger > 0 and _est_total > _trigger
                and bool(getattr(self.cfg, "auto_compact_llm_enabled", False))):
            # G7：LLM 摘要链——压缩行自下一轮装配生效；本轮由机械链兜底
            self._compact_llm_history(unit_id, _trigger, _window)
        self._messages, _trimmed, _budget_used, _auto = apply_auto_trim(
            self._messages, self.cfg, _window, estimate_tokens,
            session_budget=int(src.get("budget_tokens") or 0))
        _over_budget = any(t.get("key") == "over_budget"
                           for t in (_trimmed or ()))
        _over_target = any(t.get("key") == "over_target"
                           for t in (_trimmed or ()))
        if _over_target:
            sizes["context_over_target"] = True
            if self.trace is not None:
                try:
                    _cap = max(0, int(_window or 0) - int(getattr(
                        self.cfg, "auto_trim_output_reserve_tokens", 8192)
                        or 0))
                except (TypeError, ValueError):
                    _cap = 0
                self.trace.log("context_over_target", unit_id, domain_id,
                               budget_tokens=_budget_used, cap_tokens=_cap,
                               auto=_auto, **self._trace_fields())
        if _over_budget:
            sizes["context_over_budget"] = True
            if self.trace is not None:
                self.trace.log("context_over_budget", unit_id, domain_id,
                               budget_tokens=_budget_used, auto=_auto,
                               **self._trace_fields())
        if _trimmed:
            sizes["history_chars"] = sum(
                len(str(m.get("content", ""))) for m in self._messages
                if str(m.get("content", "")).startswith("[会话历史]"))
            if self.trace is not None:
                self.trace.log("context_trimmed", unit_id, domain_id,
                               trimmed=_trimmed, budget_tokens=_budget_used,
                               auto=_auto, **self._trace_fields())

    def _maybe_global_t1_compress(self, t1, system_text, prompt,
                                  skill_index_msg=None, ext_seg_msg=None):
        """Q5/Q6：单次调用总上下文 ≥ 模型窗口 70% → T2 全局大幅度压缩。

        只在存在冻结前缀时触发；常开、无用户开关；阈值数值可调（>0）。
        """
        if t1 is None or not getattr(self.cfg, "session_transcript_enabled", False):
            return None
        if not hasattr(t1, "frozen_prefix"):
            return None
        try:
            pref = getattr(t1, "stable_prefix", None)
            frozen = pref() if callable(pref) else t1.frozen_prefix()
        except Exception:
            # 冻结前缀读取失败 → 不触发全局压缩（不阻断装配）
            return None
        from wuxing.context_preview import estimate_tokens
        from wuxing.context_window import resolve_context_window
        cfg = self.cfg
        try:
            llm = getattr(self, "llm", None)
            spec = llm.spec() if llm is not None and hasattr(llm, "spec") else ""
        except Exception:
            spec = ""
        try:
            window = resolve_context_window(
                spec, getattr(cfg, "model_context_windows", None),
                getattr(cfg, "default_context_window", 200_000))
        except Exception:
            window = int(getattr(cfg, "default_context_window", 200_000)
                         or 200_000)
        if window <= 0:
            return None
        parts = [str(system_text or ""), str(prompt or "")]
        for msg in (skill_index_msg, ext_seg_msg):
            if isinstance(msg, dict):
                parts.append(str(msg.get("content") or ""))
        total = sum(estimate_tokens(p) for p in parts if p)
        schemas = getattr(self, "_tool_schemas", None)
        if schemas:
            try:
                import json as _json
                total += estimate_tokens(_json.dumps(schemas, ensure_ascii=False))
            except Exception as exc:
                logger.debug("工具 schema 估算跳过（不阻断）：%s", exc)
        total += sum(estimate_tokens(str(m.get("content", "")))
                     for m in frozen)
        try:
            cur = t1.current_messages(include_summaries=True)
        except Exception:
            cur = []
        if not frozen and not cur:
            return None
        total += sum(estimate_tokens(str(m.get("content", ""))) for m in cur)
        ratio = total / float(window)
        try:
            threshold = float(getattr(cfg, "t1_global_compress_ratio", 0.70)
                              or 0.70)
        except (TypeError, ValueError):
            threshold = 0.70
        if ratio < threshold:
            return None
        try:
            keep = int(getattr(cfg, "t1_compress_keep_tokens", 16384)
                       or 16384)
        except (TypeError, ValueError):
            keep = 16384
        res = t1.compact_frozen_chunks(force=True, keep_tokens=keep,
                                       include_current=True)
        trace = getattr(self, "trace", None)
        if res is not None and trace is not None:
            try:
                trace.log("t1_global_compress", "", "",
                          ratio=round(ratio, 4), threshold=threshold,
                          window=window,
                          tokens_before=res.get("tokens_before"),
                          tokens_after=res.get("tokens_after"))
            except Exception as exc:
                logger.debug("t1_global_compress trace 失败（忽略）：%s", exc)
        return res

    def _build_unit_messages(self, unit_id, prompt, system_text, *,
                             conv_name, resume_session, continue_from,
                             skill_index_msg, ext_seg_msg, pure,
                             domain_id: str = "",
                             failure_context: str = "",
                             t1_watermark: int | None = None,
                             supplements=None, verify_paths=None,
                             verify_plan_unit: str = "",
                             shared_deps=(), shared_paths=()) -> tuple:
        """A1/B 期：消息装配（resume/continue/首轮分支 + 摘要/历史/技能/扩展/共享）
        + 注入段长记录。返回 (messages, sizes, src)。

        S5-A/S5-B（A13 裁决 2026-10-06）：首轮分支历史前置于摘要（append-only
        前缀位——跨轮增量可命中）；折叠时发 trace `history_folded`。
        """
        # A1（2026-09-22）：会话级来源开关（默认全开——旧数据装配字节不变）
        from wuxing.context_sources import resolve as _resolve_sources
        # conv_name 已在模式解析段计算（复用——不重复取会话名）
        src = _resolve_sources(
            self.state_root, conversation=conv_name, unit=unit_id,
            default_budget=int(getattr(self.cfg, "context_budget_tokens", 0) or 0))
        # B 期（2026-09-22）：真实注入段长（实测参考——上下文投影数据源）
        # 精化（2026-09-23）：同步记录同源 token 估算——预览预算映射与真实装配同口径
        from wuxing.context_preview import estimate_tokens as _est_tokens
        sizes = {"system_chars": len(system_text),
                 "system_est_tokens": _est_tokens(system_text),
                 "skills_chars": 0, "extensions_chars": 0, "history_chars": 0,
                 "digest_chars": 0, "continue_chars": 0, "shared_chars": 0}
        _t1 = getattr(self, "session_transcript", None)
        _t1_active = (_t1 is not None and bool(getattr(
            self.cfg, "session_transcript_enabled", False)))
        if _t1_active:
            self._maybe_global_t1_compress(_t1, system_text, prompt,
                                           skill_index_msg, ext_seg_msg)
        self._t1_manifest = None
        _manifest_emitted = False
        from wuxing.prompt_builder import (
            build_conversation_msg,
            build_prev_digest_msg,
            build_shared_msg,
        )
        messages: list = []
        # A2b：共享段在 T1 路径前置到 prompt 之前；其他路径保持原尾部位置。
        _shared_msg = None if pure else build_shared_msg(
            self.shared, unit_id, query_text=str(prompt or ""),
            scoring_enabled=bool(getattr(
                self.cfg, "shared_scoring_enabled", False)),
            deps=tuple(shared_deps or ()), domain=str(domain_id or ""),
            referenced_paths=tuple(shared_paths or ()))
        if _shared_msg is not None:
            _shared_msg = {**_shared_msg, "_call_time": True}
        _t1_path = bool(_t1_active)
        if resume_session and not _t1_active:
            # P4 T3：断点续跑——历史完整（system/prompt/回填均在存档中）
            messages = [dict(m) for m in resume_session]
            if failure_context:
                messages.append({"role": "user", "content": failure_context,
                                 "_failure_context": True})
                sizes["failure_chars"] = len(failure_context)
        elif continue_from and not _t1_active:
            # FSC（2026-09-11）：保留历史（append-only 前缀）+ append 新 prompt
            # ——延续内容为缓存命中，新指令才是 miss
            sizes["continue_chars"] = sum(
                len(str(m.get("content", ""))) for m in continue_from)
            messages = [dict(m) for m in continue_from]
            if failure_context:
                messages.append({"role": "user", "content": failure_context,
                                 "_failure_context": True})
                sizes["failure_chars"] = len(failure_context)
            messages.append({"role": "user", "content": prompt})
            if ext_seg_msg is not None:
                messages.append(ext_seg_msg)
                sizes["extensions_chars"] = len(
                    str(ext_seg_msg.get("content", "")))
        else:
            # T1（2026-11-18）：主 transcript 是当前会话的唯一消息来源；
            # 启用时聚合历史/低匹配摘要退为监听（不注入），避免双重历史。
            if _t1_active:
                # 批6 收尾（2026-11-29）：固定层装配（默认 off）；handoff/
                # artifact_index/manifest 仅在开启时追加；异常回退 legacy。
                from wuxing.context_layers import (
                    build_artifact_index_message,
                    build_handoff_message,
                    render_manifest_message,
                    select_latest_closure,
                    strip_closure_contract,
                )
                from wuxing.context_pipeline import PipelineLayer, assemble
                from wuxing.task_header import build_task_header
                _pipeline_on = bool(getattr(
                    self.cfg, "context_pipeline_enabled", False))
                _budget = int(getattr(
                    self.cfg, "context_pipeline_budget_tokens", 0) or 0)
                _caps = dict(getattr(
                    self.cfg, "context_pipeline_layer_caps", {}) or {})
                _closure = None
                if _pipeline_on:
                    try:
                        from wuxing.closure import load_closures
                        _closure = select_latest_closure(
                            load_closures(self.state_root), _t1.session_id)
                    except Exception as exc:  # 读取失败不阻断（无 handoff）
                        logger.debug(
                            "closure 读取失败（无 handoff 层）：%s", exc)
                        _closure = None
                _handoff_text = (build_handoff_message(_closure)
                                 if _closure is not None else None)
                # TaskHeader（2026-11-20）：会话级稳定头，system 之后；
                # 不含单元位置/预算等每轮变化字段（缓存优先）。
                header = build_task_header(initial_task=_t1.initial_task(),
                                           session_id=_t1.session_id)
                # A2b：skills 是稳定块，放在 T1 之前（可跨单元命中）。
                _pipe_skills = (skill_index_msg if (
                    not pure and src["skills"]
                    and skill_index_msg is not None) else None)
                _t1_msgs: list = []
                _frozen_t1: list = []
                if src["history"]:
                    try:
                        _pref = getattr(_t1, "stable_prefix", None)
                        _frozen_t1 = [dict(m) for m in (
                            _pref() if callable(_pref)
                            else _t1.frozen_prefix())]
                    except Exception:
                        _frozen_t1 = []
                    if _frozen_t1:
                        # 2026-12-11：历史冻结前缀原样拼接（不重渲染/不回溯）；
                        # 域过滤只作用于当前未冻结轮（Q7=A）。
                        from wuxing.session_transcript import (
                            _apply_side_authority,
                            render_t1_view,
                        )
                        _cur = _t1.current_messages(
                            include_summaries=True,
                            watermark=t1_watermark)
                        if _cur:
                            _cur = _apply_side_authority(_cur)
                            _cur = render_t1_view(
                                _cur,
                                unit_header_policy=str(getattr(
                                    self.cfg, "t1_unit_header_policy", "non_ok")),
                                raw_labels=bool(getattr(
                                    self.cfg, "t1_raw_labels", True)))
                            if domain_id == "verify":
                                _cur = _verify_t1_filter(_cur, verify_plan_unit)
                            if _handoff_text:
                                _cur = list(strip_closure_contract(
                                    _cur,
                                    str(_closure.get("closure_id") or "")))
                        _t1_msgs = ([{**m, "_t1": True} for m in _frozen_t1]
                                    + [{**m, "_t1": True} for m in _cur])
                    else:
                        _all_t1 = _t1.messages(watermark=t1_watermark,
                                               include_summaries=True)
                        _t1_limit = int(getattr(
                            self.cfg, "session_transcript_max_chars", 0) or 0)
                        _t1_msgs = (_t1.messages(
                            max_chars=_t1_limit, watermark=t1_watermark,
                            include_summaries=True)
                            if _t1_limit > 0 else _all_t1)
                        if len(_t1_msgs) < len(_all_t1):
                            sizes["t1_omitted"] = len(_all_t1) - len(_t1_msgs)
                        if _t1_msgs:
                            from wuxing.session_transcript import render_t1_view
                            _t1_msgs = render_t1_view(
                                _t1_msgs,
                                unit_header_policy=str(getattr(
                                    self.cfg, "t1_unit_header_policy", "non_ok")),
                                raw_labels=bool(getattr(
                                    self.cfg, "t1_raw_labels", True)))
                            _t1_msgs = [{**m, "_t1": True} for m in _t1_msgs]
                            if domain_id == "verify":
                                _t1_msgs = _verify_t1_filter(
                                    _t1_msgs, verify_plan_unit)
                            if _handoff_text:
                                _t1_msgs = list(strip_closure_contract(
                                    _t1_msgs,
                                    str(_closure.get("closure_id") or "")))
                    if _t1_msgs:
                        sizes["t1_chars"] = sum(
                            len(str(m.get("content", ""))) for m in _t1_msgs)
                        if self.trace is not None:
                            self.trace.log("session_transcript_t1_projection",
                                           unit_id, domain_id,
                                           messages=len(_t1_msgs),
                                           chars=sizes["t1_chars"],
                                           omitted=sizes.get("t1_omitted", 0),
                                           **self._trace_fields())
                _t1_layer = list(_t1_msgs)
                if resume_session:
                    # B3：存档只作 in-flight 审计；模型输入 = T1 前缀 + 恢复标记
                    _t1_layer.append({"role": "user",
                                      "content": "[恢复] 上一次单元未完成；"
                                                 "按 T1 前文继续，不要重来。",
                                      "_resume": True})
                _sup_msgs: list = []
                if supplements:
                    from wuxing.fsc_select import render_supplements
                    _sup_msgs = render_supplements(
                        supplements, max_chars=int(getattr(
                            self.cfg, "fsc_supplement_max_chars", 8000)
                            or 8000))
                    if _sup_msgs:
                        sizes["supplement_chars"] = sum(
                            len(str(m.get("content", ""))) for m in _sup_msgs)
                if domain_id == "verify" and verify_paths and not _pipeline_on:
                    _idx = "[验收对象索引]\n" + "\n".join(
                        f"- {p}" for p in verify_paths)
                    _sup_msgs = list(_sup_msgs) + [{
                        "role": "user", "content": _idx,
                        "_verify_paths": True}]
                    sizes["verify_paths_chars"] = len(_idx)
                _artifact_text = None
                _closure_paths: tuple = ()
                if _pipeline_on:
                    _closure_paths = tuple(
                        str(a.get("path")) for a in (
                            ((_closure or {}).get("side") or {})
                             .get("artifacts") or ())
                        if isinstance(a, dict) and a.get("path"))
                    _entries = list(verify_paths or ())
                    if domain_id in ("verify", "user"):
                        from wuxing.artifact_index import rank_deliverables
                        _ws = getattr(self, "ws", None)
                        if _ws is not None:
                            _entries += rank_deliverables(
                                _ws, scoring_enabled=bool(getattr(
                                    self.cfg,
                                    "artifact_index_scoring_enabled", False)),
                                query_text=str(prompt or ""),
                                verify_paths=tuple(verify_paths or ()))
                    _artifact_text = build_artifact_index_message(
                        _entries, exclude=_closure_paths, limit=10)
                _layers = [PipelineLayer(
                    "system", ({"role": "system", "content": system_text},),
                    priority=100)]
                if header is not None:
                    _layers.append(PipelineLayer(
                        "header", (header,), priority=100))
                if _pipe_skills is not None:
                    _layers.append(PipelineLayer(
                        "skills", (_pipe_skills,), priority=50))
                if _t1_layer:
                    _layers.append(PipelineLayer(
                        "t1", tuple(_t1_layer), priority=60))
                if _handoff_text:
                    _layers.append(PipelineLayer(
                        "handoff", ({"role": "user",
                                     "content": _handoff_text,
                                     "_handoff": True},), priority=40))
                if _sup_msgs:
                    _layers.append(PipelineLayer(
                        "supplements", tuple(_sup_msgs), priority=30))
                if _artifact_text:
                    _layers.append(PipelineLayer(
                        "artifact_index", ({"role": "user",
                                            "content": _artifact_text,
                                            "_artifact_index": True},),
                        priority=20))
                if _shared_msg is not None:
                    _layers.append(PipelineLayer(
                        "shared", (_shared_msg,), priority=10))
                if ext_seg_msg is not None:
                    _layers.append(PipelineLayer(
                        "extensions", (ext_seg_msg,), priority=15))
                _tail = []
                if failure_context:
                    _tail.append({"role": "user", "content": failure_context,
                                  "_failure_context": True})
                _tail.append({"role": "user", "content": prompt})
                _layers.append(PipelineLayer("prompt", tuple(_tail),
                                             priority=100))
                _legacy = _legacy_t1_messages(_layers)
                _pipe = None
                _manifest_text = ""
                if _pipeline_on:
                    try:
                        _pipe = assemble(_layers, budget_tokens=_budget,
                                         estimator=_est_tokens,
                                         layer_caps=_caps)
                        from wuxing.context_manifest import build_manifest
                        from wuxing.prompt_sections import hash_text
                        _header_text = "\n".join(
                            str(m.get("content", "")) for m in _pipe.messages
                            if m.get("_task_header"))
                        _t1_text = "\n".join(
                            str(m.get("content", "")) for m in _pipe.messages
                            if m.get("_t1"))
                        _manifest = build_manifest(
                            task_id=_t1.session_id, profile=domain_id,
                            layer_sizes=_pipe.layer_tokens,
                            omitted=tuple(_pipe.omitted) + tuple(
                                f"{name}_trimmed" for name in _pipe.trimmed
                            ) + (
                                ("t1_older",)
                                if sizes.get("t1_omitted", 0) else ()),
                            prefix_fp=hash_text(
                                f"{system_text}\n{_header_text}\n{_t1_text}"))
                        _manifest_text = render_manifest_message(_manifest)
                        _layers.append(PipelineLayer(
                            "manifest", ({"role": "user",
                                          "content": _manifest_text,
                                          "_manifest": True},),
                            priority=5))
                        _pipe = assemble(_layers, budget_tokens=_budget,
                                         estimator=_est_tokens,
                                         layer_caps=_caps)
                        messages = list(_pipe.messages)
                        if self.trace is not None:
                            self.trace.log(
                                "context_pipeline", unit_id, domain_id,
                                used="pipeline", budget_tokens=_budget,
                                handoff_id=str(
                                    (_closure or {}).get("closure_id") or ""),
                                **_pipe.to_trace(), **self._trace_fields())
                    except Exception as exc:
                        # 层装配不再做字节等价守卫；失败仅回退 legacy 并留痕。
                        messages = list(_legacy)
                        _pipe = None
                        _manifest_text = ""
                        try:
                            # F7：回退到 T1-only 时同样注入 manifest。
                            self._inject_t1_manifest(
                                messages, unit_id=unit_id,
                                domain_id=domain_id, system_text=system_text,
                                prompt=prompt,
                                skill_index_msg=skill_index_msg,
                                ext_seg_msg=ext_seg_msg,
                                shared_msg=_shared_msg,
                                omitted=bool(sizes.get("t1_omitted", 0)),
                                sizes=sizes)
                            _manifest_emitted = True
                        except Exception as manifest_exc:
                            logger.debug(
                                "fallback manifest 注入失败（忽略）：%s",
                                manifest_exc)
                        if self.trace is not None:
                            self.trace.log(
                                "context_pipeline_fallback", unit_id,
                                domain_id, reason="error",
                                error=f"{type(exc).__name__}: {exc}",
                                **self._trace_fields())
                else:
                    messages = list(_legacy)
                if header is not None:
                    sizes["header_chars"] = len(str(header["content"]))
                if _pipe_skills is not None:
                    sizes["skills_chars"] = len(
                        str(_pipe_skills.get("content", "")))
                if _shared_msg is not None:
                    sizes["shared_chars"] = len(
                        str(_shared_msg.get("content", "")))
                if ext_seg_msg is not None:
                    sizes["extensions_chars"] = len(
                        str(ext_seg_msg.get("content", "")))
                if failure_context:
                    sizes["failure_chars"] = len(failure_context)
                if _handoff_text:
                    sizes["handoff_chars"] = len(_handoff_text)
                if _artifact_text:
                    sizes["artifact_index_chars"] = len(_artifact_text)
                if _manifest_text:
                    sizes["manifest_chars"] = len(_manifest_text)
                if _pipe is not None and _pipe.trimmed.get("t1"):
                    sizes["t1_trimmed"] = int(
                        _pipe.trimmed["t1"].get("dropped") or 0)
                if not _pipeline_on:
                    # F7（2026-11-30，用户裁决）：T1-only 也注入 compact manifest；
                    # 放在 prompt 之前（稳定前缀不变，prompt 仍最后）。
                    self._inject_t1_manifest(
                        messages, unit_id=unit_id, domain_id=domain_id,
                        system_text=system_text, prompt=prompt,
                        skill_index_msg=skill_index_msg,
                        ext_seg_msg=ext_seg_msg, shared_msg=_shared_msg,
                        omitted=bool(sizes.get("t1_omitted", 0)),
                        sizes=sizes)
                    _manifest_emitted = True
            else:
                messages = [{"role": "system", "content": system_text}]
                # B 模式：会话历史段（system 后——S5-A 历史前置：append-only 前缀位，
                # 跨轮增量可命中；同轮跨碎片逐字节一致）
                _conv_msg = None
                _folded = 0
                _hist_max = getattr(self.cfg, "conversation_max_chars", 4000)
                if src["history"]:
                    _conv_msg, _folded = build_conversation_msg(
                        self.conversation, max_chars=_hist_max, with_meta=True)
                if _conv_msg is not None:
                    messages.append(_conv_msg)
                    sizes["history_chars"] = len(
                        str(_conv_msg.get("content", "")))
                    if _folded and self.trace is not None:
                        # S5-B（A13 裁决 2026-10-06）：折叠事件机械化（评测/归因）
                        self.trace.log("history_folded", unit_id, domain_id,
                                       folded=_folded,
                                       chars=sizes["history_chars"],
                                       max_chars=_hist_max,
                                       **self._trace_fields())
                # FSC 低匹配回退（用户裁决 2026-09-12）：上一轮全部碎片上下文压缩
                # ——S5-A 后置：摘要逐轮变化，不再打断历史段增量缓存
                if src["digest"] and getattr(self.cfg, "fsc_enabled", False) \
                        and getattr(self.cfg, "fsc_fallback_digest", True):
                    _digest_msg = build_prev_digest_msg(
                        self.conversation,
                        getattr(self.cfg, "fsc_digest_max_chars", 2000))
                    if _digest_msg is not None:
                        messages.append(_digest_msg)
                        sizes["digest_chars"] = len(
                            str(_digest_msg.get("content", "")))
            if not _t1_path:
                if failure_context:
                    messages.append({"role": "user", "content": failure_context,
                                     "_failure_context": True})
                    sizes["failure_chars"] = len(failure_context)
                messages.append({"role": "user", "content": prompt})
                if not pure and src["skills"] and skill_index_msg is not None:
                    messages.append(skill_index_msg)
                    sizes["skills_chars"] = len(
                        str(skill_index_msg.get("content", "")))
                if ext_seg_msg is not None:
                    messages.append(ext_seg_msg)
                    sizes["extensions_chars"] = len(
                        str(ext_seg_msg.get("content", "")))
        # L3：任务级共享段注入（已完成碎片经验——尾部动态；有向增量）
        # 批 1：pure 不注入共享经验（设计 §4.2）
        # A2b：T1 路径已在 prompt 前注入，避免重复。
        if _shared_msg is not None and not _t1_path:
            messages.append(_shared_msg)
            sizes["shared_chars"] = len(str(_shared_msg.get("content", "")))
        # O2-2 P2：旧快照替换（投影层 keep-latest；存档零改写——G3）
        from wuxing.snapshot_supersede import supersede_old_snapshots
        _superseded = supersede_old_snapshots(messages)
        if _superseded and self.trace is not None:
            self.trace.log("snapshot_superseded", unit_id, domain_id,
                           replaced=_superseded)
        if _t1_active and not _manifest_emitted:
            self._t1_manifest = self._build_t1_manifest(
                unit_id=unit_id, domain_id=domain_id, messages=messages,
                system_text=system_text, prompt=prompt,
                skill_index_msg=skill_index_msg, ext_seg_msg=ext_seg_msg,
                shared_msg=_shared_msg,
                omitted=bool(sizes.get("t1_omitted", 0)),
                pipeline_result=_pipe)
        return messages, sizes, src

    def _inject_t1_manifest(self, messages, *, unit_id, domain_id,
                            system_text, prompt, skill_index_msg, ext_seg_msg,
                            shared_msg, omitted: bool, sizes) -> None:
        """F7：把 compact manifest 插到 prompt 之前（prompt 仍最后）。"""
        from wuxing.context_layers import render_manifest_message
        manifest = self._build_t1_manifest(
            unit_id=unit_id, domain_id=domain_id, messages=messages,
            system_text=system_text, prompt=prompt,
            skill_index_msg=skill_index_msg, ext_seg_msg=ext_seg_msg,
            shared_msg=shared_msg, omitted=omitted)
        text = render_manifest_message(manifest)
        messages.insert(len(messages) - 1, {
            "role": "user", "content": text, "_manifest": True})
        sizes["manifest_chars"] = len(text)
        self._t1_manifest = manifest

    def _build_t1_manifest(self, *, unit_id, domain_id, messages,
                           system_text, prompt, skill_index_msg,
                           ext_seg_msg, shared_msg, omitted: bool,
                           pipeline_result=None):
        """T1 注入面清单（监听；不改变 messages）。"""
        from wuxing.context_manifest import build_manifest
        from wuxing.context_preview import estimate_tokens
        from wuxing.prompt_sections import hash_text
        header_text = "\n".join(str(m.get("content", "")) for m in messages
                                if m.get("_task_header"))
        ledger_text = "\n".join(str(m.get("content", "")) for m in messages
                                if m.get("_pinned_ledger"))
        t1_text = "\n".join(str(m.get("content", "")) for m in messages
                            if m.get("_t1"))
        failure_text = "\n".join(str(m.get("content", "")) for m in messages
                                 if m.get("_failure_context"))
        if pipeline_result is not None:
            # 批6 收尾：直接采用实际装配结果（含 handoff/artifact/manifest）。
            layers = dict(pipeline_result.layer_tokens)
            omitted_items = tuple(pipeline_result.omitted) + tuple(
                f"{name}_trimmed" for name in pipeline_result.trimmed
            ) + (("t1_older",) if omitted else ())
        else:
            layers = {"system": estimate_tokens(system_text)}
            for key, text in (("header", header_text), ("ledger", ledger_text),
                              ("t1", t1_text), ("failure", failure_text),
                              ("prompt", prompt)):
                if text:
                    layers[key] = estimate_tokens(text)
            if skill_index_msg is not None:
                layers["skills"] = estimate_tokens(
                    str(skill_index_msg.get("content", "")))
            if ext_seg_msg is not None:
                layers["extensions"] = estimate_tokens(
                    str(ext_seg_msg.get("content", "")))
            if shared_msg is not None:
                layers["shared"] = estimate_tokens(
                    str(shared_msg.get("content", "")))
            omitted_items = (("t1_older",) if omitted else ())
        prefix = f"{system_text}\n{header_text}\n{t1_text}"
        return build_manifest(
            task_id=self.session_transcript.session_id, profile=domain_id,
            layer_sizes=layers,
            omitted=omitted_items,
            prefix_fp=hash_text(prefix), retrieval=(
                "transcript_read", "transcript_search", "request_context"))

    def _init_unit_runtime(self, unit_id, domain_id, params, llm,
                           resume_session, continue_from) -> tuple:
        """单元运行态初始化（轮次/预算硬上限、物证标志、会话日志、usage 快照）。

        返回 (artifacts, logs)——空列表（行为同原内联块）。
        """
        self._rounds = 0
        self._calls = 0
        self._prev_prefix_snapshot = None  # P0：单元内实际前缀差异（诊断）
        self._t1_delta = []  # A3：T1 原始消息增量（每单元重新累计）
        # 真测裁决 W2（2026-09-26）：轮数/预算只是基线（到达 → 机械评分 + 自评）；
        # 安全上限是唯一硬停
        _hard_r = int(getattr(self.cfg, "max_loop_rounds_hard", 0) or 0)
        _hard_b = int(getattr(self.cfg, "max_unit_budget_hard", 0) or 0)
        self._hard_rounds = max(int(self.cfg.max_loop_rounds), _hard_r)
        self._hard_budget = max(int(self._unit_budget), _hard_b)
        self._converge_injected = False
        self._stall = 0
        self._progress_mark = (0, 0)
        self._fail_reason = ""
        self._blocked_tools = []
        # 2026-11-20：verify 机械验收门槛状态（连续无新证据早停）
        self._acceptance_no_progress = 0
        self._acceptance_last_evidence = None
        self._acceptance_nudge = False
        # E2-5（L3）：清单随单元开始清空（run 作用域——防跨单元串表）
        _todo_tool = self.tools.get("todo_write") if self.tools else None
        if _todo_tool is not None and hasattr(_todo_tool, "reset"):
            _todo_tool.reset()
        # E2-5（A10）：提问运行态——挂起槽 + 跨 resume 计数（历史 [ask] 标记；
        # 每单元 ≤3 次由 runner 拦截）
        self._ask_pending = None
        self._ask_seq = sum(
            1 for m in (resume_session or [])
            if str(m.get("content", "")).lstrip().startswith("[ask]"))
        # B4（审查）：重复检测序列不得跨单元泄漏——共享 Runner（confirm 路径）
        # 连续单元各记各的（否则上一单元同参序列计入本单元——假阳性提醒）
        # #3（2026-09-11 报告 #6）：改为单元内同名同参计数（含非连续——45.4% 重复率主体）
        self._tool_key_counts = {}
        # B2：system 声明后行（_unit_budget 已提前计算——verify 减配语义一致）
        # P0 T3：物证累计（S5）——write_ok=写工具成功；read_ok=读工具已执行（检查行为）
        self._write_ok = False
        self._read_ok = False
        # 真测缺陷（RT5）：显式要求「运行 pytest」的 execute 单元需成功运行物证
        self._require_run = (domain_id == "execute"
                             and _requires_test_run(params.get("goal", "")))
        if self._require_run and self.trace is not None:
            self.trace.log("run_required", unit_id, domain_id, source="goal")
        self._run_ok = False
        self._run_attempted = False  # S1-B：运行尝试证据位（跑过未过的判定基座）
        self._run_nudge = False
        # O3/C1（软观测）：声称缺件提醒一次性标记（trace 每次、提醒一次）
        self._claim_nudge = False
        # 4B-1（软观测）：任务请求产物缺失提醒一次性标记
        self._request_nudge = False
        # S-C：真实交付物追踪（写工具成功写出 → deliverables——验收语义闭环）
        self._deliverables = []
        # 命中率细分（T2）：语义命中质量 + 失效结构（S2 毒化残留检测）
        self._semantic_hit_used = False
        self._cache_breakdown = {"semantic_hits": 0, "semantic_ok": 0,
                                 "first_round_misses": 0, "later_round_misses": 0}
        # P4 T2：会话日志（append-only——消息级回放素材；增量语义——审查修正）
        self._session = None
        try:
            from wuxing.session import SessionLog
            # 真实测试暴露（2026-09-07）：session 文件名含会话轮次——unit_id
            # 每轮重用（F-0001…）→ 旧命名跨轮覆盖丢诊断数据。
            _rn = (self.conversation.round_no
                   if self.conversation is not None else 0)
            _fname = f"{_rn}-{unit_id}.jsonl" if _rn else f"{unit_id}.jsonl"
            self._session = SessionLog(self.state_root / ".wuxing" / "sessions" /
                                       _fname)
        except Exception:
            self._session = None
        if self._session is not None and not resume_session and not continue_from:
            # 初始上下文头（resume/continue 场景：历史行已在存档中，不重复 seed）
            self._session.seed(self._messages)
        # L3-4：选择来源元数据（记忆引导 vs 回退——评测归因）
        try:
            _spec = llm.spec() if hasattr(llm, "spec") else llm.name()
        except Exception:
            _spec = llm.name()
        self._mem_meta = {"picked_by_brain": bool(
            getattr(llm, "_picked_by_brain", False)), "spec": _spec}
        # P1 T1：usage 段快照（B12：thread-local——并发碎片各记各的，不串入；
        # 假 LLM 差分回退——UsageTracker 封装）
        from wuxing.usage_tracker import UsageTracker
        self._usage = UsageTracker(llm)
        self._usage_snap = self._usage.snapshot()
        return [], []

    def _acceptance_gate_enabled(self, domain_id: str, params: dict) -> bool:
        """verify 机械门槛启用判定（P1：完成门默认启用；显式 require 也启用）。"""
        if domain_id != "verify":
            return False
        return (bool(getattr(self.cfg, "verify_acceptance_enabled", False))
                or bool((params or {}).get("require_acceptance"))
                or bool(getattr(self.cfg, "completion_gate_enabled", False)))

    def _gate_verify_acceptance(self, unit_id: str, domain_id: str,
                                params: dict, verdict):
        """verify 机械验收门槛（默认 off）：无证据不得判 ok；无新证据早停。

        判据：待验路径存在（file_exists）+ 要求跑测试时的成功运行（run_tests）。
        连续 `verify_acceptance_stop_rounds` 轮证据不变 → unproven 早停（contract）。
        """
        from wuxing.acceptance import derive_verify_acceptance, evaluate
        goal = (params or {}).get("goal_contract")
        require_goal = bool((params or {}).get("require_acceptance"))
        has_criteria = isinstance(goal, dict) and bool(
            goal.get("extensions") or goal.get("paths"))
        if has_criteria or require_goal:
            from wuxing import completion
            result = completion.evaluate_goal(
                goal or {}, self.ws,
                str((params or {}).get("paths") or ""),
                require=require_goal)
            key = ("goal",
                   tuple((item.id, bool(result["evidence"].get(item.id)))
                         for item in result["items"]),
                   tuple((row["path"], row["bytes"])
                         for row in result.get("artifacts") or ()),
                   tuple((row["path"], row["marker"])
                         for row in result.get("failures") or ()),
                   tuple((row["path"], row["field"],
                          tuple(row["values"]))
                         for row in result.get("conflicts") or ()))
            if key == self._acceptance_last_evidence:
                self._acceptance_no_progress += 1
            else:
                self._acceptance_last_evidence = key
                self._acceptance_no_progress = 0
            if self.trace is not None:
                self.trace.log("acceptance_check", unit_id, domain_id,
                               result=result["verdict"],
                               reason=result["reason"],
                               missing=list(result["missing"]),
                               items=len(result["items"]),
                               no_progress=self._acceptance_no_progress,
                               gate="goal")
            if result["verdict"] == "pass":
                return verdict
            missing = "\u3001".join(result["missing"]) or result["reason"]
            if verdict is not None and not self._acceptance_nudge:
                self._acceptance_nudge = True
                self._messages.append({
                    "role": "user",
                    "content": (f"[验收门槛] 目标验收未满足：{missing}。"
                                "目标产物缺失或依赖产物自述失败——"
                                "不得判通过；请补齐真实产物或明确说明未完成。")})
            stop_rounds = int(getattr(
                self.cfg, "verify_acceptance_stop_rounds", 2) or 2)
            if self._acceptance_no_progress >= max(1, stop_rounds):
                self._fail_reason = (
                    "contract: acceptance unproven (goal)")
            return None if verdict is not None else verdict
        paths = [p.strip() for p in
                 str((params or {}).get("paths") or "").splitlines()
                 if p.strip()]
        items = derive_verify_acceptance(
            paths=paths, require_run=bool(getattr(self, "_require_run", False)))
        if not items:
            if self.trace is not None:
                self.trace.log("acceptance_skip", unit_id, domain_id,
                               reason="no_items")
            return verdict
        evidence: dict = {}
        for item in items:
            if item.evidence_required == "file_exists":
                path = item.criterion.split("产物存在：", 1)[-1]
                evidence[item.id] = self.ws.read(path) is not None
            elif item.evidence_required == "run_tests":
                evidence[item.id] = bool(getattr(self, "_run_ok", False))
        result = evaluate(items, evidence)
        key = tuple(sorted((item.id, bool(evidence.get(item.id)))
                           for item in items))
        if key == self._acceptance_last_evidence:
            self._acceptance_no_progress += 1
        else:
            self._acceptance_last_evidence = key
            self._acceptance_no_progress = 0
        if self.trace is not None:
            self.trace.log("acceptance_check", unit_id, domain_id,
                           result=result["verdict"], reason=result["reason"],
                           missing=list(result["missing"]), items=len(items),
                           no_progress=self._acceptance_no_progress)
        if result["verdict"] == "pass":
            return verdict
        rejected = verdict is not None
        if rejected and not self._acceptance_nudge:
            self._acceptance_nudge = True
            missing = "、".join(result["missing"]) or result["reason"]
            self._messages.append({
                "role": "user",
                "content": (f"[验收门槛] 机械判据未满足：{missing}。"
                            "以旁路台账/路径证据为准；请补齐产物或运行测试"
                            "后再下结论。")})
            if self.trace is not None:
                self.trace.log("acceptance_rejected", unit_id, domain_id,
                               missing=list(result["missing"]),
                               reason=result["reason"])
        stop_rounds = int(getattr(self.cfg, "verify_acceptance_stop_rounds",
                                  2) or 2)
        if self._acceptance_no_progress >= max(1, stop_rounds):
            self._fail_reason = (
                "contract: acceptance unproven (no new evidence)")
        return None if rejected else verdict

    def _verify_deps_missing(self) -> bool:
        """M1-1：verify 待验路径全部缺失（不存在文件）——机制自动兜底判定。"""
        paths = [p for p in (self._cur_params or {}).get("paths", "").splitlines()
                 if p.strip()]
        if not paths:
            return False
        for p in paths:
            if self.ws.read(p) is not None:
                return False  # 任一存在 → 交还模型判定
        return True

    @staticmethod
    def _accepts_tools(fn) -> bool:
        """签名预检：fn 是否接 tools 参数（无法预检 → 默认支持）。"""
        try:
            import inspect
            params = inspect.signature(fn).parameters
            return "tools" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params.values())
        except (TypeError, ValueError):
            return True  # 无法预检（C 实现等）

    def _projection_unit_state(self, domain_id, params, *,
                               heartbeat: bool = False) -> str:
        """L4 单元层：紧凑状态（goal/交付物/参考/域特定证据），不重复 L3。"""
        params = params or {}
        goal = str(params.get("goal") or "")
        paths = str(params.get("paths") or "").strip()
        if domain_id == "plan":
            parts = [f"请基于上方的任务背景制定方案：{goal}"]
        elif domain_id == "verify":
            parts = [f"目标：{goal}"]
            parts.append("请验收并逐条核查验收标准；最后一句必须是"
                         "『结论：通过』或『结论：不通过』。")
            if paths:
                parts.append("待验产物路径：\n" + paths)
            result = str(params.get("result") or "").strip()
            if result:
                parts.append("待验产物内容：\n" + result[:8000])
        elif domain_id == "user":
            parts = [f"目标：{goal}"]
            if paths:
                parts.append("待核查交付物路径：\n" + paths)
        else:
            parts = [f"目标：{goal}"]
        dlv = [str(d) for d in (params.get("deliverables") or []) if str(d)]
        if dlv:
            parts.append("本碎片交付物类型：" + "、".join(dlv)
                         + "——请直接按交付物类型产出文件")
        refs = str(params.get("references") or "").strip()
        if refs:
            parts.append(refs)
        if heartbeat:
            from wuxing.prompt_builder import PROGRESS_HEARTBEAT_CONTRACT
            parts.append(PROGRESS_HEARTBEAT_CONTRACT)
        return "\n".join(parts)

    def _maybe_llm_summary_shadow(self, unit_id: str, domain_id: str) -> None:
        """4B-3：LLM 摘要影子观测（默认关；不写 summary/不改消息）。"""
        if not bool(getattr(self.cfg, "transcript_llm_summary_shadow", False)):
            return
        rec = getattr(self, "transcript", None)
        info = getattr(rec, "last_summary", None) if rec is not None else None
        llm = getattr(self, "llm", None)
        rng = (info or {}).get("range") or []
        if rec is None or not info or llm is None or len(rng) != 2:
            return
        try:
            rows = rec.store.read()
        except Exception as exc:  # transcript 读取失败 → 只留痕，不阻断
            if self.trace is not None:
                self.trace.log("transcript_llm_summary", unit_id, domain_id,
                               shadow=True, applied=False, ok=False,
                               fallback="mechanical",
                               error=f"{type(exc).__name__}: {exc}",
                               cache_bypass=True)
            return
        from wuxing.transcript_summary import llm_summary_shadow
        llm_summary_shadow(
            llm, rows, seq_from=int(rng[0]), seq_to=int(rng[1]),
            trace=self.trace, unit_id=unit_id, domain_id=domain_id,
            mechanical_chars=len(info.get("text") or ""))

    def _build_projected_messages(self, *, unit_id, domain_id, prompt,
                                  system_text, skill_index_msg, params,
                                  old_messages, skip, heartbeat=False):
        """plan/execute 首轮 projection（返回 (messages, result, manifest)）。

        - 对 plan/execute/verify/user、非 resume/continue 生效；
        - tail 保留旧装配的动态段（历史/摘要/扩展/共享）——不丢现有信息；
        - capability（技能索引）从 L2 单列，task/plan 从 params 取。
        """
        if skip or domain_id not in ("plan", "execute", "verify", "user"):
            return None
        from wuxing.context_manifest import build_manifest
        from wuxing.projection import ProjectionSpec, project
        from wuxing.prompt_builder import project_task_safe
        capability = str((skill_index_msg or {}).get("content", ""))
        tail = []
        for m in old_messages:
            content = str(m.get("content", ""))
            if not content or m.get("role") == "system":
                continue
            if content == prompt or (capability and content == capability):
                continue
            tail.append(dict(m))
        spec = ProjectionSpec(
            profile=domain_id, domain=domain_id, unit_id=unit_id,
            phase=domain_id,
            max_input_tokens=int(getattr(self.cfg, "context_budget_tokens", 0)
                                 or 0))
        unit_state = self._projection_unit_state(
            domain_id, params, heartbeat=heartbeat)
        _rec = getattr(self, "transcript", None)
        if _rec is not None:
            from wuxing.context_preview import estimate_tokens
            from wuxing.state_card import build_state_card
            _rec.ensure_summary(
                llm=getattr(self, "llm", None)
                if getattr(self.cfg, "transcript_llm_summary_enabled", False)
                else None,
                apply_llm=bool(getattr(
                    self.cfg, "transcript_llm_summary_enabled", False)),
                unit_id=unit_id, domain_id=domain_id)
            if (_rec.last_summary
                    and not getattr(self.cfg,
                                    "transcript_llm_summary_enabled", False)):
                self._maybe_llm_summary_shadow(unit_id, domain_id)
            _card = build_state_card(_rec.store.read())
            if _card:
                unit_state = unit_state + "\n\n" + _card
                if self.trace is not None:
                    self.trace.log("state_card", unit_id, domain_id,
                                   tokens=estimate_tokens(_card),
                                   chars=len(_card), **self._trace_fields())
        result = project(spec, system=system_text, capability=capability,
                         task_brief=project_task_safe(
                             str((params or {}).get("task") or ""), self.cfg),
                         plan=str((params or {}).get("plan") or ""),
                         unit_state=unit_state,
                         acceptance=str((params or {}).get("acceptance") or ""),
                         tail=tail)
        _rec = getattr(self, "transcript", None)
        _rec = getattr(self, "transcript", None)
        manifest = build_manifest(
            task_id=str(getattr(_rec, "task_id", "")),
            profile=domain_id, layer_sizes=result.layer_sizes,
            omitted=result.omitted, prefix_fp=result.prefix_fp,
            retrieval=(("transcript_read", "transcript_search",
                        "request_context") if _rec is not None else ()))
        if getattr(self, "emit_event", None) is not None:
            try:
                from wuxing.events import ContextManifestReady
                self.emit_event(ContextManifestReady(
                    unit_id=unit_id, domain_id=domain_id,
                    profile=manifest.profile, prefix_fp=manifest.prefix_fp,
                    total_tokens=manifest.total_tokens,
                    omitted=list(manifest.omitted),
                    retrieval=list(manifest.retrieval),
                    layer_sizes=dict(manifest.layer_sizes)))
            except Exception as exc:
                # 事件失败不阻断投影（观测不是生命线）
                import logging
                logging.getLogger(__name__).debug(
                    "ContextManifestReady 事件发送失败：%s", exc)
        return result.messages, result, manifest
