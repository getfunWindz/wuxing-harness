"""Rust 迁移 Phase 2 切片 2：wuxing-runner 单元循环 / mock 回放差分对照守卫。"""
import os
import pathlib
import shutil
import subprocess
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _rust_skip_reason():
    if os.environ.get("WUXING_SKIP_RUST_PARITY") == "1":
        return "WUXING_SKIP_RUST_PARITY=1（公开 CI test job 跳过；Rust 由独立 job 验证）"
    if shutil.which("cargo") is None:
        return "cargo 不可用"
    return ""


def _cargo_env():
    env = dict(os.environ)
    env.setdefault("CARGO_TARGET_DIR",
                   tempfile.mkdtemp(prefix="wuxing-cargo-target-"))
    return env


@pytest.mark.skipif(bool(_rust_skip_reason()), reason=_rust_skip_reason())
def test_cargo_test_passes():
    proc = subprocess.run(
        ["cargo", "test", "--offline", "--manifest-path",
         str(ROOT / "crates" / "Cargo.toml")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=900, env=_cargo_env(), check=False)
    assert proc.returncode == 0, (
        proc.stdout[-3000:] + "\n--- stderr ---\n" + proc.stderr[-1000:])


@pytest.mark.skipif(bool(_rust_skip_reason()), reason=_rust_skip_reason())
def test_runner_parity_matches():
    from scripts.runner_parity import run_parity

    diffs = run_parity(_cargo_env()["CARGO_TARGET_DIR"])
    assert not diffs, diffs[:3]
