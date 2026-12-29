"""域分配稳定性探针（Phase 0：纯函数，不接线）。

模拟形状化 LLM 的开放域分布抖动：同任务多次运行，open_dist 加噪后重新路由，
统计是否仍落到同一四域。用于回答“确定性路由在分数变化下有多稳”。
"""
from __future__ import annotations

import random

from wuxing.domain_table import DOMAIN_ORDER, build_profile, route_domain

_LABEL = {"plan": "规划", "execute": "实现", "verify": "测试", "user": "用户"}


def _as_open_dist(profile: dict) -> dict:
    return {_LABEL[d]: max(1e-6, float(profile.get(d, 0.0)))
            for d in DOMAIN_ORDER}


def _perturb(open_dist: dict, rng: random.Random, noise: float) -> dict:
    out = {k: max(1e-6, float(v) + rng.uniform(-noise, noise))
           for k, v in open_dist.items()}
    s = sum(out.values()) or 1.0
    return {k: v / s for k, v in out.items()}


def probe_assignments(texts: list, runs: int = 20, seed: int = 42,
                      noise: float = 0.15, prior_weight: float = 0.25) -> dict:
    """同任务 K 次带噪路由；返回每个任务的 baseline/稳定率与总体稳定率。"""
    rng = random.Random(int(seed))
    rows = []
    total_hits = 0
    total_runs = 0
    for text in texts or ():
        base_profile = build_profile(str(text))
        base_dist = _as_open_dist(base_profile)
        baseline = route_domain(str(text), open_dist=base_dist,
                                prior_weight=prior_weight)["domain"]
        hits = 0
        seen = []
        for _ in range(max(1, int(runs))):
            dist = _perturb(base_dist, rng, float(noise))
            got = route_domain(str(text), open_dist=dist,
                               prior_weight=prior_weight)["domain"]
            seen.append(got)
            hits += 1 if got == baseline else 0
        total_hits += hits
        total_runs += max(1, int(runs))
        rows.append({
            "text": str(text),
            "baseline": baseline,
            "stable_rate": round(hits / max(1, int(runs)), 4),
            "domains": {d: seen.count(d) for d in DOMAIN_ORDER},
        })
    return {
        "runs": max(1, int(runs)),
        "seed": int(seed),
        "noise": float(noise),
        "stable_rate": round(total_hits / max(1, total_runs), 4),
        "tasks": rows,
    }
