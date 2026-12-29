"""构建 WASM 扩展 fixture（B4 宿主对照/红线测试用）。

流程：
  1. `cargo build --release --target wasm32-unknown-unknown -p <fixture>`（独立 guest workspace）
  2. `cargo run -p wuxing-ext-fixture-componentize -- <core.wasm> <out.wasm>`（core → 组件）
  3. 产物写 `crates/wuxing-ext/tests/fixtures/wasm/<name>.wasm`（提交入库；单文件 < 1 MiB）

依赖：rustup target `wasm32-unknown-unknown`；`CARGO_TARGET_DIR` 用 ASCII 临时目录（仓库路径含中文）。

用法：
  python -m scripts.build_ext_fixtures           # 构建并写产物
  python -m scripts.build_ext_fixtures --check   # 仅检查产物存在（不重建）
"""
from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
GUESTS = REPO_ROOT / "crates" / "wuxing-ext" / "tests" / "fixtures" / "guests"
OUT = REPO_ROOT / "crates" / "wuxing-ext" / "tests" / "fixtures" / "wasm"

# fixture 名 → (cargo package, crate lib 名)
FIXTURES: dict[str, tuple[str, str]] = {
    "demo": ("wuxing-ext-fixture-demo", "wuxing_ext_fixture_demo"),
    "policy": ("wuxing-ext-fixture-policy", "wuxing_ext_fixture_policy"),
    "hang": ("wuxing-ext-fixture-hang", "wuxing_ext_fixture_hang"),
    "badregister": ("wuxing-ext-fixture-badregister", "wuxing_ext_fixture_badregister"),
    "badversion": ("wuxing-ext-fixture-badversion", "wuxing_ext_fixture_badversion"),
    "envguest": ("wuxing-ext-fixture-envguest", "wuxing_ext_fixture_envguest"),
}


def _ascii_target_dir() -> str:
    env = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if env and env.isascii():
        return env
    return tempfile.mkdtemp(prefix="wuxing-ext-fixtures-target-")


def _run(cmd: list[str], env: dict[str, str]) -> None:
    proc = subprocess.run(cmd, cwd=str(GUESTS), env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"[fixtures] 失败：{' '.join(cmd)}")


def build() -> int:
    env = dict(os.environ)
    target_dir = _ascii_target_dir()
    env["CARGO_TARGET_DIR"] = target_dir
    OUT.mkdir(parents=True, exist_ok=True)

    pkgs = sorted({pkg for pkg, _ in FIXTURES.values()})
    cmd = ["cargo", "build", "--release", "--target", "wasm32-unknown-unknown"]
    for pkg in pkgs:
        cmd += ["-p", pkg]
    _run(cmd, env)

    for name, (_pkg, lib) in sorted(FIXTURES.items()):
        core = (pathlib.Path(target_dir) / "wasm32-unknown-unknown" / "release"
                / f"{lib}.wasm")
        if not core.is_file():
            raise SystemExit(f"[fixtures] 缺少 core wasm：{core}")
        out = OUT / f"{name}.wasm"
        _run(
            ["cargo", "run", "--quiet", "-p", "wuxing-ext-fixture-componentize", "--",
             str(core), str(out)],
            env,
        )
        print(f"[fixtures] {name}: {out.stat().st_size} bytes")
    return 0


def check() -> int:
    missing = []
    for name in sorted(FIXTURES):
        path = OUT / f"{name}.wasm"
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(name)
        else:
            print(f"[fixtures] {name}: {path.stat().st_size} bytes")
    if missing:
        print(f"[fixtures] 缺失：{', '.join(missing)}（运行 python -m scripts.build_ext_fixtures）")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建 WASM 扩展 fixture")
    ap.add_argument("--check", action="store_true", help="仅检查产物存在")
    args = ap.parse_args(argv)
    if args.check:
        return check()
    return build()


if __name__ == "__main__":
    sys.exit(main())
