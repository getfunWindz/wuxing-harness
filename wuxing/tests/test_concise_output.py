"""批5b：英文简洁输出约束（开关式，默认 off；2026-11-23）。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.config_schema import validate_config
from wuxing.prompt_builder import BRIEF_LINE_EN, response_suffix


def test_concise_output_default_off_and_schema():
    assert EngineConfig().concise_output_enabled is False
    assert validate_config({"concise_output_enabled": True}) == []


def test_suffix_adds_language_and_brevity_lines():
    text = response_suffix(language="en", response_language="auto",
                           response_line=True, concise=True)
    assert text.startswith("\n")
    assert "Respond in the user's language" in text
    assert BRIEF_LINE_EN in text


def test_suffix_without_brevity_when_off():
    text = response_suffix(language="en", response_language="auto",
                           response_line=True, concise=False)
    assert "Be concise" not in text


def test_suffix_brevity_without_language_line():
    text = response_suffix(language="zh", response_language="auto",
                           response_line=False, concise=True)
    assert BRIEF_LINE_EN in text
    assert "Respond in" not in text
