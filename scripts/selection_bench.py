"""默认路径选择面离线对照（2026-12-05）。

在真实 run 目录上重放 T2 transcript，对比两处**默认路径**注入面的
旧行为与打分行为（不跑 LLM、不改默认）：

1. `SharedContext`：旧=插入序头部截断（保旧丢新）；新=相关度打分 + 预算。
2. `artifact_index`：旧=manifest 反转前 N；新=路径命中 + 依赖保底。

评估标签（自监督）：
- `SharedContext`：当前单元的 DAG 祖先（`unit_start.deps` 传递闭包）或
  其工具参数引用路径的产出单元，是否出现在注入文本中。
- `artifact_index`：当前单元工具参数引用到的路径，是否进入索引前 N。

输出 JSON（每面：old/new 命中率与样本数）。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re

from wuxing import relevance as R
from wuxing.artifact_index import rank_deliverables
from wuxing.shared_context import SharedContext


class _Art:
    def __init__(self, path, kind=""):
        self.path, self.kind = str(path or ""), str(kind or "")


class _Res:
    def __init__(self, unit_id, domain, status, failure_class,
                 deliverables, artifacts, logs):
        self.unit_id = unit_id
        self.domain_id = domain
        self.status = status
        self.failure_class = failure_class
        self.deliverables = list(deliverables)
        self.artifacts = [_Art(p) for p in artifacts]
        self.logs = list(logs)


class _Ws:
    def __init__(self, root, manifest):
        self.root = pathlib.Path(root)
        self._manifest = [_Art(a.get("path"), a.get("kind"))
                          for a in manifest if isinstance(a, dict)]

    def manifest(self):
        return self._manifest

    def read(self, path):
        for base in (self.root, self.root / ".wuxing" / "reports"):
            candidate = base / str(path)
            try:
                return candidate.read_text(encoding="utf-8")[:4000]
            except (OSError, UnicodeDecodeError):
                continue
        return ""


def _transcript(run_dir):
    files = sorted((pathlib.Path(run_dir) / ".wuxing" / "transcripts")
                   .glob("*.jsonl"))
    return files[0] if files else None


def _rows(run_dir):
    path = _transcript(run_dir)
    if path is None:
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _manifest(run_dir):
    path = pathlib.Path(run_dir) / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _paths_in(value, acc):
    if isinstance(value, str):
        acc |= R.paths(value)
    elif isinstance(value, dict):
        for v in value.values():
            _paths_in(v, acc)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _paths_in(v, acc)


def _units(rows):
    """按出现顺序归并 unit：goal/deps/status/artifacts/tool_paths/logs。"""
    units = []
    index = {}
    for row in rows:
        kind = str(row.get("kind") or "")
        unit_id = str(row.get("unit_id") or "")
        if kind == "unit_start" and unit_id:
            unit = {"unit_id": unit_id,
                    "domain": str(row.get("domain") or ""),
                    "goal": str(row.get("goal") or ""),
                    "deps": [str(d) for d in (row.get("deps") or ())],
                    "status": "", "failure_class": "",
                    "artifacts": [], "tool_paths": set(),
                    "write_paths": set(), "logs": []}
            units.append(unit)
            index[unit_id] = unit
            continue
        unit = index.get(unit_id)
        if unit is None:
            continue
        if kind == "unit_end":
            unit["status"] = str(row.get("status") or "")
            unit["failure_class"] = str(row.get("failure_class") or "")
            unit["artifacts"] = [str(p) for p in (row.get("artifacts") or ())]
        elif kind == "assistant":
            for call in (row.get("tool_calls") or ()):
                name = str((call or {}).get("name") or "")
                unit["logs"].append(f"[tool] {name}")
                found = set()
                _paths_in((call or {}).get("arguments") or {}, found)
                unit["tool_paths"] |= found
                if name.startswith("write"):
                    unit["write_paths"] |= found
        elif kind == "tool_result":
            unit["logs"].append(f"[tool] {row.get('tool') or ''}")
    return units


def _closure(units, unit_id):
    deps = {u["unit_id"]: u["deps"] for u in units}
    seen, queue = set(), list(deps.get(unit_id, ()))
    while queue:
        dep = queue.pop(0)
        if dep in seen:
            continue
        seen.add(dep)
        queue.extend(deps.get(dep, ()))
    return seen


_UNIT_RX = re.compile(r"\[碎片 (\S+)")


def _present_units(text):
    return set(_UNIT_RX.findall(str(text or "")))


def _producers(units):
    """写路径 → 产出单元（只认 write 工具；读路径不算产出）。"""
    out = {}
    for unit in units:
        for path in unit["write_paths"]:
            out.setdefault(str(path), set()).add(unit["unit_id"])
    return out


def artifact_arm(run_dir, *, limit):
    ws = _Ws(run_dir, _manifest(run_dir))
    producers = _producers(_units(_rows(run_dir)))
    old_hit = new_hit = samples = 0
    for unit in _units(_rows(run_dir)):
        refs = {p for p in unit["tool_paths"] if p in producers
                and unit["unit_id"] not in producers[p]}
        if not refs:
            continue
        samples += 1
        old = {p for p, _k in rank_deliverables(ws, limit=limit)}
        new = {p for p, _k in rank_deliverables(
            ws, limit=limit, scoring_enabled=True,
            query_text=unit["goal"], verify_paths=tuple(sorted(refs)))}
        old_hit += 1 if refs & old else 0
        new_hit += 1 if refs & new else 0
    return {"samples": samples, "old_hit": bool(old_hit),
            "new_hit": bool(new_hit),
            "old_rate": round(old_hit / samples, 4) if samples else 0.0,
            "new_rate": round(new_hit / samples, 4) if samples else 0.0}


def shared_arm(run_dir, *, cap):
    units = _units(_rows(run_dir))
    ws = _Ws(run_dir, _manifest(run_dir))
    producers = _producers(units)
    old = SharedContext(max_chars=cap)
    new = SharedContext(max_chars=cap, scoring_enabled=True)
    old_hit = new_hit = samples = 0
    old_cov = new_cov = total = 0
    dep_old = dep_new = dep_total = 0
    pin_total = pin_seen = 0
    chars_old = chars_new = 0
    recent_q = recent_old = recent_new = 0
    recorded, prev = set(), ""
    for unit in units:
        dep_target = _closure(units, unit["unit_id"]) & recorded
        ref_prod = ({u for p in unit["tool_paths"]
                     for u in producers.get(p, set())} & recorded)
        target = dep_target | ref_prod
        text_old = old.for_next(unit["unit_id"], query_text=unit["goal"])
        text_new = new.for_next(unit["unit_id"], query_text=unit["goal"],
                                deliverables=tuple(sorted(unit["tool_paths"])),
                                deps=tuple(unit["deps"]),
                                domain=unit["domain"],
                                referenced_paths=tuple(
                                    sorted(unit["tool_paths"])))
        seen_old = _present_units(text_old)
        seen_new = _present_units(text_new)
        if prev:
            recent_q += 1
            recent_old += 1 if prev in seen_old else 0
            recent_new += 1 if prev in seen_new else 0
        if target:
            samples += 1
            old_hit += 1 if (target & seen_old) else 0
            new_hit += 1 if (target & seen_new) else 0
            old_cov += len(target & seen_old)
            new_cov += len(target & seen_new)
            total += len(target)
        if dep_target:
            dep_total += len(dep_target)
            dep_old += len(dep_target & seen_old)
            dep_new += len(dep_target & seen_new)
        recorded_pins = dep_target | ref_prod
        if recorded_pins:
            pin_total += len(recorded_pins)
            pin_seen += len(recorded_pins & seen_new)
        chars_old += len(text_old)
        chars_new += len(text_new)
        result = _Res(unit["unit_id"], unit["domain"], unit["status"] or "ok",
                      unit["failure_class"], sorted(unit["write_paths"]),
                      unit["artifacts"], unit["logs"])
        old.record(result, unit["unit_id"], ws=ws,
                   deps=tuple(unit["deps"]), domain=unit["domain"])
        new.record(result, unit["unit_id"], ws=ws,
                   deps=tuple(unit["deps"]), domain=unit["domain"])
        recorded.add(unit["unit_id"])
        prev = unit["unit_id"]
    return {"samples": samples,
            "old_ref": bool(old_hit), "new_ref": bool(new_hit),
            "old_rate": round(old_cov / total, 4) if total else 0.0,
            "new_rate": round(new_cov / total, 4) if total else 0.0,
            "recent_q": recent_q, "recent_old": recent_old,
            "recent_new": recent_new,
            "dep_total": dep_total, "dep_old": dep_old, "dep_new": dep_new,
            "pin_total": pin_total, "pin_seen": pin_seen,
            "chars_old": chars_old, "chars_new": chars_new}


def run_all(root, *, limit_files, index_limit, cap):
    seen = {}
    for path in sorted(pathlib.Path(root).rglob("transcripts/*.jsonl")):
        if len(path.parents) >= 3:
            seen.setdefault(path.parents[2], None)
    files = list(seen)[:limit_files]
    agg = {"shared": {"samples": 0, "old": 0, "new": 0,
                      "recent_q": 0, "recent_old": 0, "recent_new": 0},
           "artifact": {"samples": 0, "old": 0, "new": 0}}
    agg["shared"].update({"dep_total": 0, "dep_old": 0, "dep_new": 0,
                          "pin_total": 0, "pin_seen": 0,
                          "chars_old": 0, "chars_new": 0})
    used = 0
    for run_dir in files:
        rows = _rows(run_dir)
        if not rows:
            continue
        used += 1
        s = shared_arm(run_dir, cap=cap)
        a = artifact_arm(run_dir, limit=index_limit)
        agg["shared"]["samples"] += s["samples"]
        agg["shared"]["old"] += round(s["old_rate"] * s["samples"])
        agg["shared"]["new"] += round(s["new_rate"] * s["samples"])
        agg["shared"]["recent_q"] += s["recent_q"]
        agg["shared"]["recent_old"] += s["recent_old"]
        agg["shared"]["recent_new"] += s["recent_new"]
        agg["shared"]["dep_total"] += s["dep_total"]
        agg["shared"]["dep_old"] += s["dep_old"]
        agg["shared"]["dep_new"] += s["dep_new"]
        agg["shared"]["pin_total"] += s["pin_total"]
        agg["shared"]["pin_seen"] += s["pin_seen"]
        agg["shared"]["chars_old"] += s["chars_old"]
        agg["shared"]["chars_new"] += s["chars_new"]
        agg["artifact"]["samples"] += a["samples"]
        agg["artifact"]["old"] += round(a["old_rate"] * a["samples"])
        agg["artifact"]["new"] += round(a["new_rate"] * a["samples"])

    def pairs(block):
        n = block["samples"]
        if not n:
            return {"samples": 0, "old_rate": 0.0, "new_rate": 0.0}
        return {"samples": n, "old_rate": round(block["old"] / n, 4),
                "new_rate": round(block["new"] / n, 4)}

    shared = pairs(agg["shared"])
    rq = agg["shared"]["recent_q"]
    shared["recent_old_rate"] = round(
        agg["shared"]["recent_old"] / rq, 4) if rq else 0.0
    shared["recent_new_rate"] = round(
        agg["shared"]["recent_new"] / rq, 4) if rq else 0.0
    dt = agg["shared"]["dep_total"]
    shared["dep_old_rate"] = round(agg["shared"]["dep_old"] / dt, 4) if dt else 0.0
    shared["dep_new_rate"] = round(agg["shared"]["dep_new"] / dt, 4) if dt else 0.0
    pt = agg["shared"]["pin_total"]
    shared["pin_rate"] = round(agg["shared"]["pin_seen"] / pt, 4) if pt else 0.0
    q = max(1, agg["shared"]["samples"])
    shared["chars_old"] = round(agg["shared"]["chars_old"] / q, 1)
    shared["chars_new"] = round(agg["shared"]["chars_new"] / q, 1)
    return {"runs": used, "shared": shared,
            "artifact": pairs(agg["artifact"])}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="real_test")
    ap.add_argument("--limit-files", type=int, default=200)
    ap.add_argument("--index-limit", type=int, default=3)
    ap.add_argument("--cap", type=int, default=2048)
    args = ap.parse_args(argv)
    out = run_all(args.root, limit_files=args.limit_files,
                  index_limit=args.index_limit, cap=args.cap)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


if __name__ == "__main__":
    main()
