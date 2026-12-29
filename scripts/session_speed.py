"""会话连续性速度实验（2026-11-20）：同工作区同会话 3 轮 A/B。

对照：T1 off vs on（closure/verify 门槛同步 off）。每轮同一会话累积：
  1) 创建 greeter.py + pytest
  2) 追加 farewell + pytest
  3) 新增 README + pytest
用法：python -m scripts.session_speed --repeats 3 --yes

2026-11-23（批5b）：新增 `--experiment prompt3`（zh / en / concise 三臂），
并在每轮记录调用级缓存命中与 `cache_prefix_diff.break_layer` 分布。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import shutil
import statistics
import time

from scripts.speed_baseline import (
    _read_trace,
    arm_config,
    arms_for,
    base_config,
    trace_stats,
)
from wuxing.conversation import ConversationState
from wuxing.engine import Engine

REPO = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO / "real_test" / "session_speed"
TURNS = [
    {
        "id": "T1-greet",
        "task": ("创建 greeter.py，包含 greet(name) 返回 'Hello, <name>!'；"
                 "创建 test_greeter.py 用 pytest 覆盖正常用例；"
                 "运行 pytest 确保通过。"),
    },
    {
        "id": "T2-farewell",
        "task": ("在现有 greeter.py 中新增 farewell(name)，返回 'Bye, <name>!'；"
                 "在现有 test_greeter.py 中补充 farewell 的测试用例；"
                 "运行 pytest 确保全部通过。"),
    },
    {
        "id": "T3-readme",
        "task": ("在现有项目根目录新增 README.md，说明 greet 与 farewell 的用法"
                 "（各给一个示例）；运行 pytest 确保现有测试仍全部通过。"),
    },
]


def _read(wd: pathlib.Path, name: str) -> str:
    path = wd / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def check_turn(turn_id: str, wd: pathlib.Path) -> dict:
    from scripts.real_suite import check_files, check_pytest
    checks: dict = {}
    if turn_id == "T1-greet":
        checks["files"] = check_files(wd, ["greeter.py", "test_greeter.py"])
        checks["pytest"] = check_pytest(wd, ["test_greeter.py"])
    elif turn_id == "T2-farewell":
        checks["farewell_impl"] = {
            "ok": "farewell" in _read(wd, "greeter.py")}
        checks["farewell_test"] = {
            "ok": "farewell" in _read(wd, "test_greeter.py")}
        checks["pytest"] = check_pytest(wd, ["test_greeter.py"])
    else:
        readme = _read(wd, "README.md")
        checks["readme"] = {"ok": bool(readme.strip())}
        checks["readme_greet"] = {"ok": "greet" in readme}
        checks["readme_farewell"] = {"ok": "farewell" in readme}
        checks["pytest"] = check_pytest(wd, ["test_greeter.py"])
    return checks


def _cache_stats(rows: list, since: float) -> dict:
    """本轮调用级缓存：命中率中位数 + break_layer 计数。"""
    breaks: dict = {}
    ratios: list = []
    for row in rows:
        if float(row.get("ts") or 0) < since:
            continue
        if row.get("event") != "llm_call":
            continue
        diff = row.get("cache_prefix_diff") or {}
        layer = str(diff.get("break_layer") or "none")
        breaks[layer] = breaks.get(layer, 0) + 1
        ratio = row.get("cache_read_ratio")
        if isinstance(ratio, (int, float)):
            ratios.append(float(ratio))
    return {
        "breaks": breaks,
        "ratio_median": (round(statistics.median(ratios), 3)
                         if ratios else None),
        "calls": len(ratios),
    }


def run_chain(*, arm: str, rep: int, base, out_dir: pathlib.Path,
              experiment: str = "t1") -> dict:
    wd = out_dir / "runs" / f"{arm}-r{rep}"
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, exist_ok=True)
    cfg = arm_config(base, arm, experiment)
    conversation = ConversationState(wd / ".wuxing" / "session.jsonl")
    engine = Engine(workdir=wd, cfg=cfg, auto_confirm=True)
    rows = []
    for turn in TURNS:
        started = time.perf_counter()
        since = time.time()
        try:
            res = engine.run_task(turn["task"], conversation=conversation)
            wall = time.perf_counter() - started
            status = str(getattr(res, "status", "") or "")
            metrics = getattr(res, "metrics", None) or {}
            usage = metrics.get("usage") or {}
            cost = metrics.get("cost") or {}
            checks = check_turn(turn["id"], wd)
            ok = status == "done" and all(c.get("ok") for c in checks.values())
            rows.append({
                "turn": turn["id"], "arm": arm, "rep": rep,
                "status": status, "ok": bool(ok),
                "wall_s": round(wall, 2),
                "calls": int(metrics.get("llm_calls") or 0),
                "input": int(usage.get("input") or 0),
                "output": int(usage.get("output") or 0),
                "cache_read": int(usage.get("cache_read") or 0),
                "cache_ratio": cost.get("cache_read_ratio"),
                "cost": cost.get("estimate"),
                "units": len(getattr(res, "units", None) or []),
                "checks": checks,
                "cache": _cache_stats(_read_trace(wd), since),
                "trace": trace_stats(_read_trace(wd)),
            })
        except Exception as exc:
            rows.append({"turn": turn["id"], "arm": arm, "rep": rep,
                         "status": "error", "ok": False,
                         "wall_s": round(time.perf_counter() - started, 2),
                         "error": f"{type(exc).__name__}: {exc}"})
    result = {"arm": arm, "rep": rep, "workspace": str(wd),
              "rows": rows,
              "total_wall_s": round(sum(r.get("wall_s") or 0 for r in rows), 2),
              "total_calls": sum(int(r.get("calls") or 0) for r in rows),
              "ok": all(r.get("ok") for r in rows)}
    (wd / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _median(values: list) -> float:
    return round(statistics.median(values), 2) if values else 0.0


def render_t1(results: list, *, model: str) -> str:
    by_arm: dict = {}
    for result in results:
        by_arm.setdefault(result["arm"], []).append(result)
    lines = [
        "# WUXING 会话连续性速度实验（3 轮同会话）", "",
        f"> 生成：{dt.datetime.now(dt.timezone.utc).isoformat()} · 模型：`{model}`",
        "> 对照：T1 off vs on；同工作区同会话，closure/verify 门槛同步 off。",
        "", "## 总体", "", "| 指标 | off | on | 变化 |", "|---|---|---|---|",
    ]
    for key, label in (("total_wall_s", "总 wall p50 (s)"),
                       ("total_calls", "总调用 p50")):
        vals = {}
        for arm in ("off", "on"):
            data = [float(r[key]) for r in by_arm.get(arm, [])]
            vals[arm] = round(statistics.median(data), 2) if data else 0.0
        delta = ("—" if not vals["off"]
                 else f"{(vals['on'] - vals['off']) / vals['off'] * 100:+.1f}%")
        lines.append(f"| {label} | {vals['off']} | {vals['on']} | {delta} |")
    pass_counts = {}
    for arm in ("off", "on"):
        data = by_arm.get(arm, [])
        pass_counts[arm] = f"{sum(1 for r in data if r['ok'])}/{len(data)}"
    lines.append(f"| 全链通过 | {pass_counts['off']} | {pass_counts['on']} | — |")
    lines += ["", "## 分轮（中位数）", "",
              "| 轮次 | 指标 | off | on |", "|---|---|---|---|"]
    for turn in TURNS:
        for key, label in (("wall_s", "wall (s)"), ("calls", "调用"),
                           ("input", "输入 tokens")):
            vals = {}
            for arm in ("off", "on"):
                points = [float(r[key]) for result in by_arm.get(arm, [])
                          for r in result["rows"] if r["turn"] == turn["id"]]
                vals[arm] = round(statistics.median(points), 2) if points else 0
            lines.append(f"| {turn['id']} | {label} | {vals['off']} | "
                         f"{vals['on']} |")
    lines += ["", "## 说明", "",
              "- 同一会话连续 3 轮；每臂独立工作区，轮次顺序固定。",
              "- T1 on 的模型可见历史为主 transcript；off 为会话历史聚合段。",
              "- 每轮 pytest 检查在 wall 之后执行，不计入 wall。"]
    return "\n".join(lines) + "\n"


def render_prompt3(results: list, *, model: str) -> str:
    arms = ("zh", "en", "concise")
    labels = {"zh": "中文 zh", "en": "英文 en", "concise": "英文 + 简洁"}
    by_arm: dict = {}
    for result in results:
        by_arm.setdefault(result["arm"], []).append(result)
    head = " | ".join(labels[a] for a in arms)
    lines = [
        "# WUXING 批5b：多轮（3 轮同会话）缓存观测", "",
        f"> 生成：{dt.datetime.now(dt.timezone.utc).isoformat()} · 模型：`{model}`",
        "> 对照：zh / en / en+简洁；同工作区同会话 3 轮。",
        "", "## 总体", "", f"| 指标 | {head} |", "|---|---|---|---|",
    ]
    for key, label in (("total_wall_s", "总 wall p50 (s)"),
                       ("total_calls", "总调用 p50")):
        vals = {a: _median([float(r[key]) for r in by_arm.get(a, [])])
                for a in arms}
        lines.append(f"| {label} | " + " | ".join(str(vals[a]) for a in arms)
                     + " |")
    cells = []
    for a in arms:
        data = by_arm.get(a, [])
        cells.append(f"{sum(1 for r in data if r['ok'])}/{len(data)}")
    lines.append("| 全链通过 | " + " | ".join(cells) + " |")
    lines += ["", "## 分轮（中位数）", "",
              f"| 轮次 | 指标 | {head} |", "|---|---|---|---|---|"]
    for turn in TURNS:
        for key, label in (("wall_s", "wall (s)"), ("calls", "调用"),
                           ("input", "输入 tokens"),
                           ("cache_read", "缓存读 tokens")):
            vals = []
            for a in arms:
                points = [float(r[key]) for result in by_arm.get(a, [])
                          for r in result["rows"]
                          if r["turn"] == turn["id"]
                          and isinstance(r.get(key), (int, float))]
                vals.append(_median(points))
            lines.append(f"| {turn['id']} | {label} | "
                         + " | ".join(str(v) for v in vals) + " |")
        for key, label in (("cache_ratio", "任务缓存命中"),
                           ("ratio_median", "调用缓存命中中位数")):
            vals = []
            for a in arms:
                points = []
                for result in by_arm.get(a, []):
                    for r in result["rows"]:
                        if r["turn"] != turn["id"]:
                            continue
                        if key == "ratio_median":
                            point = (r.get("cache") or {}).get("ratio_median")
                        else:
                            point = r.get("cache_ratio")
                        if isinstance(point, (int, float)):
                            points.append(float(point))
                vals.append(_median(points))
            lines.append(f"| {turn['id']} | {label} | "
                         + " | ".join(str(v) for v in vals) + " |")
        break_cells = []
        for a in arms:
            counts: dict = {}
            for result in by_arm.get(a, []):
                for r in result["rows"]:
                    if r["turn"] != turn["id"]:
                        continue
                    for layer, n in (r.get("cache") or {}).get(
                            "breaks", {}).items():
                        counts[layer] = counts.get(layer, 0) + n
            break_cells.append(", ".join(f"{k}:{v}" for k, v in
                                         sorted(counts.items())) or "—")
        lines.append(f"| {turn['id']} | break_layer | "
                     + " | ".join(break_cells) + " |")
    lines += ["", "## 说明", "",
              "- 每轮 pytest 检查在 wall 之后执行，不计入 wall。",
              ("- `任务缓存命中` = 任务级 cost.cache_read_ratio；"
               "`调用缓存命中中位数` = 本轮 llm_call 的 cache_read_ratio 中位数。"),
              ("- `break_layer` 来自 trace `cache_prefix_diff`；"
               "messages 断点是 append-only 正常现象，system/tools 断点需关注。")]
    return "\n".join(lines) + "\n"


def render(results: list, *, model: str, experiment: str = "t1") -> str:
    if experiment == "prompt3":
        return render_prompt3(results, model=model)
    return render_t1(results, model=model)


def main() -> int:
    ap = argparse.ArgumentParser(prog="session-speed")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default=None)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--experiment", choices=("t1", "prompt3"), default="t1")
    args = ap.parse_args()
    arms = arms_for(args.experiment)
    if not args.yes:
        print(f"[session-speed] dry-run：{len(arms)} 臂 × {args.repeats} 次 × "
              f"{len(TURNS)} 轮 = {len(arms) * args.repeats * len(TURNS)} 次真实任务")
        return 0
    base = base_config()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_dir = pathlib.Path(args.out) if args.out else DEFAULT_ROOT / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "config.json").write_text(json.dumps(
        {"model": str(base.llm), "arms": list(arms),
         "experiment": args.experiment, "turns": [t["id"] for t in TURNS]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    results = []
    total = len(arms) * args.repeats
    index = 0
    for rep in range(1, args.repeats + 1):
        order = arms if rep % 2 == 1 else tuple(reversed(arms))
        for arm in order:
            index += 1
            target = out_dir / "runs" / f"{arm}-r{rep}" / "result.json"
            if args.resume and target.is_file():
                result = json.loads(target.read_text(encoding="utf-8"))
                print(f"[session-speed] {index}/{total} {arm} r{rep}（resume，"
                      f"total={result.get('total_wall_s')}s）", flush=True)
            else:
                print(f"[session-speed] {index}/{total} {arm} r{rep} ...",
                      flush=True)
                result = run_chain(arm=arm, rep=rep, base=base,
                                   out_dir=out_dir,
                                   experiment=args.experiment)
                print(f"[session-speed]   → ok={result['ok']} "
                      f"total={result['total_wall_s']}s "
                      f"calls={result['total_calls']}", flush=True)
            results.append(result)
            (out_dir / "results.json").write_text(
                json.dumps(results, ensure_ascii=False, indent=2),
                encoding="utf-8")
    (out_dir / "report.md").write_text(
        render(results, model=str(base.llm), experiment=args.experiment),
        encoding="utf-8")
    print(f"[session-speed] 完成：{len(results)} runs → {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
