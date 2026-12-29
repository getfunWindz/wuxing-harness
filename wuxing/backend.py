"""执行后端开关骨架（Rust 迁移 Phase 0；B6/B8）。

默认 `python`；`rust` 为 Phase 1+ 预留——选择时 fail-visible（不静默回退）。
"""
from __future__ import annotations

SUPPORTED_BACKENDS = ("python", "rust")


def resolve_execution_backend(cfg) -> str:
    """解析并守卫 execution_backend；未实现后端 → RuntimeError（可见）。"""
    raw = str(getattr(cfg, "execution_backend", "python")
              or "python").strip().lower()
    if raw not in SUPPORTED_BACKENDS:
        raise ValueError(
            f"execution_backend 非法：{raw!r}（支持 {SUPPORTED_BACKENDS}）")
    if raw == "rust":
        raise RuntimeError(
            "execution_backend=rust 尚未实现（Rust 迁移 Phase 1+）——"
            "当前只支持 python；本仓库不静默回退。")
    return raw
