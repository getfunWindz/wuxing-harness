"""重录 mock eval 基线（与 `wuxing/tests/conftest.py` 相同的隔离环境）。

背景：`test_eval_regression` 在 pytest 中运行，autouse 夹具会隔离真实用户配置
（`~/.wuxing/config.jsonc`）。直接用 `python -m wuxing.evaluate` 生成基线会
带入用户的 `brain_enabled` / `use_real_shape` 等设置，导致基线与测试环境不一致。

用法：
    python -m scripts.record_eval_baseline [--n 5] [--out eval/baseline.json]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _isolate_user_state(root: pathlib.Path) -> None:
    """镜像 conftest 的用户态隔离（配置/凭据/技能状态/扩展）。"""
    import wuxing.config_contract as cc
    import wuxing.config_loader as cl
    import wuxing.credentials as creds
    import wuxing.extensions as ext
    import wuxing.skill_state as st

    cl._global_config_dir = lambda: root
    cc.user_config_path = lambda: root / "config.jsonc"
    creds.credentials_path = lambda: root / "credentials.json"
    st.state_path = lambda: root / "state" / "skills" / "disabled.json"
    st.pinned_path = lambda: root / "state" / "skills" / "pinned.json"
    st.legacy_state_path = lambda: root / "skills-disabled.json"
    st.legacy_pinned_path = lambda: root / "skills-pinned.json"
    ext.user_extensions_dir = lambda: root / "extensions"

    from wuxing.engine import Engine
    Engine._skill_evolution_hook = lambda self, *_a, **_k: None


def main() -> None:
    ap = argparse.ArgumentParser(prog="record-eval-baseline")
    ap.add_argument("--n", type=int, default=5, help="取评测集前 N 条（默认 5）")
    ap.add_argument("--out", default=str(REPO / "eval" / "baseline.json"))
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="wuxing-eval-isolated-") as tmp:
        _isolate_user_state(pathlib.Path(tmp))
        from wuxing.eval_set import load_eval_tasks
        from wuxing.evaluate import run_eval

        report = run_eval(load_eval_tasks()[:args.n])
    out = {"version": "v1", "llm": "mock", "real_shape": False,
           "items": report}
    pathlib.Path(args.out).write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    print(json.dumps(report["metrics"], ensure_ascii=False))


if __name__ == "__main__":
    main()
