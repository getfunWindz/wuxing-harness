"""速度基线（2026-11-20 用户解冻）：真实 LLM A/B 测 time-to-done。

对照：`session_transcript_enabled=False` vs `True`（closure/verify 门槛同步 off，
先隔离 T1 收益）。每个任务独立工作区；同任务同模型；每臂 N 次，交替顺序。

用法（默认 dry-run；--yes 才真实调用）：
  python -m scripts.speed_baseline --tasks greet-cli,stats-cli --repeats 1 --yes
  python -m scripts.speed_baseline --repeats 3 --yes

输出：real_test/speed_baseline/<ts>/{runs/<task>/<arm>-r<n>/result.json,
summary.json, report.md}
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import pathlib
import shutil
import statistics
import sys
import tempfile
import time

from wuxing.config import EngineConfig
from wuxing.config_loader import load_config
from wuxing.config_schema import FIELD_SPECS
from wuxing.conversation import ConversationState
from wuxing.engine import Engine

REPO = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_SUITE = REPO / "eval" / "real" / "tasks.json"
DEFAULT_ROOT = REPO / "real_test" / "speed_baseline"
ARMS = ("off", "on")
ARM_SETS = {"prompt3": ("zh", "en", "concise")}


def arms_for(experiment: str) -> tuple:
    return ARM_SETS.get(experiment, ARMS)


def load_tasks(path) -> list:
    data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return [t for t in (data.get("tasks") or [])
            if isinstance(t, dict) and t.get("kind") == "cli"]


def base_config() -> EngineConfig:
    """全局配置（真实 provider/model）+ 字段白名单。"""
    probe = pathlib.Path(tempfile.mkdtemp(prefix="wuxing-speed-cfg-"))
    data = load_config(probe)
    valid = {f.name for f in FIELD_SPECS}
    return EngineConfig(**{k: v for k, v in data.items() if k in valid})


def arm_config(base: EngineConfig, arm: str,
               experiment: str = "t1") -> EngineConfig:
    on = arm == "on"
    if experiment == "prompt3":
        # 批5b（2026-11-23）：zh / en / en+简洁；唯一变量 = 语言 + 简洁开关。
        fixed = dataclasses.replace(
            base, session_transcript_enabled=False,
            speed_tier="normal", auto_tier=False,
            closure_enabled=False, verify_acceptance_enabled=False)
        if arm == "zh":
            return dataclasses.replace(fixed, prompt_language="zh")
        if arm == "en":
            return dataclasses.replace(
                fixed, prompt_language="en", response_language="auto")
        if arm == "concise":
            return dataclasses.replace(
                fixed, prompt_language="en", response_language="auto",
                concise_output_enabled=True)
        raise ValueError(f"unknown prompt3 arm: {arm}")
    if experiment == "scheduling":
        return dataclasses.replace(
            base, session_transcript_enabled=False,
            continuous_scheduling_enabled=on,
            closure_enabled=False, verify_acceptance_enabled=False)
    if experiment == "prompt":
        # 批5 H2（2026-11-23）：唯一变量 = 内置注入语言；两臂 pin normal 档位。
        return dataclasses.replace(
            base, session_transcript_enabled=False,
            speed_tier="normal", auto_tier=False,
            prompt_language=("en" if on else "zh"),
            response_language="auto",
            closure_enabled=False, verify_acceptance_enabled=False)
    if experiment == "tier":
        # 批4 F4（2026-11-22）：基线 normal；处理臂 fast + auto_tier（默认目标）。
        return dataclasses.replace(
            base, session_transcript_enabled=False,
            speed_tier=("fast" if on else "normal"),
            auto_tier=on,
            closure_enabled=False, verify_acceptance_enabled=False)
    return dataclasses.replace(
        base, session_transcript_enabled=on,
        closure_enabled=False, verify_acceptance_enabled=False)


def _read_trace(wd: pathlib.Path) -> list:
    path = wd / ".wuxing" / "trace.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def cjk_ratio(text: str) -> float:
    """CJK 字符 / 非空白字符（0-1）。"""
    chars = [c for c in str(text or "") if not c.isspace()]
    if not chars:
        return 0.0
    cjk = sum(1 for c in chars if "一" <= c <= "鿿")
    return round(cjk / len(chars), 3)


def plan_cjk(wd, units=None) -> float:
    """计划产物 CJK 比例（CLI 任务下单元 reply 常为空——pilot 发现）。

    优先读 plan 单元的 deliverables（模型可能写到 `plans/`、`plan/`、
    `plans.md` 等任意路径）；再回退常见文件名。
    """
    root = pathlib.Path(wd)
    candidates = []
    for unit in (units or []):
        if str(getattr(unit, "domain_id", "")) != "plan":
            continue
        for rel in (getattr(unit, "deliverables", None) or []):
            candidates.append(root / str(rel))
    candidates += [root / "plan.md", root / "plans.md"]
    for sub in ("plans", "plan"):
        if (root / sub).is_dir():
            candidates += sorted((root / sub).glob("*.md"))
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if text.strip():
            return cjk_ratio(text)
    return 0.0


def reply_stats(units) -> dict:
    """最后一个非空单元回复的语言指标 + 契约/失败计数（批5）。"""
    replies = [str(getattr(u, "reply", "") or "") for u in (units or [])]
    last = next((r for r in reversed(replies) if r.strip()), "")
    return {
        "reply_chars": len(last),
        "reply_cjk": cjk_ratio(last),
        "contract_fails": sum(
            1 for u in (units or [])
            if str(getattr(u, "failure_class", "")) == "contract"
            or "contract" in str(getattr(u, "error", "") or "").lower()),
        "unit_failures": sum(1 for u in (units or [])
                             if str(getattr(u, "status", "")) != "ok"),
    }


def tier_from_trace(rows: list) -> dict:
    """读取 trace 中最后一次 shape_tier（批4 档位证据）。"""
    info = {"tier": "", "effective": "", "escalated": False,
            "would_be_max": False}
    for row in rows:
        if row.get("event") != "shape_tier":
            continue
        signals = row.get("signals") or {}
        info = {"tier": str(row.get("tier") or ""),
                "effective": str(row.get("effective") or ""),
                "escalated": bool(row.get("escalated")),
                "would_be_max": bool(signals.get("would_be_max"))}
    return info


def trace_stats(rows: list) -> dict:
    """从 trace 提取阶段/单元耗时（不含 pytest 检查）。"""
    if not rows:
        return {}
    ts = [float(r.get("ts") or 0) for r in rows if r.get("ts")]
    first_ts, last_ts = (min(ts), max(ts)) if ts else (0.0, 0.0)
    starts: dict = {}
    ends: dict = {}
    waves: list = []
    for row in rows:
        event = row.get("event")
        unit_id = str(row.get("unit_id") or "")
        stamp = float(row.get("ts") or 0)
        if event == "unit_started" and unit_id:
            starts.setdefault(unit_id, stamp)
        elif event == "unit_done" and unit_id:
            ends[unit_id] = stamp
        elif event == "schedule_wave":
            waves.append({"wave": int(row.get("wave") or 0),
                          "ready": int(row.get("ready") or 0),
                          "limit": int(row.get("limit") or 0)})
    durations = {uid: round(ends[uid] - start, 2)
                 for uid, start in starts.items() if uid in ends}
    unit_domain = {str(r.get("unit_id") or ""): str(r.get("domain") or "")
                   for r in rows if r.get("event") == "unit_started"}
    phase: dict = {}
    for uid, start in starts.items():
        if uid not in ends:
            continue
        domain = unit_domain.get(uid) or "unknown"
        lo, hi = phase.get(domain, (start, ends[uid]))
        phase[domain] = (min(lo, start), max(hi, ends[uid]))
    phase_s = {k: round(v[1] - v[0], 2) for k, v in phase.items()}
    return {
        "trace_total_s": round(last_ts - first_ts, 2) if ts else 0.0,
        "shape_s": round(min(starts.values()) - first_ts, 2) if starts else 0.0,
        "phase_s": phase_s,
        "unit_s": durations,
        "longest_unit_s": max(durations.values()) if durations else 0.0,
        "max_ready": max((w["ready"] for w in waves), default=0),
        "waves": (max((w["wave"] for w in waves), default=-1) + 1),
    }


def _pct(values: list, p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = max(1, min(len(ordered), round(p * len(ordered) + 0.5)))
    return round(ordered[rank - 1], 2)


def _check_run(t: dict, wd: pathlib.Path) -> dict:
    from scripts.real_suite import _declared_tests, check_files, check_pytest
    checks = {"files": check_files(wd, t.get("files") or [])}
    if t.get("pytest"):
        declared = _declared_tests(t.get("files") or [])
        checks["pytest"] = check_pytest(wd, declared or None)
    return checks


def load_shape_fragments(shape_root, task_id: str):
    """从参考 run 的 task_state.json 读取 fragments（固定形状回放）。"""
    fallback = None
    for arm in ("off", "on"):
        for rep in (1, 2, 3, 4, 5):
            path = (pathlib.Path(shape_root) / "runs" / task_id
                    / f"{arm}-r{rep}" / "task_state.json")
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            fragments = data.get("fragments") or []
            if not fragments:
                continue
            # 条件域（如 user）在 replay 时未注册；优先选全活跃域的形状
            domains = {str(f.get("domain") or "") for f in fragments}
            if domains <= {"plan", "execute", "verify"}:
                return fragments
            fallback = fallback or fragments
    return fallback


def run_once(*, task: dict, arm: str, rep: int, base: EngineConfig,
             out_dir: pathlib.Path, timeout_s: float,
             fixed_fragments=None, experiment: str = "t1") -> dict:
    task_id = str(task.get("id") or "task")
    wd = out_dir / "runs" / task_id / f"{arm}-r{rep}"
    shutil.rmtree(wd, ignore_errors=True)
    wd.mkdir(parents=True, exist_ok=True)
    cfg = arm_config(base, arm, experiment)
    conversation = ConversationState(wd / ".wuxing" / "speed-conv.jsonl")
    result = {"task_id": task_id, "arm": arm, "rep": rep,
              "workspace": str(wd), "ts": dt.datetime.now(
                  dt.timezone.utc).isoformat()}
    try:
        engine = Engine(workdir=wd, cfg=cfg, auto_confirm=True)
        if fixed_fragments:
            engine._fixed_fragments = list(fixed_fragments)
        started = time.perf_counter()
        res = engine.run_task(str(task.get("task") or ""),
                              conversation=conversation)
        wall = time.perf_counter() - started
        metrics = getattr(res, "metrics", None) or {}
        usage = metrics.get("usage") or {}
        cost = metrics.get("cost") or {}
        status = str(getattr(res, "status", "") or "")
        checks = _check_run(task, wd)
        ok = (status == str(task.get("expect_status") or "done")
              and all(c.get("ok") for c in checks.values()))
        trace_rows = _read_trace(wd)
        units = list(getattr(res, "units", None) or [])
        result.update(reply_stats(units))
        result["plan_cjk"] = plan_cjk(wd, units)
        result.update({
            "status": status,
            "ok": bool(ok),
            "wall_s": round(wall, 2),
            "calls": int(metrics.get("llm_calls") or 0),
            "input": int(usage.get("input") or 0),
            "output": int(usage.get("output") or 0),
            "cache_read": int(usage.get("cache_read") or 0),
            "cache_ratio": cost.get("cache_read_ratio"),
            "cost": cost.get("estimate"),
            "artifacts": len(getattr(res, "artifacts", None) or []),
            "units": len(units),
            "unit_domains": [str(getattr(u, "domain_id", "")) for u in units],
            "verify_fail_units": sum(
                1 for u in (getattr(res, "units", None) or [])
                if getattr(u, "verdict_fail", False)),
            "checks": checks,
            "tier": tier_from_trace(trace_rows),
            "trace": trace_stats(trace_rows),
            "t1_messages": (len(engine._transcript_t1.messages())
                            if getattr(engine, "_transcript_t1", None) else 0),
        })
    except Exception as exc:  # 单次失败不阻断矩阵（记录可见）
        result.update({"status": "error", "ok": False,
                       "error": f"{type(exc).__name__}: {exc}"})
    target = wd / "result.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return result


def _aggregate(rows: list, key: str) -> dict:
    values = [float(r.get(key) or 0) for r in rows]
    return {"n": len(values), "median": round(statistics.median(values), 2)
            if values else 0.0, "mean": round(statistics.fmean(values), 2)
            if values else 0.0, "p95": _pct(values, 0.95)}


def summarize(rows: list, tasks: list, experiment: str = "t1",
              arms=None) -> dict:
    arms = tuple(arms or arms_for(experiment))
    out = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(),
           "experiment": experiment, "arm_order": list(arms),
           "tasks": [t["id"] for t in tasks], "arms": {}}
    for arm in arms:
        subset = [r for r in rows if r["arm"] == arm]
        done = [r for r in subset if r.get("status") == "done"]
        passed = [r for r in subset if r.get("ok")]
        out["arms"][arm] = {
            "runs": len(subset),
            "done": len(done),
            "ok": len(passed),
            "wall_s": _aggregate(subset, "wall_s"),
            "calls": _aggregate(subset, "calls"),
            "input": _aggregate(subset, "input"),
            "output": _aggregate(subset, "output"),
            "cache_ratio": _aggregate(
                [r for r in subset if r.get("cache_ratio") is not None],
                "cache_ratio"),
            "cost": _aggregate(
                [r for r in subset if r.get("cost") is not None], "cost"),
            "longest_unit_s": _aggregate(
                [{"v": (r.get("trace") or {}).get("longest_unit_s", 0)}
                 for r in subset], "v"),
            "phase_s": {},
        }
        phases = {}
        for row in subset:
            for name, value in ((row.get("trace") or {}).get("phase_s")
                                or {}).items():
                phases.setdefault(name, []).append(float(value))
        out["arms"][arm]["phase_s"] = {
            name: {"median": round(statistics.median(vals), 2),
                   "mean": round(statistics.fmean(vals), 2)}
            for name, vals in sorted(phases.items())}
        effective: dict = {}
        decided: dict = {}
        for row in subset:
            tier = row.get("tier") or {}
            name = str(tier.get("effective") or "missing")
            effective[name] = effective.get(name, 0) + 1
            pick = str(tier.get("tier") or "missing")
            decided[pick] = decided.get(pick, 0) + 1
        replies = [r for r in subset if r.get("reply_cjk") is not None]
        out["arms"][arm]["reply"] = {
            "n": len(replies),
            "cjk_median": round(statistics.median(
                [float(r["reply_cjk"]) for r in replies]), 3) if replies else 0.0,
            "cjk_ok": sum(1 for r in replies
                          if float(r["reply_cjk"]) >= 0.2),
            "plan_cjk_median": round(statistics.median(
                [float(r.get("plan_cjk") or 0) for r in subset]), 3)
            if subset else 0.0,
            "plan_cjk_ok": sum(1 for r in subset
                               if float(r.get("plan_cjk") or 0) >= 0.2),
            "contract_fails": sum(int(r.get("contract_fails") or 0)
                                  for r in subset),
            "unit_failures": sum(int(r.get("unit_failures") or 0)
                                 for r in subset),
        }
        out["arms"][arm]["tier"] = {
            "decided": dict(sorted(decided.items())),
            "effective": dict(sorted(effective.items())),
            "escalated": sum(1 for row in subset
                             if (row.get("tier") or {}).get("escalated")),
            "would_be_max": sum(
                1 for row in subset
                if (row.get("tier") or {}).get("would_be_max")),
        }
    out["rows"] = rows
    return out


def _delta(off: float, on: float) -> str:
    if not off:
        return "—"
    return f"{(on - off) / off * 100:+.1f}%"


def render_report(summary: dict, *, model: str, repeats: int,
                  suite: str, experiment: str = "t1",
                  arms=None) -> str:
    if experiment == "prompt3":
        return render_prompt3_report(summary, model=model, repeats=repeats,
                                     suite=suite)
    arms_data = summary["arms"]
    off, on = arms_data.get("off", {}), arms_data.get("on", {})
    labels = {"t1": ("off", "on"),
              "scheduling": ("wave", "continuous"),
              "tier": ("normal", "fast"),
              "prompt": ("zh", "en")}.get(experiment, ("off", "on"))
    label_off, label_on = labels
    header = (f"> 生成：{summary['generated']} · 模型：`{model}` · "
              f"任务集：`{suite}` · 每臂重复：{repeats}")
    compare = f"> 对照：{label_off} vs {label_on}（实验 {experiment}）。"
    done_line = (f"| done | {off.get('done', 0)}/{off.get('runs', 0)} | "
                 f"{on.get('done', 0)}/{on.get('runs', 0)} | — |")
    ok_line = (f"| 机械通过 | {off.get('ok', 0)}/{off.get('runs', 0)} | "
               f"{on.get('ok', 0)}/{on.get('runs', 0)} | — |")
    lines = [
        "# WUXING 速度基线（time-to-done）",
        "",
        header,
        compare,
        "",
        "## 总体",
        "",
        f"| 指标 | {label_off} | {label_on} | 变化 |",
        "|---|---|---|---|",
    ]
    for key, label in (("wall_s", "wall p50 (s)"), ("calls", "调用 p50"),
                       ("input", "输入 tokens p50"),
                       ("output", "输出 tokens p50"),
                       ("cache_ratio", "缓存命中 p50"),
                       ("cost", "成本 p50 (元)")):
        a = (off.get(key) or {}).get("median", 0)
        b = (on.get(key) or {}).get("median", 0)
        lines.append(f"| {label} | {a} | {b} | {_delta(a, b)} |")
    lines += [
        done_line,
        ok_line,
        "",
        "## 档位（shape_tier）",
        "",
        f"| 项 | {label_off} | {label_on} |",
        "|---|---|---|",
    ]
    if experiment == "prompt":
        lines += ["", "## 回复语言 / 契约", "",
                  f"| 项 | {label_off} | {label_on} |", "|---|---|---|"]
        for key, label in (("plan_cjk_median", "计划 CJK 中位数"),
                           ("plan_cjk_ok", "计划 CJK≥0.2 run 数"),
                           ("cjk_median", "回复 CJK 中位数"),
                           ("cjk_ok", "回复 CJK≥0.2 run 数"),
                           ("contract_fails", "契约失败单元"),
                           ("unit_failures", "非 ok 单元")):
            a = (off.get("reply") or {}).get(key, "—")
            b = (on.get("reply") or {}).get(key, "—")
            lines.append(f"| {label} | {a} | {b} |")
    for key, label in (("decided", "tier 决策分布"),
                       ("effective", "effective 分布"),
                       ("escalated", "升级次数"),
                       ("would_be_max", "would_be_max")):
        a = (off.get("tier") or {}).get(key, {})
        b = (on.get("tier") or {}).get(key, {})
        if isinstance(a, dict):
            a = ", ".join(f"{k}:{v}" for k, v in a.items()) or "—"
            b = ", ".join(f"{k}:{v}" for k, v in (b or {}).items()) or "—"
        lines.append(f"| {label} | {a} | {b} |")
    lines += [
        "",
        "## 分阶段耗时（中位数，秒）",
        "",
        f"| 阶段 | {label_off} | {label_on} |",
        "|---|---|---|",
    ]
    for phase in sorted(set(off.get("phase_s", {}))
                        | set(on.get("phase_s", {}))):
        a = off.get("phase_s", {}).get(phase, {}).get("median", 0)
        b = on.get("phase_s", {}).get(phase, {}).get("median", 0)
        lines.append(f"| {phase} | {a} | {b} |")
    lines += ["", "## 分任务 wall p50（秒）", "",
              f"| 任务 | {label_off} | {label_on} | 变化 |",
              "|---|---|---|---|"]
    by_task: dict = {}
    for row in summary["rows"]:
        by_task.setdefault(row["task_id"], {}).setdefault(
            row["arm"], []).append(float(row.get("wall_s") or 0))
    for task_id in summary["tasks"]:
        arms_data = by_task.get(task_id, {})
        a = round(statistics.median(arms_data.get("off", [0])), 2)
        b = round(statistics.median(arms_data.get("on", [0])), 2)
        lines.append(f"| {task_id} | {a} | {b} | {_delta(a, b)} |")
    lines += ["", "## 说明", "",
              "- wall 为 `run_task` 实测；pytest 机械检查在 wall 之后执行，不计入。",
              "- `cache_ratio` 取任务级 `cost.cache_read_ratio`；跨 run 的 provider 缓存独立。",
              "- 同一任务独立工作区；T1 on 仅额外启用主 transcript/TaskHeader/Manifest。",
              "- 单次异常记为 `error`，不剔除；分任务表用中位数。",
              ("- prompt 实验：唯一变量为 `prompt_language`（zh/en）；两臂 pin normal 档位；"
               "`reply_cjk` 取最后一个非空单元回复。")]
    return "\n".join(lines) + "\n"


def render_prompt3_report(summary: dict, *, model: str, repeats: int,
                          suite: str) -> str:
    """批5b：三臂（zh/en/concise）专用报告。"""
    order = [a for a in summary.get("arm_order", [])
             if a in summary.get("arms", {})]
    labels = {"zh": "中文 zh", "en": "英文 en", "concise": "英文 + 简洁"}
    data = summary["arms"]

    def num(arm: str, key: str) -> float:
        return float((data.get(arm) or {}).get(key, {}).get("median", 0) or 0)

    def delta(base: float, other: float) -> str:
        return "—" if not base else f"{(other - base) / base * 100:+.1f}%"

    head = " | ".join(labels.get(a, a) for a in order)
    lines = [
        "# WUXING 批5b：英文简洁输出 3 臂 A/B", "",
        (f"> 生成：{summary['generated']} · 模型：`{model}` · "
         f"任务集：`{suite}` · 每臂重复：{repeats}"),
        "> 对照：中文 zh / 英文 en / 英文+简洁 concise（固定形状、T1 off、normal 档位）。",
        "", "## 总体", "",
        f"| 指标 | {head} | concise vs en |", "|---|---|---|---|",
    ]
    for key, label in (("wall_s", "wall p50 (s)"), ("calls", "调用 p50"),
                       ("input", "输入 tokens p50"),
                       ("output", "输出 tokens p50"),
                       ("cache_ratio", "缓存命中 p50"),
                       ("cost", "成本 p50 (元)")):
        cells = " | ".join(str(num(a, key)) for a in order)
        lines.append(f"| {label} | {cells} | "
                     f"{delta(num('en', key), num('concise', key))} |")
    for key, label in (("done", "done"), ("ok", "机械通过")):
        cells = " | ".join(
            f"{int((data.get(a) or {}).get(key, 0))}/"
            f"{int((data.get(a) or {}).get('runs', 0))}" for a in order)
        lines.append(f"| {label} | {cells} | — |")
    lines += ["", "## 语言 / 契约", "",
              f"| 项 | {head} |", "|---|---|---|"]
    for key, label in (("plan_cjk_median", "计划 CJK 中位数"),
                       ("plan_cjk_ok", "计划 CJK≥0.2 run 数"),
                       ("contract_fails", "契约失败单元"),
                       ("unit_failures", "非 ok 单元")):
        cells = " | ".join(
            str((data.get(a) or {}).get("reply", {}).get(key, "—"))
            for a in order)
        lines.append(f"| {label} | {cells} |")
    lines += ["", "## 分任务 wall p50（秒）", "",
              f"| 任务 | {head} |", "|---|---|---|---|"]
    by_task: dict = {}
    for row in summary.get("rows", []):
        by_task.setdefault(row["task_id"], {}).setdefault(
            row["arm"], []).append(float(row.get("wall_s") or 0))
    for task_id in summary["tasks"]:
        vals = by_task.get(task_id, {})
        cells = " | ".join(
            str(round(statistics.median(vals.get(a, [0])), 2)) for a in order)
        lines.append(f"| {task_id} | {cells} |")
    lines += ["", "## 说明", "",
              "- 三臂唯一变量：`prompt_language`（zh/en）与 `concise_output_enabled`。",
              "- `plan_cjk` 取 plan 单元 deliverables 的计划产物；`reply_cjk` 在 CLI 任务下常为空。",
              "- wall 为 `run_task` 实测；pytest 不计入。单次异常记 `error`，不剔除。"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(prog="speed-baseline",
                                 description="真实 LLM 速度基线 A/B")
    ap.add_argument("--suite", default=str(DEFAULT_SUITE))
    ap.add_argument("--tasks", default="all",
                    help="逗号分隔任务 id；all=全部 cli 任务")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default=None)
    ap.add_argument("--yes", action="store_true", help="确认真实调用（消耗 API）")
    ap.add_argument("--resume", action="store_true", help="跳过已有 result.json")
    ap.add_argument("--fixed-shape", action="store_true",
                    help="两臂均关闭真实形状化（固定机械 DAG，隔离 T1）")
    ap.add_argument("--shape-from", default=None,
                    help="固定形状回放：从该基线目录的 task_state.json 读取 fragments")
    ap.add_argument("--experiment",
                    choices=("t1", "scheduling", "tier", "prompt", "prompt3"),
                    default="t1",
                    help="t1=主 transcript；scheduling=连续调度；tier=档位；"
                         "prompt=zh/en；prompt3=zh/en/简洁")
    ap.add_argument("--timeout", type=float, default=0.0,
                    help="预留；当前不中断单任务")
    args = ap.parse_args()
    arms = arms_for(args.experiment)

    tasks = load_tasks(args.suite)
    if args.tasks and args.tasks != "all":
        wanted = {x.strip() for x in args.tasks.split(",") if x.strip()}
        tasks = [t for t in tasks if str(t.get("id")) in wanted]
        missing = wanted - {str(t.get("id")) for t in tasks}
        if missing:
            print(f"[speed] 未找到任务：{sorted(missing)}", file=sys.stderr)
            return 2
    if not tasks:
        print("[speed] 没有可运行的 cli 任务", file=sys.stderr)
        return 2
    if not args.yes:
        print(f"[speed] dry-run：{len(tasks)} 任务 × {len(arms)} 臂 × "
              f"{args.repeats} 次 = {len(tasks) * len(arms) * args.repeats} 次真实调用")
        for task in tasks:
            print(f"  - {task['id']}: {str(task.get('task'))[:80]}")
        print("加 --yes 执行（消耗 API）。")
        return 0

    base = base_config()
    if args.fixed_shape:
        base = dataclasses.replace(base, use_real_shape=False)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_dir = pathlib.Path(args.out) if args.out else DEFAULT_ROOT / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "config.json").write_text(json.dumps(
        {"model": str(base.llm), "repeats": args.repeats,
         "tasks": [t["id"] for t in tasks], "suite": str(args.suite),
         "arms": list(arms), "experiment": args.experiment,
         "arm_config": {arm: {
             key: getattr(arm_config(base, arm, args.experiment), key, None)
             for key in ("speed_tier", "auto_tier", "max_loop_rounds",
                         "max_unit_budget", "task_reply_enabled",
                         "unit_summary_enabled", "prompt_language",
                         "response_language", "concise_output_enabled")}
             for arm in arms}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    fixed_map = {}
    if args.shape_from:
        for task in tasks:
            fixed_map[str(task["id"])] = load_shape_fragments(
                args.shape_from, str(task["id"]))
    rows: list = []
    total = len(tasks) * len(arms) * args.repeats
    index = 0
    for task in tasks:
        for rep in range(1, args.repeats + 1):
            order = arms if rep % 2 == 1 else tuple(reversed(arms))
            for arm in order:
                index += 1
                target = (out_dir / "runs" / str(task["id"])
                          / f"{arm}-r{rep}" / "result.json")
                if args.resume and target.is_file():
                    row = json.loads(target.read_text(encoding="utf-8"))
                    print(f"[speed] {index}/{total} {task['id']} {arm} r{rep} "
                          f"（resume，wall={row.get('wall_s')}s）", flush=True)
                else:
                    print(f"[speed] {index}/{total} {task['id']} {arm} r{rep} ...",
                          flush=True)
                    row = run_once(task=task, arm=arm, rep=rep, base=base,
                                   out_dir=out_dir, timeout_s=args.timeout,
                                   fixed_fragments=fixed_map.get(str(task["id"])),
                                   experiment=args.experiment)
                    print(f"[speed]   → status={row.get('status')} "
                          f"ok={row.get('ok')} wall={row.get('wall_s')}s "
                          f"calls={row.get('calls')} "
                          f"cache={row.get('cache_ratio')}", flush=True)
                rows.append(row)
                (out_dir / "rows.json").write_text(json.dumps(
                    rows, ensure_ascii=False, indent=2), encoding="utf-8")
    # 分块 resume：汇总目录下全部 result.json（不只本进程 rows）
    all_rows = []
    for path in sorted((out_dir / "runs").glob("*/*/result.json")):
        try:
            all_rows.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    present = {str(r.get("task_id")) for r in all_rows}
    tasks_present = [t for t in load_tasks(args.suite)
                     if str(t.get("id")) in present]
    summary = summarize(all_rows, tasks_present, args.experiment, arms=arms)
    (out_dir / "rows.json").write_text(
        json.dumps(all_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(
        render_report(summary, model=str(base.llm), repeats=args.repeats,
                      suite=str(args.suite),
                      experiment=args.experiment, arms=arms),
        encoding="utf-8")
    print(f"[speed] 完成：{len(all_rows)} runs → {out_dir}")
    print(f"[speed] 报告：{out_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
