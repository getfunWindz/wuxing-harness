"""Rust 契约生成守卫（Phase 0；与 test_protocol_gen.py 同源）。"""
import json
import pathlib
import shutil
import subprocess
import typing


def test_rs_type_mapping():
    from scripts.gen_protocol_rs import rs_type

    assert rs_type(str) == "String"
    assert rs_type(int) == "i64"
    assert rs_type(float) == "f64"
    assert rs_type(bool) == "bool"
    assert rs_type(str | None) == "Option<String>"
    assert rs_type(list[str]) == "Vec<String>"
    assert rs_type(dict) == "serde_json::Value"
    assert rs_type(str | int | float | bool | None) == \
        "Option<serde_json::Value>"


def test_generate_rs_is_deterministic_and_current():
    from scripts.gen_protocol_rs import (
        RS_OUT,
        generate_events_schema,
        generate_rest_schema,
        generate_rs,
    )

    assert generate_rs() == generate_rs()
    assert generate_events_schema() == generate_events_schema()
    assert RS_OUT.read_text(encoding="utf-8").replace("\r\n", "\n") == \
        generate_rs()
    assert json.loads(generate_events_schema())["$defs"]
    assert json.loads(generate_rest_schema())["$defs"]


def test_rest_dto_map_is_rs_safe():
    from scripts.gen_protocol_rs import rs_type
    from wuxing.shell.web import contracts

    for dto in contracts.REST_DTOS.values():
        for name, tp in typing.get_type_hints(dto).items():
            rendered = rs_type(tp)
            assert rendered, f"{dto.__name__}.{name} 未覆盖：{tp!r}"


def test_generated_rs_contains_expected_items():
    from scripts.gen_protocol_rs import generate_rs

    out = generate_rs()
    for needle in ("pub const CONTRACT_VERSION: i64 = 1;",
                   "pub struct UnitStarted", "pub struct HealthDto",
                   "pub enum EventType", "pub struct EventEnvelope"):
        assert needle in out, needle


def test_cargo_check_passes():
    import os
    import tempfile

    import pytest

    if os.environ.get("WUXING_SKIP_RUST_PARITY") == "1":
        pytest.skip("WUXING_SKIP_RUST_PARITY=1（公开 CI test job 跳过；Rust 由独立 job 验证）")
    if shutil.which("cargo") is None:
        pytest.skip("cargo 不可用")
    root = pathlib.Path(__file__).resolve().parents[2]
    # 非 ASCII 路径下 mingw ld 无法链接依赖的 build script → target 目录用 ASCII 临时路径
    env = dict(os.environ)
    env.setdefault("CARGO_TARGET_DIR",
                   tempfile.mkdtemp(prefix="wuxing-cargo-target-"))
    proc = subprocess.run(
        ["cargo", "check", "--offline",
         "--manifest-path", str(root / "crates" / "Cargo.toml")],
        capture_output=True, text=True, timeout=600, env=env,
        check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
