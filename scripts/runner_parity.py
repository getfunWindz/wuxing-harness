"""Rust 迁移 Phase 2 切片 2：Runner 单元循环 / mock 回放差分对照（Python ↔ Rust）。

用法：
  python -m scripts.runner_parity            # 两个夹具对拍（不一致 → 退出码 1）
  python -m scripts.runner_parity --verbose

对照字段（ADR §6 全字段；Phase 3 切片 1 起 9 字段）：
  status / goal_verified / units / artifacts / event_types / llm_calls /
  t1_dag_hashes / t1_frozen_hashes / t1_prefix_sha
Python 侧 = `scripts.replay_harness.run_fixture`（真实引擎 + mock LLM）；
Rust 侧 = `wuxing-runner` 二进制（`crates/wuxing-runner`，mock LLM，离线）。
真 provider 不联网。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "e2e" / "replay" / "fixtures"
SUBSET_KEYS = [
    "status", "goal_verified", "units", "artifacts", "event_types", "llm_calls",
    "t1_dag_hashes", "t1_frozen_hashes", "t1_prefix_sha",
]


def _ascii_target_dir() -> str:
    env = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if env and env.isascii():
        return env
    return tempfile.mkdtemp(prefix="wuxing-runner-parity-target-")


def _cargo_env(target_dir: str) -> dict:
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = target_dir
    return env


def _build_bin(target_dir: str) -> pathlib.Path:
    proc = subprocess.run(
        ["cargo", "build", "--offline", "--manifest-path",
         str(REPO_ROOT / "crates" / "Cargo.toml"),
         "-p", "wuxing-runner", "--bin", "wuxing-runner"],
        cwd=str(REPO_ROOT), env=_cargo_env(target_dir), capture_output=True,
        text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            "cargo build 失败：\n" + proc.stdout[-2000:] + proc.stderr[-2000:])
    name = "wuxing-runner.exe" if os.name == "nt" else "wuxing-runner"
    return pathlib.Path(target_dir) / "debug" / name


def _subset(summary: dict) -> dict:
    return {k: summary.get(k) for k in SUBSET_KEYS}


def run_parity(target_dir: str | None = None) -> list:
    """逐夹具对拍；返回差异列表（空 = 一致）。"""
    from scripts.replay_harness import run_fixture as py_run_fixture

    target_dir = target_dir or _ascii_target_dir()
    binary = _build_bin(target_dir)
    files = sorted(FIXTURES_DIR.glob("*.json"))
    proc = subprocess.run(
        [str(binary), *[str(p) for p in files]],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300, check=False)
    rows = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows[row.get("id")] = row
    diffs = []
    for p in files:
        fixture = json.loads(p.read_text(encoding="utf-8"))
        fid = fixture.get("id")
        row = rows.get(fid)
        if row is None:
            diffs.append({
                "id": fid, "error": "Rust runner 无输出",
                "stderr": proc.stderr[-500:],
            })
            continue
        rs = row.get("got") or {}
        if not row.get("ok"):
            diffs.append({
                "id": fid, "error": "Rust expected 子集不一致",
                "diff": row.get("diff"),
            })
        py = _subset(py_run_fixture(fixture))
        if py != rs:
            keys = [k for k in SUBSET_KEYS if py.get(k) != rs.get(k)]
            diffs.append({
                "id": fid, "error": "Python ↔ Rust 不一致", "keys": keys,
                "expected_py": py, "got_rs": rs,
            })
    return diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    diffs = run_parity()
    total = len(sorted(FIXTURES_DIR.glob("*.json")))
    if diffs:
        print(f"[runner_parity] 不一致 {len(diffs)}/{total}")
        for d in diffs[: (10 if not args.verbose else len(diffs))]:
            print(json.dumps(d, ensure_ascii=False)[:1600])
        return 1
    print(f"[runner_parity] OK：{total} 个夹具一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
