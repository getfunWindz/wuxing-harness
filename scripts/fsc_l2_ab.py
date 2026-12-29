"""FSC-L2 机制/成本 A/B（合成场景；预注册见 docs/WUXING_L2_AB_预注册_2026-11-15.md）。

用法：python scripts/fsc_l2_ab.py --k 5
输出：JSON（stdout，UTF-8）。
"""
import argparse
import copy
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

from wuxing.config import EngineConfig
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.provenance import task_hash
from wuxing.registry import DomainRegistry
from wuxing.session_pool import SessionPool
from wuxing.workspace import Workspace

TASK_FP = task_hash("task")
PROFILE_EXEC = {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0}
PROFILE_VERIFY = {"plan": 0.0, "execute": 0.0, "verify": 1.0, "user": 0.0}


class Trace:
    def __init__(self):
        self.rows = []

    def log(self, event, unit_id, domain="", **fields):
        self.rows.append({"event": event, "unit_id": unit_id,
                          "domain": domain, **fields})


class Runner:
    emit_event = None

    def __init__(self, seen):
        self.seen = seen
        self._messages = [{"role": "assistant", "content": "fake result"}]

    def run_unit(self, unit_id, domain_id, params, **kwargs):
        self.seen[unit_id] = {
            "params": dict(params),
            "continue_from": copy.deepcopy(kwargs.get("continue_from")),
        }
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def _pool_with_source(domain, key, profile, messages, task_fp, reuse=0):
    pool = SessionPool(retention_rounds=0)
    pool.retain(key, domain, messages, unit_id="U-source",
                current_round=1, task_fp=task_fp,
                profile=profile, deliverables=("code",))
    if reuse:
        pool._sessions[key].reuse = int(reuse)
    return pool


def _setup(scenario, arm):
    cfg = EngineConfig(fsc_connected_enabled=(arm == "on"),
                       max_parallel_units=1, fsc_retention_rounds=0,
                       use_real_shape=False)
    source_key = None
    source_msgs = None
    if scenario == "digest_cross_domain":
        key = ("verify", frozenset({"docs"}))
        source_msgs = [{"role": "user", "content": "verification history"}]
        pool = _pool_with_source("verify", key, (0.0, 0.0, 1.0, 0.0),
                                 source_msgs, task_fp=TASK_FP)
        source_key = key
        frags = [{"fragment_id": "F-1", "domain": "execute", "deps": [],
                  "text": "更新 docs/a.md", "deliverables": ["code"],
                  "domain_profile": dict(PROFILE_VERIFY)}]
    elif scenario == "prefix_same_domain":
        key = ("execute", frozenset({"docs"}))
        source_msgs = [{"role": "user", "content": "prefix history"}]
        pool = _pool_with_source("execute", key, (0.0, 1.0, 0.0, 0.0),
                                 source_msgs, task_fp=TASK_FP, reuse=99)
        source_key = key
        frags = [{"fragment_id": "F-1", "domain": "execute", "deps": [],
                  "text": "更新 docs/a.md", "deliverables": ["code"],
                  "domain_profile": dict(PROFILE_EXEC)}]
    elif scenario == "prefix_stale_denied":
        key = ("execute", frozenset({"docs", "shared"}))
        source_msgs = [{"role": "user", "content": "stale history"}]
        pool = _pool_with_source("execute", key, (0.0, 1.0, 0.0, 0.0),
                                 source_msgs, task_fp="old-task")
        source_key = key
        frags = [{"fragment_id": "F-1", "domain": "execute", "deps": [],
                  "text": "更新 docs/a.md", "deliverables": ["code"],
                  "domain_profile": dict(PROFILE_EXEC)}]
    elif scenario == "same_wave_siblings":
        pool = SessionPool(retention_rounds=0)
        frags = [
            {"fragment_id": "F-1", "domain": "execute", "deps": [],
             "text": "更新 docs/a.md", "deliverables": ["code"],
             "domain_profile": dict(PROFILE_EXEC)},
            {"fragment_id": "F-2", "domain": "execute", "deps": [],
             "text": "更新 backend/src/a.py", "deliverables": ["code"],
             "domain_profile": dict(PROFILE_EXEC)},
        ]
    elif scenario == "l1_precedence":
        key = ("execute", frozenset({"docs"}))
        source_msgs = [{"role": "user", "content": "l1 history"}]
        pool = _pool_with_source("execute", key, (0.0, 1.0, 0.0, 0.0),
                                 source_msgs, task_fp=TASK_FP)
        source_key = key
        frags = [{"fragment_id": "F-1", "domain": "execute", "deps": [],
                  "text": "更新 docs/a.md", "deliverables": ["code"],
                  "domain_profile": dict(PROFILE_EXEC)}]
    else:
        raise ValueError(scenario)
    return cfg, pool, frags, source_key, source_msgs


def _run_once(scenario, arm):
    cfg, pool, frags, source_key, source_msgs = _setup(scenario, arm)
    before = copy.deepcopy(source_msgs)
    seen = {}
    o = Orchestrator(cfg, DomainRegistry(cfg),
                     Workspace(pathlib.Path(tempfile.mkdtemp())), None, [],
                     session_pool=pool)
    o._make_runner = lambda: Runner(seen)
    o.trace = Trace()
    o.run(frags, "task")
    rows = o.trace.rows
    l1_hits = sum(1 for r in rows
                  if r["event"] == "fsc_l1_lookup" and r.get("hit"))
    l2_digest = sum(1 for r in rows if r["event"] == "fsc_l2_digest")
    l2_prefix = sum(1 for r in rows if r["event"] == "fsc_l2_prefix")
    digest_chars = sum(int(r.get("chars") or 0) for r in rows
                       if r["event"] == "fsc_l2_digest")
    prefix_units = {r["unit_id"] for r in rows if r["event"] == "fsc_l2_prefix"}
    prefix_chars = sum(
        len(str(m.get("content") or ""))
        for uid, rec in seen.items() if uid in prefix_units
        for m in (rec.get("continue_from") or []))
    mutated = False
    if source_key is not None and source_msgs is not None:
        cur = pool._sessions.get(source_key)
        mutated = bool(cur is not None and cur.messages != before)
    sig = tuple(sorted((r["event"], str(r.get("unit_id")),
                        str(r.get("source") or ""))
                       for r in rows if str(r["event"]).startswith("fsc_l2_")))
    return {
        "l1_hits": l1_hits,
        "l2_digest": l2_digest,
        "l2_prefix": l2_prefix,
        "injected_chars": digest_chars + prefix_chars,
        "success": sum(1 for rec in seen.values() if rec),
        "units": len(seen),
        "source_mutated": mutated,
        "signature": sig,
    }


def _aggregate(scenario, arm, k):
    runs = [_run_once(scenario, arm) for _ in range(k)]
    sigs = {r["signature"] for r in runs}
    return {
        "runs": k,
        "l1_hits": sum(r["l1_hits"] for r in runs),
        "l2_digest": sum(r["l2_digest"] for r in runs),
        "l2_prefix": sum(r["l2_prefix"] for r in runs),
        "injected_chars": sum(r["injected_chars"] for r in runs),
        "success": sum(r["success"] for r in runs),
        "units": sum(r["units"] for r in runs),
        "source_mutated": any(r["source_mutated"] for r in runs),
        "stability": len(sigs),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=5)
    args = ap.parse_args()
    k = max(1, int(args.k))
    scenarios = ["digest_cross_domain", "prefix_same_domain",
                 "prefix_stale_denied", "same_wave_siblings", "l1_precedence"]
    out = {"k": k, "arms": {}}
    for arm in ("off", "on"):
        out["arms"][arm] = {s: _aggregate(s, arm, k) for s in scenarios}
    on = out["arms"]["on"]
    off = out["arms"]["off"]
    checks = {
        "off_zero_l2": all(off[s]["l2_digest"] == 0 and off[s]["l2_prefix"] == 0
                           for s in scenarios),
        "digest_cross_domain": on["digest_cross_domain"]["l2_digest"] >= k,
        "prefix_same_domain": on["prefix_same_domain"]["l2_prefix"] >= k,
        "stale_digest_only": (on["prefix_stale_denied"]["l2_digest"] >= k
                              and on["prefix_stale_denied"]["l2_prefix"] == 0),
        "same_wave_isolated": (on["same_wave_siblings"]["l2_digest"] == 0
                               and on["same_wave_siblings"]["l2_prefix"] == 0),
        "l1_precedence": (on["l1_precedence"]["l1_hits"] >= k
                          and on["l1_precedence"]["l2_prefix"] == 0),
        "source_readonly": not (on["digest_cross_domain"]["source_mutated"]
                                or on["prefix_stale_denied"]["source_mutated"]),
        "stable": all(on[s]["stability"] <= 1 for s in scenarios),
    }
    out["checks"] = checks
    out["pass"] = all(checks.values())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
