"""注入两臂真实模型校准（预注册：docs/WUXING_注入两臂_真实LLM_预注册_2026-12-05.md）。

用法：
  python -m scripts.injection_ab_real --tasks stats-cli,csv-column-sum --arms A,B \
      --reps 1 --model deepseek:deepseek-flash --timeout 600

每个 run 在独立子进程中执行（可超时终止）；工作区写 `config.jsonc` 只覆盖臂开关。
默认 dry-run；`--yes` 才真实调用。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

DEFAULT_SUITE = REPO / "eval" / "real" / "tasks.json"
DEFAULT_ROOT = REPO / "real_test" / "injection_ab"


def load_suite(path=DEFAULT_SUITE) -> list:
    data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return list(data.get("tasks") or [])


def arm_overlay(arm: str, llm: str = "", extra=None,
                tier: str = "") -> dict:
    """臂开关（写入工作区 config.jsonc，与全局配置合并）。

    extra：厂商/providers/窗口等附加配置；臂开关最后写入，保证不被覆盖。
    """
    out = dict(extra or {})
    out["session_transcript_enabled"] = arm == "B"
    out["context_pipeline_enabled"] = arm == "B"
    if arm == "B":
        out["context_pipeline_budget_tokens"] = 0
        out["context_pipeline_layer_caps"] = {}
    if llm:
        out["llm"] = llm
    if tier:
        out["speed_tier"] = tier
    return out


def _trace_counts(wd: pathlib.Path) -> dict:
    path = wd / ".wuxing" / "trace.jsonl"
    counts = {"context_over_budget": 0, "context_over_target": 0,
              "fsc_supplement": 0,
              "supplement_chars": 0, "system_est_tokens": 0,
              "supplements": 0, "llm_calls": 0, "input_tokens": 0,
              "output_tokens": 0, "cache_read": 0, "cache_write": 0,
              "tier": [], "domains": {}}
    if not path.is_file():
        return counts
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        name = str(row.get("event") or row.get("name") or "")
        if name == "context_over_budget":
            counts["context_over_budget"] += 1
        elif name == "context_over_target":
            counts["context_over_target"] += 1
        elif name == "fsc_supplement":
            counts["fsc_supplement"] += 1
            counts["supplements"] += int(row.get("count") or 0)
            counts["supplement_chars"] += int(row.get("chars") or 0)
        elif name == "llm_call":
            counts["llm_calls"] += 1
            for key, name_out in (("input", "input_tokens"),
                                  ("output", "output_tokens"),
                                  ("cache_read", "cache_read"),
                                  ("cache_write", "cache_write")):
                counts[name_out] += int(row.get(key) or 0)
        elif name == "unit_started":
            counts["system_est_tokens"] += int(
                row.get("system_est_tokens") or 0)
            dom = str(row.get("domain") or "")
            if dom:
                counts["domains"][dom] = counts["domains"].get(dom, 0) + 1
        elif name == "shape_tier":
            counts["tier"].append({k: row.get(k) for k in
                                   ("tier", "effective", "escalated",
                                    "budget", "rounds")})
    return counts


def _declared_tests(files) -> list:
    try:
        from scripts.real_suite import _declared_tests as impl
        return impl(files)
    except Exception:  # 冒烟/测试环境缺少 real_suite 依赖时退化为前缀判定
        return [f for f in (files or ()) if str(f).startswith("test_")]


def _checks(wd: pathlib.Path, task: dict) -> dict:
    from scripts.real_suite import check_files, check_pytest
    checks = {}
    files = list(task.get("files") or ())
    if files:
        checks["files"] = check_files(wd, files)
    if task.get("pytest"):
        declared = _declared_tests(files)
        checks["pytest"] = check_pytest(wd, declared or None, timeout=300)
    return checks


def has_fallback_units(units) -> bool:
    """形状化异常兜底：单碎片 F-fallback*（不可与正常 DAG 结果同口径比较）。"""
    for unit in units or ():
        uid = (unit.get("unit_id") if isinstance(unit, dict)
               else getattr(unit, "unit_id", ""))
        if str(uid or "").startswith("F-fallback"):
            return True
    return False


def _unit_errors(units) -> list:
    out = []
    for unit in units or ():
        fc = str(getattr(unit, "failure_class", "") or "")
        status = str(getattr(unit, "status", "") or "")
        if fc or status in ("failed", "blocked"):
            out.append({"unit_id": str(getattr(unit, "unit_id", "") or ""),
                        "status": status, "failure_class": fc,
                        "error": str(getattr(unit, "error", "") or "")[:300]})
    return out


def run_single(task: dict, *, arm: str, rep: int, root, llm: str = "",
               timeout: float = 600, extra=None, llm_spec=None,
               tier: str = "") -> dict:
    """单 run（同进程；由 CLI 的 --single 在子进程里调用）。"""
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine

    root = pathlib.Path(root)
    wd = root / str(task["id"]) / f"{arm}-r{rep}"
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, exist_ok=True)
    (wd / "config.jsonc").write_text(
        json.dumps(arm_overlay(arm, llm, extra, tier), ensure_ascii=False,
                   indent=1),
        encoding="utf-8")
    row = {"task_id": str(task.get("id") or ""), "arm": arm, "rep": rep,
           "workspace": str(wd), "status": "", "duration_s": 0.0,
           "cost": None, "cache_read_ratio": None, "checks": {},
           "units_error": [], "shape_notice": "", "invalid": False,
           "error": ""}
    t0 = time.time()
    eng = None
    try:
        eng = (Engine(workdir=wd, auto_confirm=True, llm=llm_spec)
               if llm_spec else Engine(workdir=wd, auto_confirm=True))
        conv = ConversationState(wd / ".wuxing" / "conversation.jsonl")
        res = eng.run_task(str(task.get("task") or ""), conversation=conv)
        row["status"] = str(getattr(res, "status", "") or "")
        metrics = getattr(res, "metrics", None) or {}
        cost = metrics.get("cost") or {}
        row["cost"] = cost.get("estimate")
        row["cache_read_ratio"] = cost.get("cache_read_ratio")
        row["usage"] = {k: cost.get(k) for k in
                        ("input", "output", "cache_read", "calls")
                        if k in cost}
        row["fallback"] = has_fallback_units(getattr(res, "units", None))
        row["units_error"] = _unit_errors(getattr(res, "units", None))
        row["checks"] = _checks(wd, task)
    except Exception as exc:  # run 失败要留证据，不吞
        row["status"] = "error"
        row["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        row["duration_s"] = round(time.time() - t0, 1)
    row["trace"] = _trace_counts(wd)
    row["shape_notice"] = str(
        getattr(eng, "_shape_notice", "") or "")[:200] if eng else ""
    row["invalid"] = bool(row["shape_notice"] or row.get("fallback"))
    expect = str(task.get("expect_status") or "done")
    row["checks"]["status"] = {"ok": row["status"] == expect,
                               "expect": expect, "actual": row["status"]}
    row["ok"] = bool(row["checks"]) and all(
        bool(c.get("ok")) for c in row["checks"].values())
    return row


def _run_child(task: dict, arm: str, rep: int, root, llm: str,
               timeout: float, extra=None, llm_spec=None,
               tier: str = "") -> dict:
    payload = json.dumps({"task": task, "arm": arm, "rep": rep,
                          "root": str(root), "llm": llm,
                          "extra": extra or {},
                          "llm_spec": llm_spec or None,
                          "tier": tier},
                         ensure_ascii=False)
    cmd = [sys.executable, str(pathlib.Path(__file__).resolve()),
           "--single", payload]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"task_id": str(task.get("id") or ""), "arm": arm,
                "rep": rep, "status": "timeout", "duration_s": timeout,
                "checks": {}, "ok": False, "error": "timeout"}
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {"task_id": str(task.get("id") or ""), "arm": arm, "rep": rep,
            "status": "error", "checks": {}, "ok": False,
            "error": (proc.stderr or "")[-300:]}


def summarize(rows: list) -> dict:
    arms = {}
    for row in rows:
        arm = str(row.get("arm") or "")
        block = arms.setdefault(arm, {"runs": 0, "ok": 0, "done": 0,
                                      "cost": 0.0, "over_budget": 0,
                                      "over_target": 0,
                                      "supplements": 0,
                                      "supplement_events": 0,
                                      "invalid": 0})
        block["runs"] += 1
        block["ok"] += 1 if row.get("ok") else 0
        block["done"] += 1 if row.get("status") == "done" else 0
        block["cost"] += float(row.get("cost") or 0.0)
        block["over_budget"] += int(
            (row.get("trace") or {}).get("context_over_budget") or 0)
        block["over_target"] += int(
            (row.get("trace") or {}).get("context_over_target") or 0)
        block["supplements"] += int(
            (row.get("trace") or {}).get("supplements") or 0)
        block["supplement_events"] += int(
            (row.get("trace") or {}).get("fsc_supplement") or 0)
        block["invalid"] += 1 if row.get("invalid") else 0
    for block in arms.values():
        block["cost"] = round(block["cost"], 4)
    return {"arms": arms, "runs": len(rows)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="injection-ab-real")
    ap.add_argument("--single", default="", help="内部：单 run JSON")
    ap.add_argument("--suite", default=str(DEFAULT_SUITE))
    ap.add_argument("--tasks", default="", help="任务 id（逗号分隔；空=前 4 个）")
    ap.add_argument("--all", action="store_true", help="跑完整 cli 套件")
    ap.add_argument("--tier", default="", help="显式档位 fast/normal/max")
    ap.add_argument("--arms", default="A,B")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--model", default="deepseek:deepseek-flash")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--max-cost", type=float, default=20.0)
    ap.add_argument("--extra", default="", help="附加配置 JSON（providers/window 等）")
    ap.add_argument("--llm-spec", default="",
                    help="显式 provider spec JSON（dict，含 base_url/credential_ref）")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)

    if args.single:
        spec = json.loads(args.single)
        row = run_single(spec["task"], arm=spec["arm"], rep=int(spec["rep"]),
                         root=spec["root"], llm=str(spec.get("llm") or ""),
                         extra=spec.get("extra") or None,
                         llm_spec=spec.get("llm_spec") or None,
                         tier=str(spec.get("tier") or ""))
        print(json.dumps(row, ensure_ascii=False))
        return 0

    tasks = load_suite(args.suite)
    if args.tasks:
        want = {x.strip() for x in args.tasks.split(",") if x.strip()}
        tasks = [t for t in tasks if str(t.get("id")) in want]
    elif args.all:
        tasks = [t for t in tasks if str(t.get("kind")) == "cli"]
    else:
        tasks = tasks[:4]
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if not args.yes:
        print(f"[injection-ab] dry-run：{len(tasks)} 任务 × {arms} × {args.reps}")
        for t in tasks:
            print(f"  - {t['id']}")
        print("[injection-ab] 加 --yes 真实执行（消耗 API）")
        return 0

    extra = json.loads(args.extra) if args.extra else None
    llm_spec = json.loads(args.llm_spec) if args.llm_spec else None
    model = str((extra or {}).get("llm") or args.model)
    root = pathlib.Path(args.root)
    (root / "out").mkdir(parents=True, exist_ok=True)
    rows, spent = [], 0.0
    stop = False
    for task in tasks:
        for arm in arms:
            if stop:
                break
            for rep in range(args.reps):
                print(f"[injection-ab] {task['id']} {arm} r{rep} …", flush=True)
                # llm_spec 显式装配时，不把（可能是 provider id 的）标签写进
                # config.llm——配置校验只认 type:model
                child_llm = "" if llm_spec else model
                row = _run_child(task, arm, rep, root, child_llm,
                                 args.timeout, extra, llm_spec, args.tier)
                rows.append(row)
                spent += float(row.get("cost") or 0.0)
                print(f"  → {row.get('status')} ok={row.get('ok')} "
                      f"cost={row.get('cost')} {row.get('duration_s')}s",
                      flush=True)
                if spent > args.max_cost:
                    print(f"[injection-ab] 成本 {spent:.3f} > {args.max_cost}，停止")
                    stop = True
                    break
            if stop:
                break
        if stop:
            break
    report = {"model": model, "arms": arms, "reps": args.reps,
              "tasks": [t["id"] for t in tasks], "rows": rows,
              "summary": summarize(rows), "spent": round(spent, 4)}
    out = root / "out" / f"injection_ab-{int(time.time())}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"[injection-ab] 报告 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
