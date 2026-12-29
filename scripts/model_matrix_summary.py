"""模型矩阵汇总：读取 injection_ab 报告 → 每模型一行（成功率/成本/速度/档位）。"""
from __future__ import annotations

import argparse
import glob
import json
import pathlib
import sys

try:  # Windows 控制台默认 GBK：¥/中文会炸，统一 UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass


def load_reports(root) -> list:
    out = []
    for path in sorted(glob.glob(str(pathlib.Path(root) / "**" /
                                     "injection_ab-*.json"), recursive=True)):
        try:
            out.append(json.loads(pathlib.Path(path).read_text(
                encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def summarize(reports: list) -> list:
    rows = []
    for report in reports:
        runs = list(report.get("rows") or ())
        if not runs:
            continue
        n = len(runs)
        walls = [float(r.get("duration_s") or 0) for r in runs]
        trace = [r.get("trace") or {} for r in runs]
        tiers = []
        for t in trace:
            tiers += list(t.get("tier") or ())
        domains = {}
        for t in trace:
            for dom, cnt in (t.get("domains") or {}).items():
                domains[dom] = domains.get(dom, 0) + int(cnt or 0)
        rows.append({
            "model": report.get("model") or "",
            "runs": n,
            "ok": sum(1 for r in runs if r.get("ok")),
            "done": sum(1 for r in runs if r.get("status") == "done"),
            "partial": sum(1 for r in runs if r.get("status") == "partial"),
            "failed": sum(1 for r in runs
                          if r.get("status") in ("failed", "error", "timeout")),
            "cost": round(sum(float(r.get("cost") or 0) for r in runs), 4),
            "wall_total": round(sum(walls), 1),
            "wall_avg": round(sum(walls) / n, 1),
            "input_tokens": sum(int(t.get("input_tokens") or 0) for t in trace),
            "output_tokens": sum(int(t.get("output_tokens") or 0)
                                 for t in trace),
            "cache_read": sum(int(t.get("cache_read") or 0) for t in trace),
            "calls": sum(int(t.get("llm_calls") or 0) for t in trace),
            "over_budget": sum(int(t.get("context_over_budget") or 0)
                               for t in trace),
            "tier_events": len(tiers),
            "tiers": ",".join(sorted({str(e.get("effective") or "")
                                      for e in tiers if e})),
            "domains": ",".join(f"{k}:{v}" for k, v in sorted(
                domains.items())),
            "tasks": len({r.get("task_id") for r in runs}),
        })
    rows.sort(key=lambda r: (-r["ok"], -r["done"], r["cost"]))
    return rows


def markdown(rows: list) -> str:
    head = ("| 模型 | 任务 | ok | done | partial | 失败 | 成本 | 平均 wall | "
            "input | output | cache | calls | over_budget | tier | 域分布 |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n")
    lines = [head]
    for r in rows:
        lines.append(
            f"| {r['model']} | {r['tasks']} | {r['ok']}/{r['runs']} | "
            f"{r['done']} | {r['partial']} | {r['failed']} | ¥{r['cost']} | "
            f"{r['wall_avg']}s | {r['input_tokens']} | {r['output_tokens']} | "
            f"{r['cache_read']} | {r['calls']} | {r['over_budget']} | "
            f"{r['tiers'] or '-'} | {r['domains']} |\n")
    return "".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="model-matrix-summary")
    ap.add_argument("--root", default="real_test/model_matrix")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rows = summarize(load_reports(args.root))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(markdown(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
