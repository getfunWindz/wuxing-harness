"""相关性打分离线校准（2026-12-05）。

重放 T1/T2 transcript（默认 real_test），在指定消息数阈值强制折叠，构造
"当前单元 → 折叠区间" 查询；用 DAG 祖先（unit_start.deps 传递闭包）做
"真正相关" 的自监督标签，比较四臂（chrono/recency/lex/full）：

- `recall`：被引用上游单元（路径链）的覆盖率（越高越好）
- `chars`：平均字符成本（越低越好）
- `dup`：选中内容与 checkpoint 摘要的 5-shingle 重叠（越低越好）

不调 LLM、不改生产默认；输出 JSON。
"""
from __future__ import annotations

import argparse
import json
import pathlib

from wuxing import relevance as R
from wuxing.fsc_select import select_supplements
from wuxing.session_transcript import _summarize_folded


def load_rows(path):
    rows = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _messages(rows):
    return [r for r in rows if r.get("kind") == "message"
            and isinstance(r.get("message"), dict)]


def _normalize(rows):
    """把 T2 行（assistant/tool_result）归一成 message 行（无 message 行时）。

    真实语料里多数是执行日志行（text），L1 只读 message 行；
    校准在这里做无损投影，不改变生产代码。
    """
    if _messages(rows):
        return rows
    out = []
    for r in rows:
        kind = str(r.get("kind") or "")
        if kind == "assistant":
            message = {"role": "assistant",
                       "content": str(r.get("text") or "")}
        elif kind == "tool_result":
            message = {"role": "tool", "content": str(r.get("text") or "")}
        else:
            continue
        if not message["content"]:
            continue
        out.append({"seq": r.get("seq"), "kind": "message",
                    "message": message,
                    "unit_id": str(r.get("unit_id") or ""),
                    "lineage": {"unit_id": str(r.get("unit_id") or "")}})
    return out


def _fold(rows, fold_at):
    msgs = _messages(rows)
    if len(msgs) <= fold_at:
        return 0, []
    keep_from = int(msgs[-fold_at]["seq"])
    return keep_from, [r for r in msgs if int(r["seq"]) < keep_from]


def _unit_meta(rows):
    """unit_id → (domain, deps)；以及传递祖先集合。"""
    domain, deps = {}, {}
    for row in rows:
        if row.get("kind") != "unit_start":
            continue
        unit = str(row.get("unit_id") or "")
        if not unit:
            continue
        domain[unit] = str(row.get("domain") or "")
        deps[unit] = [str(d) for d in (row.get("deps") or ())]

    def ancestors(unit):
        seen, queue = set(), list(deps.get(unit, ()))
        while queue:
            dep = queue.pop(0)
            if dep in seen:
                continue
            seen.add(dep)
            queue.extend(deps.get(dep, ()))
        return seen

    return domain, {u: ancestors(u) for u in domain}


def _hops(unit, deps):
    """从 unit 出发的祖先跳数（1 起步；BFS，上限 3 与生产一致）。"""
    dist, queue = {}, [(str(d), 1) for d in deps.get(str(unit), ())]
    while queue:
        dep, hop = queue.pop(0)
        if dep in dist and dist[dep] <= hop:
            continue
        dist[dep] = hop
        queue.extend((str(x), hop + 1)
                     for x in deps.get(dep, ()) if hop < 3)
    return dist


def _producers(rows):
    """产物路径 → 产出单元（unit_end.artifacts）。"""
    out = {}
    for row in rows:
        if row.get("kind") != "unit_end":
            continue
        unit = str(row.get("unit_id") or "")
        for path in (row.get("artifacts") or ()):
            if unit and path:
                out[str(path)] = unit
    return out


def _refs_of(value, acc):
    if isinstance(value, str):
        for m in R._PATH_RE.finditer(value):
            acc.add(m.group(0))
    elif isinstance(value, dict):
        for v in value.values():
            _refs_of(v, acc)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _refs_of(v, acc)


def _targets(rows, producers):
    """当前单元（含其后续 assistant 工具参数）引用到的上游产出单元。"""
    out = {}
    for idx, row in enumerate(rows):
        if row.get("kind") != "unit_start":
            continue
        unit = str(row.get("unit_id") or "")
        acc = set()
        for later in rows[idx + 1:]:
            if later.get("kind") == "unit_end" and                     later.get("unit_id") == row.get("unit_id"):
                break
            if later.get("kind") != "assistant":
                continue
            if str(later.get("unit_id") or "") != unit:
                continue
            _refs_of(later.get("tool_calls") or (), acc)
        target = {producers[p] for p in acc
                  if p in producers and producers[p] != unit}
        if target:
            out[unit] = target
    return out


def _queries(rows):
    return [{"unit_id": str(r.get("unit_id") or ""),
             "domain": str(r.get("domain") or "")}
            for r in rows if r.get("kind") == "unit_start"]


def _arm_kwargs(arm):
    if arm == "chrono":
        return {"scoring_enabled": False}
    if arm == "recency":
        return {"scoring_enabled": True, "weights": {
            "lex": 0.0, "anc": 0.0, "dom": 0.0, "task": 0.0,
            "art": 0.0, "rec": 1.0, "status": 0.0, "dup": 0.0}}
    if arm == "lex":
        return {"scoring_enabled": True, "weights": {
            "lex": 1.0, "anc": 0.0, "dom": 0.0, "task": 0.0,
            "art": 0.0, "rec": 0.0, "status": 0.0, "dup": 0.0}}
    return {"scoring_enabled": True}


def run_arm(rows, *, arm, fold_at, budget, min_score=0.0):
    norm = _normalize(rows)
    start, folded = _fold(norm, fold_at)
    msgs = _messages(norm)
    if not folded or not msgs:
        return {"arm": arm, "recall": 0.0, "chars": 0.0, "dup": 0.0}
    domain, _anc = _unit_meta(rows)
    deps = {str(r.get("unit_id") or ""): [str(d) for d in (r.get("deps") or ())]
            for r in rows if r.get("kind") == "unit_start"}
    producers = _producers(rows)
    targets = _targets(rows, producers)
    refs, ref_units = [], set()
    for row in folded:
        unit = str(row.get("unit_id")
                   or (row.get("lineage") or {}).get("unit_id") or "")
        if not unit:
            continue
        ref_units.add(unit)
        refs.append({"unit_id": unit, "domain": domain.get(unit, ""),
                     "own_range": (int(row["seq"]), int(row["seq"])),
                     "last_round": int(row["seq"])})
    summary = _summarize_folded(folded)
    end = max(int(r["seq"]) for r in msgs)
    hit = total = 0
    chars = 0
    dup = []
    text = ""
    for q in _queries(rows):
        target = targets.get(q["unit_id"], set()) & ref_units
        if not target:
            continue
        got = select_supplements(
            norm, given=(start, end), refs=refs, ancestors=[],
            domain=q["domain"], max_chars=budget, dup_text=summary,
            query_text=str(q["unit_id"]), current_deliverables=(),
            ancestor_hops=_hops(q["unit_id"], deps),
            min_score=min_score, **_arm_kwargs(arm))
        picked = {str(s.unit_ids[0]) for s in got if s.unit_ids}
        hit += len(picked & target)
        total += len(target)
        text = "".join(s.text for s in got)
        chars += len(text)
        dup.append(R.jaccard(R.shingles(text), R.shingles(summary)))
    return {"arm": arm,
            "recall": round(hit / total, 4) if total else 0.0,
            "chars": chars,
            "dup": round(sum(dup) / len(dup), 4) if dup else 0.0}


def summarize(results):
    return [{"arm": arm, "recall": res["recall"],
             "chars": res["chars"], "dup": res["dup"]}
            for arm, res in results.items()]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="real_test")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--fold-at", type=int, default=8)
    ap.add_argument("--budget", type=int, default=8000)
    ap.add_argument("--min-score", type=float, default=0.0,
                    help="校准默认 0（评排序能力）；生产门槛另行裁决")
    args = ap.parse_args(argv)
    files = [p for p in sorted(pathlib.Path(args.root).rglob("*.jsonl"))
             if "transcripts" in p.as_posix()][:args.limit]
    arms = ("chrono", "recency", "lex", "full")
    agg = {a: {"recall": 0.0, "chars": 0.0, "dup": 0.0} for a in arms}
    used = sessions_with_targets = eval_queries = 0
    for path in files:
        rows = load_rows(path)
        if not _normalize(rows):
            continue
        used += 1
        if _targets(rows, _producers(rows)):
            sessions_with_targets += 1
            eval_queries += len(_targets(rows, _producers(rows)))
        for arm in arms:
            res = run_arm(rows, arm=arm, fold_at=args.fold_at,
                          budget=args.budget, min_score=args.min_score)
            for key in ("recall", "chars", "dup"):
                agg[arm][key] += res[key]
    n = max(1, used)
    table = [{"arm": a, **{k: round(v / n, 4) for k, v in agg[a].items()}}
             for a in arms]
    print(json.dumps(table, ensure_ascii=False, indent=2))
    print(f"# sessions={used} with_targets={sessions_with_targets} "
          f"eval_queries={eval_queries}", file=__import__("sys").stderr)
    return table


if __name__ == "__main__":
    main()
