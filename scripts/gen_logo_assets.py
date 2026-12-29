"""生成 WUXING 梅花 logo 多尺寸资产（详细母版，等比缩放）。

单一母版：`assets/logo/wuxing-mark-a.svg`（壳内详细 logo）。
`wuxing-mark-a-1024.png` 是该 SVG 的 1024×1024 透明渲染；脚本只做等比缩小，
不重绘、不做 ≤16px 的简化几何（2026-11-28 用户裁决）。

用法：
  python scripts/gen_logo_assets.py          # 生成全部资产
  python scripts/gen_logo_assets.py --check  # 校验尺寸/存在性/详细母版一致性
"""
from __future__ import annotations

import argparse
import pathlib
import shutil

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOGO_DIR = ROOT / "assets" / "logo"
MASTER = LOGO_DIR / "wuxing-mark-a-1024.png"
MASTER_SVG = LOGO_DIR / "wuxing-mark-a.svg"
FAVICON = LOGO_DIR / "favicon.svg"
# 小尺寸兼容文件名：内容与详细母版逐字节一致（不再另绘简化几何）
SMALL_SVGS = (
    (LOGO_DIR / "wuxing-mark-a-small.svg", LOGO_DIR / "wuxing-mark-a.svg"),
    (LOGO_DIR / "wuxing-mark-b-small.svg", LOGO_DIR / "wuxing-mark-b.svg"),
)
WEB = ROOT / "apps" / "shell" / "web" / "static" / "assets"
IOS = ROOT / "apps" / "mobile" / "ios" / "WuxingShell" / "Resources" / \
    "Assets.xcassets" / "AppIcon.appiconset"
HARMONY = ROOT / "apps" / "mobile" / "harmony" / "AppScope" / "resources" / "base" / "media" / "app_icon.png"
PAPER = (244, 241, 234)
WEB_SIZES = (16, 32, 48, 180, 192, 512)


def _opaque(img: Image.Image) -> Image.Image:
    base = Image.new("RGBA", img.size, PAPER + (255,))
    base.alpha_composite(img.convert("RGBA"))
    return base


def _resize(img: Image.Image, px: int) -> Image.Image:
    return img.resize((px, px), Image.Resampling.LANCZOS)


def generate() -> None:
    if not MASTER.is_file():
        raise SystemExit(f"母版不存在：{MASTER}")
    master = Image.open(MASTER).convert("RGBA")
    WEB.mkdir(parents=True, exist_ok=True)
    for px in WEB_SIZES:
        _resize(master, px).save(WEB / f"logo-{px}.png", "PNG")
    shutil.copyfile(MASTER_SVG, WEB / "logo.svg")
    shutil.copyfile(MASTER_SVG, FAVICON)
    for small, detailed in SMALL_SVGS:
        shutil.copyfile(detailed, small)
    opaque = _opaque(master)
    for icon in sorted(IOS.glob("icon-*.png")):
        with Image.open(icon) as old:
            px = old.size[0]
        _resize(opaque, px).save(icon, "PNG")
    HARMONY.parent.mkdir(parents=True, exist_ok=True)
    _resize(opaque, 1024).save(HARMONY, "PNG")


def check() -> int:
    bad = []
    for px in WEB_SIZES:
        p = WEB / f"logo-{px}.png"
        if not p.is_file():
            bad.append(str(p))
            continue
        with Image.open(p) as im:
            if im.size != (px, px):
                bad.append(f"{p} size={im.size}")
    if not (WEB / "logo.svg").is_file():
        bad.append(str(WEB / "logo.svg"))
    if not MASTER.is_file():
        bad.append(str(MASTER))
    else:
        with Image.open(MASTER) as im:
            if im.size != (1024, 1024) or im.mode != "RGBA":
                bad.append(f"{MASTER} size/mode={im.size}/{im.mode}")
    for small, detailed in SMALL_SVGS:
        if not small.is_file():
            bad.append(str(small))
        elif small.read_bytes() != detailed.read_bytes():
            bad.append(f"{small} 不是详细母版（找到简化缩略几何）")
    if not FAVICON.is_file():
        bad.append(str(FAVICON))
    elif FAVICON.read_bytes() != MASTER_SVG.read_bytes():
        bad.append(f"{FAVICON} 不是详细母版")
    if not HARMONY.is_file():
        bad.append(str(HARMONY))
    for icon in IOS.glob("icon-*.png"):
        if icon.stat().st_size == 0:
            bad.append(str(icon))
    if bad:
        print("FAIL\n" + "\n".join(bad))
        return 1
    print(f"OK · web {len(WEB_SIZES)} sizes · ios {len(list(IOS.glob('icon-*.png')))} icons · harmony 1024")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.check:
        raise SystemExit(check())
    generate()
    raise SystemExit(check())


if __name__ == "__main__":
    main()
