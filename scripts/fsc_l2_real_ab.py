"""FSC-L2 真实 LLM A/B（多轮画像；预注册见 docs/WUXING_L2_真实AB_预注册_2026-11-15.md）。

用法：
  python scripts/fsc_l2_real_ab.py --profile beginner --reps 1
  python scripts/fsc_l2_real_ab.py --profile novice --reps 2 --max-turns 9

原始产物：real_test/fsc_l2_shadow_ab/<stamp>/...
"""
import argparse
import json
import pathlib
import statistics
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

REPO = pathlib.Path(__file__).resolve().parent.parent
EST_PRICES = {"input": 1.0, "cache_read": 0.1, "output": 2.0}
KEYED_TURNS = [
    "在 docs/guide.md 写一份登录模块设计说明；工作流：docs",
    "在 backend/src/auth.py 实现登录接口，参考 docs/guide.md",
    "在 frontend/src/login.ts 实现登录页面",
    "在 tests/test_auth.py 编写登录接口测试",
]


def _read_jsonl(path: pathlib.Path) -> list:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _cost(usage: dict) -> float:
    return round(sum(int(usage.get(k) or 0) * EST_PRICES[k]
                     for k in EST_PRICES) / 1_000_000, 4)


def _coverage(stats: dict) -> tuple:
    """池计数 → (keyed, unkeyed)。"""
    return (int((stats or {}).get("keyed", 0) or 0),
            int((stats or {}).get("unkeyed", 0) or 0))


def _run_keyed(arm: str, rep: int, root: pathlib.Path,
               max_turns: int | None) -> dict:
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine

    wd = root / "keyed" / arm / f"r{rep}"
    wd.mkdir(parents=True, exist_ok=True)
    cfg = EngineConfig(use_real_shape=True, fsc_enabled=True,
                       fsc_connected_enabled=(arm == "on"),
                       max_parallel_units=2)
    t0 = time.time()
    error = ""
    rows = []
    eng = None
    try:
        eng = Engine(cfg=cfg, workdir=wd, llm="deepseek:deepseek-flash",
                     auto_confirm=True)
        sess = eng.start_session()
        for i, prompt in enumerate(KEYED_TURNS, 1):
            if max_turns is not None and i > max_turns:
                break
            tt = time.time()
            try:
                res = sess.send(prompt)
                status = str(getattr(res, "status", "") or "")
                usage = ((getattr(res, "metrics", None) or {}).get("usage", {}) or {})
                arts = len(getattr(res, "artifacts", None) or [])
            except Exception as exc:  # 实验记录任意失败
                status, usage, arts = "error", {}, 0
                error = f"turn{i}: {type(exc).__name__}: {exc}"
            rows.append({"round": i, "prompt": prompt, "status": status,
                         "duration_s": round(time.time() - tt, 2),
                         "input": int(usage.get("input", 0) or 0),
                         "output": int(usage.get("output", 0) or 0),
                         "cache_read": int(usage.get("cache_read", 0) or 0),
                         "artifacts": arts})
    except Exception as exc:  # 实验记录任意失败
        error = f"{type(exc).__name__}: {exc}"
    duration = round(time.time() - t0, 1)

    trace = _read_jsonl(wd / ".wuxing" / "trace.jsonl")
    def count(event: str) -> int:
        return sum(1 for r in trace if r.get("event") == event)

    l1_hits = sum(1 for r in trace if r.get("event") == "fsc_l1_lookup"
                  and r.get("hit"))
    digest_chars = sum(int(r.get("chars") or 0) for r in trace
                       if r.get("event") == "fsc_l2_digest")
    stale_matches = [r for r in trace if r.get("event") == "fsc_l2_match"
                     and r.get("stale")]
    prefix_if_fresh = sum(
        1 for r in stale_matches
        if r.get("same_domain")
        and float(r.get("score") or 0) >= 0.85
        and float(r.get("profile_sim") or 0) >= 0.85)
    usage = {"input": 0, "output": 0, "cache_read": 0}
    for r in rows:
        for k in usage:
            usage[k] += int(r.get(k) or 0)
    try:
        fsc_stats = (eng.orchestrator.session_pool.stats()
                     if eng is not None
                     and eng.orchestrator.session_pool is not None else {})
    except Exception:  # 观测指标尽力而为
        fsc_stats = {}
    keyed, unkeyed = _coverage(fsc_stats)
    statuses = [str(r.get("status") or "") for r in rows]
    summary = {
        "profile": "keyed", "arm": arm, "rep": rep,
        "workdir": str(wd), "duration_s": duration, "error": error,
        "turns": len(rows), "done": statuses.count("done"),
        "errors": sum(1 for s in statuses if s == "error"),
        "statuses": statuses, "usage": usage, "cost_est": _cost(usage),
        "ch_last": (rows[-1].get("cache_read", 0) / rows[-1].get("input", 1)
                    if rows and rows[-1].get("input") else None),
        "l1_hits": l1_hits,
        "l2_snapshot": count("fsc_l2_snapshot"),
        "l2_match": count("fsc_l2_match"),
        "l2_digest": count("fsc_l2_digest"),
        "l2_prefix": count("fsc_l2_prefix"),
        "l2_prefix_blocked": count("fsc_l2_prefix_blocked"),
        "l2_reject": count("fsc_l2_reject"),
        "l2_digest_chars": digest_chars,
        "l2_stale_matches": len(stale_matches),
        "l2_prefix_if_fresh": prefix_if_fresh,
        "keyed": keyed, "unkeyed": unkeyed,
        "key_coverage": round(keyed / (keyed + unkeyed), 4)
        if (keyed + unkeyed) else None,
    }
    (wd / "ab_run.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def _run_one(profile: str, arm: str, rep: int, root: pathlib.Path,
             max_turns: int | None) -> dict:
    if profile == "keyed":
        return _run_keyed(arm, rep, root, max_turns)
    from wuxing.real_test import run_profile

    wd = root / profile / arm / f"r{rep}"
    wd.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    error = ""
    rows = []
    try:
        rows = run_profile(profile, wd, llm="deepseek:deepseek-flash",
                           real_shape=True, max_turns=max_turns,
                           max_parallel=2, fsc=True,
                           fsc_connected=(arm == "on"))
    except Exception as exc:  # 实验需记录任意失败并停止
        error = f"{type(exc).__name__}: {exc}"
    duration = round(time.time() - t0, 1)

    trace = _read_jsonl(wd / ".wuxing" / "trace.jsonl")
    def count(event: str) -> int:
        return sum(1 for r in trace if r.get("event") == event)

    l1_hits = sum(1 for r in trace if r.get("event") == "fsc_l1_lookup"
                  and r.get("hit"))
    digest_chars = sum(int(r.get("chars") or 0) for r in trace
                       if r.get("event") == "fsc_l2_digest")
    stale_matches = [r for r in trace if r.get("event") == "fsc_l2_match"
                     and r.get("stale")]
    prefix_if_fresh = sum(
        1 for r in stale_matches
        if r.get("same_domain")
        and float(r.get("score") or 0) >= 0.85
        and float(r.get("profile_sim") or 0) >= 0.85)
    usage = {"input": 0, "output": 0, "cache_read": 0}
    for r in rows:
        for k in usage:
            usage[k] += int(r.get(k) or 0)
    try:
        rep = json.loads((wd / "real_test_report.json").read_text(encoding="utf-8"))
        fsc_stats = (rep.get("summary") or {}).get("fsc") or {}
    except (OSError, ValueError):
        fsc_stats = {}
    keyed, unkeyed = _coverage(fsc_stats)
    statuses = [str(r.get("status") or "") for r in rows]
    done = statuses.count("done")
    errors = sum(1 for s in statuses if s in ("error", "failed"))
    summary = {
        "profile": profile, "arm": arm, "rep": rep,
        "workdir": str(wd), "duration_s": duration, "error": error,
        "turns": len(rows), "done": done, "errors": errors,
        "statuses": statuses,
        "usage": usage, "cost_est": _cost(usage),
        "ch_last": rows[-1].get("cache_read_ratio") if rows else None,
        "l1_hits": l1_hits,
        "l2_snapshot": count("fsc_l2_snapshot"),
        "l2_match": count("fsc_l2_match"),
        "l2_digest": count("fsc_l2_digest"),
        "l2_prefix": count("fsc_l2_prefix"),
        "l2_prefix_blocked": count("fsc_l2_prefix_blocked"),
        "l2_digest_chars": digest_chars,
        "fsc_reused_turns": sum(1 for r in rows if r.get("fsc_reused")),
        "l2_stale_matches": len(stale_matches),
        "l2_prefix_if_fresh": prefix_if_fresh,
        "keyed": keyed, "unkeyed": unkeyed,
        "key_coverage": round(keyed / (keyed + unkeyed), 4)
        if (keyed + unkeyed) else None,
    }
    (wd / "ab_run.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def _aggregate(rows: list) -> dict:
    if not rows:
        return {}
    n = len(rows)
    return {
        "runs": n,
        "turns": sum(r["turns"] for r in rows),
        "done": sum(r["done"] for r in rows),
        "done_rate": round(sum(r["done"] for r in rows)
                           / max(1, sum(r["turns"] for r in rows)), 4),
        "errors": sum(r["errors"] for r in rows),
        "cost_est": round(sum(r["cost_est"] for r in rows), 4),
        "duration_s": round(sum(r["duration_s"] for r in rows), 1),
        "l1_hits": sum(r["l1_hits"] for r in rows),
        "l2_digest": sum(r["l2_digest"] for r in rows),
        "l2_prefix": sum(r["l2_prefix"] for r in rows),
        "l2_match": sum(r["l2_match"] for r in rows),
        "l2_snapshot": sum(r["l2_snapshot"] for r in rows),
        "l2_prefix_blocked": sum(r["l2_prefix_blocked"] for r in rows),
        "l2_digest_chars": sum(r["l2_digest_chars"] for r in rows),
        "l2_stale_matches": sum(r.get("l2_stale_matches", 0) for r in rows),
        "l2_prefix_if_fresh": sum(r.get("l2_prefix_if_fresh", 0) for r in rows),
        "keyed": sum(r.get("keyed", 0) for r in rows),
        "unkeyed": sum(r.get("unkeyed", 0) for r in rows),
        "key_coverage": round(
            sum(r.get("keyed", 0) for r in rows)
            / max(1, sum(r.get("keyed", 0) + r.get("unkeyed", 0)
                         for r in rows)), 4),
        "mean_ch": round(statistics.mean(
            [r["ch_last"] for r in rows if r["ch_last"] is not None]), 4)
        if any(r["ch_last"] is not None for r in rows) else None,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--profile", default="beginner")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--max-turns", type=int, default=None)
    p.add_argument("--root", default=None)
    p.add_argument("--arms", default="off,on")
    args = p.parse_args()
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    root = pathlib.Path(args.root) if args.root else (
        REPO / "real_test" / "fsc_l2_shadow_ab" / stamp)
    root.mkdir(parents=True, exist_ok=True)
    print(f"root={root} profile={args.profile} reps={args.reps} arms={arms}",
          flush=True)
    rows = []
    for rep in range(1, max(1, args.reps) + 1):
        order = ["off", "on"] if rep % 2 else ["on", "off"]
        order = [a for a in order if a in arms]
        for arm in order:
            print(f"[rep {rep}] {args.profile}/{arm} ...", flush=True)
            row = _run_one(args.profile, arm, rep, root, args.max_turns)
            rows.append(row)
            (root / "results.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8")
            print(f"  -> done={row['done']}/{row['turns']} "
                  f"err={row['errors']} cost=¥{row['cost_est']} "
                  f"l1={row['l1_hits']} l2d={row['l2_digest']} "
                  f"l2p={row['l2_prefix']} dur={row['duration_s']}s",
                  flush=True)
            if row["error"]:
                print(f"HALT: {row['error']}", flush=True)
                agg = {a: _aggregate([r for r in rows if r["arm"] == a])
                       for a in arms}
                (root / "summary.json").write_text(
                    json.dumps({"result": "halt", "aggregate": agg,
                                "rows": rows}, ensure_ascii=False, indent=2),
                    encoding="utf-8")
                return 3
    agg = {a: _aggregate([r for r in rows if r["arm"] == a]) for a in arms}
    out = {"result": "ok", "profile": args.profile, "reps": args.reps,
           "aggregate": agg, "rows": rows}
    (root / "summary.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(agg, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
