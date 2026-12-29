"""本地 CI 门禁（与 .github/workflows/ci.yml 同口径）——串行，任一失败即非零退出。

用法：python -m scripts.ci_check
提交前可选执行；远端 CI（GitHub Actions）为同一命令集。
Node 侧门禁（apps/shell）：node_modules 存在时执行 `npm run check`，否则跳过提示。

每次运行把各检查输出 tee 到 `real_test/logs/<prefix>-<ts>.log`（gitignored，保留 20 份），
供 `python -m scripts.workflow_check --record-baseline` 解析基线。
"""
import datetime
import pathlib
import shutil
import subprocess
import sys

if hasattr(sys.stdout, "reconfigure"):  # Windows 控制台编码防御（UTF-8 输出）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
LOG_DIR = REPO_ROOT / "real_test" / "logs"
LOG_KEEP = 20

CHECKS = [
    ("引擎测试", [sys.executable, "-m", "pytest", "wuxing/tests/", "-q"],
     "engine"),
    ("算法层回归", [sys.executable, "-m", "pytest", "golden_ratio/tests/", "-q"],
     "algo"),
    ("静态检查", [sys.executable, "-m", "ruff", "check",
                  "wuxing", "golden_ratio", "scripts", "e2e",
                  "--ignore", "BLE001,S110,B017"], "ruff"),
    ("协议对拍", [sys.executable, "-m", "scripts.gen_protocol_ts", "--check"],
     "protocol"),
    ("协议对拍(Rust)", [sys.executable, "-m", "scripts.gen_protocol_rs", "--check"],
     "protocol_rs"),
    ("工作流校验", [sys.executable, "-m", "scripts.workflow_check"],
     "workflow"),
]


def _timestamp() -> str:
    return datetime.datetime.now(tz=datetime.timezone.utc).strftime(
        "%Y%m%d-%H%M%S"
    )


def _prune_logs(log_dir: pathlib.Path, prefix: str, keep: int = LOG_KEEP) -> int:
    """保留最近 keep 份 <prefix>-*.log；返回删除数。"""
    files = sorted(log_dir.glob(f"{prefix}-*.log"))
    removed = 0
    for path in files[:-keep] if len(files) > keep else []:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass  # 清理不是生命线（同 CU10 纪律）
    return removed


def _run_logged(
    cmd: list[str],
    log_path: pathlib.Path,
    *,
    cwd: pathlib.Path | None = None,
) -> int:
    """运行命令并把 stdout/stderr 同时写到控制台与日志。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", errors="replace") as handle:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            handle.write(line)
        return proc.wait()


def main() -> int:
    stamp = _timestamp()
    failed = []
    for name, cmd, log_prefix in CHECKS:
        print(f"[ci] {name} ...", flush=True)
        log_path = LOG_DIR / f"{log_prefix}-{stamp}.log"
        try:
            code = _run_logged(cmd, log_path)
        except OSError as exc:
            print(f"[ci] 日志写入失败：{exc}（基线记录将不可用）", flush=True)
            code = subprocess.run(cmd, check=False).returncode
        _prune_logs(LOG_DIR, log_prefix)
        if code != 0:
            failed.append(name)

    shell_dir = REPO_ROOT / "apps" / "shell"
    npm = shutil.which("npm")
    if npm and (shell_dir / "node_modules").is_dir():
        print("[ci] 前端门禁（apps/shell）...", flush=True)
        log_path = LOG_DIR / f"frontend-{stamp}.log"
        try:
            code = _run_logged(
                [npm, "run", "check"], log_path, cwd=shell_dir
            )
        except OSError as exc:
            print(f"[ci] 日志写入失败：{exc}（基线记录将不可用）", flush=True)
            code = subprocess.run(
                [npm, "run", "check"], cwd=shell_dir, check=False
            ).returncode
        _prune_logs(LOG_DIR, "frontend")
        if code != 0:
            failed.append("前端门禁")
    else:
        print("[ci] 跳过前端门禁（apps/shell/node_modules 未安装）")

    if failed:
        print(f"[ci] 失败：{failed}")
        return 1
    print("[ci] 全部通过（引擎 + 算法 + ruff + 协议 + 前端）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
