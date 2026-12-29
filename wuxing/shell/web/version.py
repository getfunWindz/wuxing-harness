"""壳版本常量（单一事实来源——T6.1 收口）。

`API_VERSION` 同时决定 REST 前缀（`/api/v{n}`）与事件信封 `v` 字段；
两者若需语义独立演进，必须在此显式拆分并同步测试（test_shell_version.py）。
"""
API_VERSION = 1
API_PREFIX = f"/api/v{API_VERSION}"
SHELL_VERSION = "p1"

# Rust 迁移 Phase 0（2026-12-24）：契约版本（B3：Python SSOT → 生成 Rust/TS 类型）。
# 事件/字段增删改语义变更时必须 +1 并重新生成（gen_protocol_ts / gen_protocol_rs）。
CONTRACT_VERSION = 1
