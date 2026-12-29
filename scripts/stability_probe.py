"""Phase 0 稳定性探针 CLI。

用法：python scripts/stability_probe.py [--runs 20] [--seed 42]
输出：JSON（stdout）。
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# Windows 控制台默认 GBK：探针输出必须 UTF-8（否则中文乱码）。
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

from wuxing.stability_probe import probe_assignments

TASKS = [
    "实现登录接口并编写测试",
    "验证登录功能是否通过",
    "制定季度报告的分析方案",
    "从用户体验角度验收登录流程",
    "修复缓存过期判断并补充回归测试",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    out = probe_assignments(TASKS, runs=args.runs, seed=args.seed)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
