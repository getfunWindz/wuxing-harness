"""工作区真实交付物索引（从 orchestrator 抽出；行为保持不变）。

P0-1 D（评估方向）：verify 验收对象定位——manifest 中「摘要/结果类」产物
不是交付物本体；真实代码/数据文件才是（REAL-15/T-2 误杀根因）。
kind="" 保留（模型自写文件未声明 kind——可能是真交付物，宁覆盖勿遗漏）。

2026-12-05：新增打分排序 `rank_deliverables(scoring_enabled=True)`；
默认仍走原有 reversed 扫描语义（新→旧、去重、前 N）。
"""
from __future__ import annotations

# 摘要/结果类产物：不是验收对象本体
SUMMARY_KINDS = frozenset({"plan", "result", "verdict", "acceptance", "design"})
# 内部账本路径：不作为交付物暴露
INTERNAL_PATHS = frozenset(
    {"task_state.json", "manifest.json", "brain_memory.json"})


def _scan(ws) -> list:
    """reversed 扫描 + 过滤 + 去重（保持既有「新→旧」语义）。"""
    out: list[tuple[str, str]] = []
    try:
        items = list(ws.manifest() or [])
    except Exception:  # 索引是辅助设施，失败不阻断
        return out
    for artifact in reversed(items):
        path = str(getattr(artifact, "path", "") or "")
        kind = str(getattr(artifact, "kind", "") or "")
        if not path or kind in SUMMARY_KINDS:
            continue
        if path.startswith(".wuxing/") or "/.wuxing/" in path:
            continue
        if path in INTERNAL_PATHS or any(path == x[0] for x in out):
            continue
        out.append((path, kind))
    return out


def rank_deliverables(ws, *, query_text="", verify_paths=(), limit=10,
                      scoring_enabled=False):
    """真实交付物索引（默认：新→旧；打分档：路径命中→词法→时新→依赖保底）。"""
    rows = _scan(ws)
    cap = max(0, int(limit or 0))
    if not scoring_enabled:
        return rows[:cap]
    from wuxing import relevance as _rel
    text = str(query_text or "")
    q = _rel.tokens(text)
    forced = [str(p) for p in (verify_paths or ()) if str(p)]
    scored = []
    for idx, (path, kind) in enumerate(rows):
        path_hit = 1.0 if path and path in text else 0.0
        lex = _rel.weighted_jaccard(q, _rel.tokens(path + " " + kind))
        rec = 1.0 - (idx / max(1, len(rows)))
        score = round(0.5 * path_hit + 0.3 * lex
                      + 0.2 * rec
                      + (0.3 if path in forced else 0.0), 4)
        scored.append((score, path, kind))
    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = [(p, "") for p in forced[:cap]]
    for _score, path, kind in scored:
        if len(picked) >= cap:
            break
        if path in forced:
            continue
        picked.append((path, kind))
    return picked[:cap]


def real_deliverable_index(ws, limit: int = 10) -> list[tuple[str, str]]:
    """工作区真实交付物索引 → [(path, kind)]（新→旧，去重；默认行为不变）。"""
    return rank_deliverables(ws, limit=limit)
