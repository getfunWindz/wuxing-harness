"""四域表与确定性域配置（Phase 0：纯函数，不接线）。

用途：把开放域标签/文本/交付物/工种映射到封闭四域（plan/execute/verify/user），
产出可复现的 soft profile。Phase 0 只做纯函数与探针，不改变现有路由。
"""
from __future__ import annotations

DOMAIN_ORDER = ("plan", "execute", "verify", "user")

_DOMAIN_KEYWORDS = {
    "plan": ("方案", "规划", "计划", "路线", "设计", "调研", "评估"),
    "execute": ("实现", "开发", "编写", "构建", "生成", "整理", "分析", "修复", "部署"),
    "verify": ("验证", "测试", "审查", "校验", "检查", "验收", "复核"),
    "user": ("用户视角", "用户体验", "验收标准", "用户需求", "需求确认"),
}
_OPEN_HINTS = {
    "plan": ("分析", "调研", "规划", "方案", "设计"),
    "execute": ("编程", "开发", "代码", "写作", "文档", "数据", "实现", "创作"),
    "verify": ("测试", "验证", "审查", "校验", "检查"),
    "user": ("用户", "体验", "需求", "验收"),
}
_DELIVERABLE_PRIOR = {
    "text": {"plan": .15, "execute": .65, "verify": .10, "user": .10},
    "code": {"plan": .05, "execute": .85, "verify": .05, "user": .05},
    "data": {"plan": .10, "execute": .75, "verify": .10, "user": .05},
    "decision": {"plan": .55, "execute": .15, "verify": .20, "user": .10},
}
_TRADE_PRIOR = {
    "测试": {"verify": 1.0}, "评审": {"verify": 1.0},
    "分析": {"plan": .7, "execute": .3}, "调研": {"plan": 1.0},
    "创作": {"execute": 1.0}, "实现": {"execute": 1.0}, "管理": {"plan": 1.0},
}


def _norm(d: dict) -> dict:
    s = sum(d.values()) or 1.0
    return {k: round(v / s, 6) for k, v in d.items()}


def _hits(text: str, words) -> float:
    low = str(text or "").lower()
    return float(sum(1 for w in words if w.lower() in low))


def _keyword_scores(text: str) -> dict:
    raw = {d: _hits(text, ws) + 1e-9 for d, ws in _DOMAIN_KEYWORDS.items()}
    # REAL-3：构造测试资产是执行工作，不得被 verify 语义抢走。
    from wuxing.router import builds_test_assets
    if builds_test_assets(text):
        raw["verify"] *= 0.2
        raw["execute"] += 1.0
    # 专用短语优先（避免“用户体验验收”被 verify 的“验收”抢走）。
    low = str(text or "")
    if any(p in low for p in ("用户体验", "用户视角", "用户需求", "验收标准")):
        raw["user"] += 1.5
    return _norm(raw)


def _open_scores(open_dist: dict | None) -> dict:
    out = {d: 0.0 for d in DOMAIN_ORDER}
    for label, p in (open_dist or {}).items():
        low = str(label).lower()
        for d, hints in _OPEN_HINTS.items():
            if any(h.lower() in low for h in hints):
                out[d] += float(p)
    return _norm(out) if sum(out.values()) else {d: 0.0 for d in DOMAIN_ORDER}


def build_profile(text: str, open_dist: dict | None = None,
                  deliverable: str = "", trades=(), prior_weight: float = .25) -> dict:
    """确定性四域 profile（Σ=1）。open_dist 只作为有界先验。"""
    if (not str(text or "").strip() and not open_dist
            and not str(deliverable or "").strip()
            and not list(trades or ())):
        # 无任何信号：兜底 execute（与现有 route_fragment 默认一致）。
        return {d: (1.0 if d == "execute" else 0.0) for d in DOMAIN_ORDER}
    kw = _keyword_scores(text)
    op = _open_scores(open_dist)
    dl = _DELIVERABLE_PRIOR.get(str(deliverable or ""),
                                {d: .25 for d in DOMAIN_ORDER})
    tr = {d: 0.0 for d in DOMAIN_ORDER}
    for t in (trades or ()):
        for d, w in _TRADE_PRIOR.get(str(t), {}).items():
            tr[d] += w
    tr = _norm(tr) if sum(tr.values()) else {d: 0.0 for d in DOMAIN_ORDER}
    mech = _norm({d: .55 * kw[d] + .25 * op[d] + .10 * dl.get(d, 0) + .10 * tr[d]
                  for d in DOMAIN_ORDER})
    if open_dist:
        w = max(0.0, min(float(prior_weight), .5))
        return _norm({d: (1 - w) * mech[d] + w * op[d] for d in DOMAIN_ORDER})
    return mech


def route_domain(text: str, open_dist: dict | None = None,
                 deliverable: str = "", trades=(), prior_weight: float = .25,
                 margin: float = .08, active=None) -> dict:
    """确定性路由：同输入同输出；margin 内回退机械分。

    active：任务级启用域集（条件域未启用时回退最近语义域）。
    """
    mech = build_profile(text, deliverable=deliverable, trades=trades)
    prof = build_profile(text, open_dist=open_dist, deliverable=deliverable,
                         trades=trades, prior_weight=prior_weight)
    ranked = sorted(DOMAIN_ORDER, key=lambda d: (-prof[d], DOMAIN_ORDER.index(d)))
    top, second = ranked[0], ranked[1]
    source = "combined"
    if prof[top] - prof[second] < margin:
        top = min(DOMAIN_ORDER,
                  key=lambda d: (-mech[d], DOMAIN_ORDER.index(d)))
        source = "mechanical_fallback"
    if active is not None and top not in set(active):
        top = next((d for d in ("execute", "plan", "verify") if d in set(active)),
                   "execute")
        source = "active_fallback"
    return {
        "domain": top,
        "profile": prof,
        "margin": round(prof[ranked[0]] - prof[ranked[1]], 6),
        "source": source,
    }
