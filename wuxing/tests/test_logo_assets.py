"""品牌 logo 资产：详细母版等比缩放（2026-11-28 用户裁决）。

纪律：不再为 ≤16px 另绘简化几何；小尺寸只做详细母版的等比缩小。
"""
from __future__ import annotations

import pytest
from PIL import Image

from scripts import gen_logo_assets as logo

ASSETS = logo.ROOT / "assets" / "logo"


@pytest.mark.parametrize("name", ["a", "b"])
def test_small_svg_is_byte_identical_to_detailed_master(name):
    small = ASSETS / f"wuxing-mark-{name}-small.svg"
    master = ASSETS / f"wuxing-mark-{name}.svg"
    assert small.is_file(), f"缺少缩略版：{small}"
    assert small.read_bytes() == master.read_bytes(), (
        f"{small.name} 不是详细母版的等比形式（仍在用简化几何）")


def test_favicon_is_detailed_master():
    favicon = ASSETS / "favicon.svg"
    assert favicon.is_file(), "缺少详细母版 favicon"
    assert favicon.read_bytes() == (ASSETS / "wuxing-mark-a.svg").read_bytes()


def test_master_is_transparent_1024():
    with Image.open(logo.MASTER) as im:
        assert im.size == (1024, 1024)
        assert im.mode == "RGBA"
        assert im.getchannel("A").getextrema()[0] == 0


def test_logo_check_passes():
    assert logo.check() == 0
