from wuxing.config import EngineConfig
from wuxing.config_schema import validate_config


def test_arbiter_defaults_off():
    cfg = EngineConfig()
    assert cfg.arbiter_enabled is False
    assert cfg.arbiter_shadow is True
    assert cfg.arbiter_model == "jev-1.14.0"
    assert cfg.arbiter_choice_points == ("segment",)
    assert cfg.arbiter_merge_high == 0.7
    assert cfg.arbiter_merge_low == 0.3
    assert cfg.arbiter_journal is True
    assert cfg.arbiter_api_key_env == "TYPESAFE_API_KEY"


def test_arbiter_config_validates_types():
    assert validate_config({"arbiter_enabled": True,
                            "arbiter_merge_high": 0.75}) == []
    assert validate_config({"arbiter_merge_high": "high"})
    assert validate_config({"arbiter_choice_points": "segment"})
