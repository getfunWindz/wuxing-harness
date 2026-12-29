"""Rust 迁移 Phase 0：execution_backend 开关骨架 + 契约常量。"""
from __future__ import annotations


def test_contract_constant_and_algorithm_version():
    import golden_ratio
    from wuxing.shell.web import version

    assert int(version.CONTRACT_VERSION) == 1
    assert isinstance(golden_ratio.__version__, str) and golden_ratio.__version__


def test_execution_backend_config_default_and_schema():
    from wuxing.config import EngineConfig
    from wuxing.config_schema import FIELD_SPECS

    assert EngineConfig().execution_backend == "python"
    spec = {s.name: s for s in FIELD_SPECS}["execution_backend"]
    assert spec.default == "python"
    assert set(spec.enum) == {"python", "rust"}


def test_engine_python_backend_ok_rust_fail_visible(tmp_path):
    import pytest

    from wuxing.config import EngineConfig
    from wuxing.engine import Engine

    eng = Engine(cfg=EngineConfig(llm="mock"), workdir=tmp_path)
    assert eng is not None
    with pytest.raises(RuntimeError, match="尚未实现"):
        Engine(cfg=EngineConfig(llm="mock", execution_backend="rust"),
               workdir=tmp_path)
    with pytest.raises(ValueError):
        from wuxing.backend import resolve_execution_backend
        resolve_execution_backend(EngineConfig(llm="mock",
                                               execution_backend="bogus"))
