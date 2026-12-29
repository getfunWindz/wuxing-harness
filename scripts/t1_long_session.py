"""T1 长会话校验：同一 conversation 连续跑多任务，触发 checkpoint（40k 窗口覆盖）。

用法：
  python -m scripts.t1_long_session --yes --tasks stats-cli,csv-column-sum,json-config-merge,fix-until-green \
      --model deepseek-v4-pro --window 40000

单进程内顺序执行（同一 Engine + ConversationState）；输出 JSON。默认 dry-run。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

DEFAULT_SUITE = REPO / "eval" / "real" / "tasks.json"
DEFAULT_ROOT = REPO / "real_test" / "t1_long_session"


def load_suite(path=DEFAULT_SUITE) -> dict:
    data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return {str(t.get("id")): t for t in (data.get("tasks") or ())}


def session_overlay(*, model: str, window: int, llm: str,
                    l1_scoring: bool = False,
                    target_ratio: float = 0.0) -> dict:
    """只用于长会话：T1+pipeline 开，窗口压到可触发 checkpoint 的档。"""
    return {
        "llm": llm,
        "session_transcript_enabled": True,
        "context_pipeline_enabled": True,
        "context_pipeline_budget_tokens": 0,
        "context_pipeline_layer_caps": {},
        "model_context_windows": {str(model): int(window)},
        "fsc_l1_scoring_enabled": bool(l1_scoring),
        "auto_trim_target_ratio": float(target_ratio or 0.0),
    }


def summarize_trace(path) -> dict:
    counts = {"checkpoints": 0, "over_budget": 0, "over_target": 0,
              "supplements": 0,
              "supplement_chars": 0, "llm_calls": 0, "input_tokens": 0,
              "output_tokens": 0, "cache_read": 0}
    p = pathlib.Path(path)
    if not p.is_file():
        return counts
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        name = str(row.get("event") or "")
        if name == "session_transcript_checkpoint":
            counts["checkpoints"] += 1
        elif name == "context_over_budget":
            counts["over_budget"] += 1
        elif name == "context_over_target":
            counts["over_target"] += 1
        elif name == "fsc_supplement":
            counts["supplements"] += int(row.get("count") or 0)
            counts["supplement_chars"] += int(row.get("chars") or 0)
        elif name == "llm_call":
            counts["llm_calls"] += 1
            counts["input_tokens"] += int(row.get("input") or 0)
            counts["output_tokens"] += int(row.get("output") or 0)
            counts["cache_read"] += int(row.get("cache_read") or 0)
    return counts


def run_session(task_ids, *, root, model: str, window: int,
                timeout_note: str = "", l1_scoring: bool = False,
                target_ratio: float = 0.0) -> dict:
    from scripts.real_suite import check_files, check_pytest
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine

    root = pathlib.Path(root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    llm = f"deepseek:{model}"
    (root / "config.jsonc").write_text(
        json.dumps(session_overlay(model=model, window=window, llm=llm,
                                   l1_scoring=l1_scoring,
                                   target_ratio=target_ratio),
                   ensure_ascii=False, indent=1),
        encoding="utf-8")
    eng = Engine(workdir=root, auto_confirm=True)
    conv = ConversationState(root / ".wuxing" / "conversation.jsonl")
    suite = load_suite()
    rows = []
    for task_id in task_ids:
        task = suite.get(str(task_id))
        if task is None:
            rows.append({"id": task_id, "status": "missing"})
            continue
        t0 = time.time()
        status, error = "", ""
        try:
            res = eng.run_task(str(task.get("task") or ""), conversation=conv)
            status = str(getattr(res, "status", "") or "")
        except Exception as exc:  # 真跑失败要留证据
            status = "error"
            error = f"{type(exc).__name__}: {exc}"[:300]
        trace = summarize_trace(root / ".wuxing" / "trace.jsonl")
        checks = {"status": {"ok": status == str(
            task.get("expect_status") or "done"),
            "expect": str(task.get("expect_status") or "done"),
            "actual": status}}
        files = list(task.get("files") or ())
        if files:
            checks["files"] = check_files(root, files)
        if task.get("pytest"):
            checks["pytest"] = check_pytest(root, None, timeout=300)
        rows.append({"id": task_id, "status": status, "error": error,
                     "duration_s": round(time.time() - t0, 1),
                     "checks": checks, "trace": trace})
        print(json.dumps({"id": task_id, "status": status,
                          "checkpoints": trace["checkpoints"],
                          "over_budget": trace["over_budget"],
                          "over_target": trace["over_target"],
                          "supplements": trace["supplements"]},
                         ensure_ascii=False), flush=True)
    return {"model": model, "window": window, "note": timeout_note,
            "target_ratio": float(target_ratio or 0.0), "rows": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="t1-long-session")
    ap.add_argument("--tasks", default="stats-cli,csv-column-sum,"
                                      "json-config-merge,fix-until-green")
    ap.add_argument("--model", default="deepseek-v4-pro")
    ap.add_argument("--window", type=int, default=40000)
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--l1-scoring", action="store_true",
                    help="开启 fsc_l1_scoring_enabled（对照补充）")
    ap.add_argument("--target-ratio", type=float, default=0.0,
                    help="auto_trim_target_ratio（0=旧公式；0.9=trigger×0.9）")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)
    ids = [x.strip() for x in args.tasks.split(",") if x.strip()]
    if not args.yes:
        print(f"[t1-long] dry-run：{ids} · model={args.model} "
              f"window={args.window} · target_ratio={args.target_ratio}")
        print("[t1-long] 加 --yes 真实执行（消耗 API）")
        return 0
    report = run_session(ids, root=args.root, model=args.model,
                         window=args.window, l1_scoring=args.l1_scoring,
                         target_ratio=args.target_ratio)
    out = pathlib.Path(args.root) / f"session-{int(time.time())}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"[t1-long] 报告 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
