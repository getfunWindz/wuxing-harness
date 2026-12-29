"""Rust 迁移 Phase 0：对照回放夹具基线运行器（Python 引擎侧）。

夹具：`e2e/replay/fixtures/*.json`（id / task_text / config / expected）。
用法：
  python -m scripts.replay_harness              # 校验（与 expected 对比；漂移 → 1）
  python -m scripts.replay_harness --record     # 重录 expected
  python -m scripts.replay_harness --fixture calc-html
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "e2e" / "replay" / "fixtures"

DEFAULT_CONFIG = {
    "llm": "mock",
    "use_real_shape": False,
    "max_loop_rounds": 1,
    "max_unit_budget": 1,
    "session_transcript_enabled": True,
    "confirm_auto": True,
    "skill_evolution_enabled": False,
}


def _norm_path(path) -> str:
    text = str(path or "").replace("\\", "/")
    return text.rsplit("/", 1)[-1]


def _prefix_sha(t1) -> str:
    """T1 稳定前缀指纹（排除 DAG 快照消息——含编排时间；DAG 另以 dag_hash 计）。"""
    if t1 is None:
        return ""
    contents = [str(m.get("content", "")) for m in t1.stable_prefix()
                if not m.get("_dag")]
    return hashlib.sha256("\n---\n".join(contents).encode("utf-8")).hexdigest()[:16]


def run_fixture(fixture: dict) -> dict:
    """在临时工作区用 mock LLM 跑一遍任务 → 归一化摘要（不含时间/临时路径）。"""
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    cfg_kw = dict(DEFAULT_CONFIG)
    cfg_kw.update(fixture.get("config") or {})
    llm_calls: list = []

    class Rec(MockLlmProvider):
        def chat(self, messages, tools=None):
            llm_calls.append(1)
            return super().chat(messages, tools)

    with tempfile.TemporaryDirectory(prefix="wuxing-replay-") as td:
        root = pathlib.Path(td)
        eng = Engine(cfg=EngineConfig(**cfg_kw), workdir=root,
                     llm=Rec(), auto_confirm=True)
        conv = ConversationState(root / ".wuxing" / "conversation-replay.jsonl")
        ev: list = []
        res = eng.run_task(fixture["task_text"], conversation=conv,
                           on_event=lambda e: ev.append(type(e).__name__))
        t1 = getattr(eng, "_transcript_t1", None)
        return {
            "status": str(res.status),
            "goal_verified": bool(getattr(res, "goal_verified", False)),
            "units": [[u.unit_id, u.domain_id, u.status] for u in res.units],
            "artifacts": sorted(_norm_path(a.path) for a in res.artifacts),
            "event_types": list(ev),
            "llm_calls": len(llm_calls),
            "t1_dag_hashes": [str(r.get("dag_hash")) for r in
                              (t1.dag_snapshots() if t1 else [])],
            "t1_frozen_hashes": [str(r.get("hash")) for r in
                                 (t1.frozen_chunks() if t1 else [])],
            "t1_prefix_sha": _prefix_sha(t1),
        }


def diff_summary(expected: dict, got: dict) -> dict:
    """字段级差异（空 dict = 一致）。"""
    diff = {}
    for key in sorted(set(expected) | set(got)):
        if expected.get(key) != got.get(key):
            diff[key] = {"expected": expected.get(key), "got": got.get(key)}
    return diff


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--fixture", default="")
    args = ap.parse_args(argv)
    files = sorted(FIXTURES_DIR.glob("*.json"))
    if args.fixture:
        files = [p for p in files if p.stem == args.fixture]
    if not files:
        print("[replay] 无夹具")
        return 1
    rc = 0
    for p in files:
        data = json.loads(p.read_text(encoding="utf-8"))
        got = run_fixture(data)
        if args.record:
            data["expected"] = got
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
            print(f"[replay] 已录 {p.name}: status={got['status']} "
                  f"units={len(got['units'])} llm_calls={got['llm_calls']}")
            continue
        diff = diff_summary(data.get("expected") or {}, got)
        if diff:
            rc = 1
            print(f"[replay] 漂移 {p.name}: "
                  f"{json.dumps(diff, ensure_ascii=False)[:500]}")
        else:
            print(f"[replay] 一致 {p.name}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
