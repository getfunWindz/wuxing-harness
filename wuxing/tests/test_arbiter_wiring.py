from types import SimpleNamespace

from wuxing.engine_shape import EngineShapeMixin


class _Shape(EngineShapeMixin):
    def __init__(self, **overrides):
        base = {"arbiter_enabled": True, "arbiter_shadow": True,
                "arbiter_choice_points": ("segment",),
                "arbiter_journal": False, "arbiter_merge_high": 0.7,
                "arbiter_merge_low": 0.3,
                "arbiter_api_key_env": "TYPESAFE_API_KEY",
                "arbiter_base_url": "https://api.typesafe.ai/v1",
                "arbiter_model": "jev-1.14.0",
                "arbiter_timeout_ms": 3000}
        base.update(overrides)
        self.cfg = SimpleNamespace(**base)
        self.state_root = None
        self.trace = None


def test_disabled_returns_none():
    shape = _Shape(arbiter_enabled=False)
    assert shape._cut_hook() is None


def test_wrong_choice_point_returns_none():
    shape = _Shape(arbiter_choice_points=())
    assert shape._cut_hook() is None


def test_missing_key_returns_none(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert _Shape()._cut_hook() is None


def test_enabled_with_key_builds_hook(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    hook = _Shape()._cut_hook()
    assert callable(hook)
