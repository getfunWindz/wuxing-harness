# WUXING 梅花 mark（详细母版）

> 2026-11-28 用户裁决：**单一详细母版，所有尺寸等比缩小**；不再为 ≤16px 另绘简化几何。
> 母版是壳内 logo：`wuxing-mark-a.svg`；`wuxing-mark-a-1024.png` 是该 SVG 的 1024×1024 透明渲染。

## 资产

| 文件 | 说明 |
|---|---|
| `wuxing-mark-a.svg` | A · 清影双梅 · **详细母版 / 壳内 logo** |
| `wuxing-mark-a-1024.png` | 1024×1024 透明 PNG（由 A 详细 SVG 渲染） |
| `wuxing-mark-a-small.svg` | 兼容别名；内容与 A 详细母版**逐字节一致**（不再简化） |
| `wuxing-mark-b.svg` | B · 疏枝点朱 · 备选详细母版 |
| `wuxing-mark-b-small.svg` | 兼容别名；内容与 B 详细母版逐字节一致 |
| `favicon.svg` | 详细母版 A；可直接作为站点 favicon |
| `preview-scaled.png` | 16–512 等比缩放预览（含 32px 旧/新对比） |

## 生成

```bash
python scripts/gen_logo_assets.py          # 生成全部资产
python scripts/gen_logo_assets.py --check  # 校验尺寸/母版/缩略版一致性
```

- Web：`apps/shell/web/static/assets/logo-{16,32,48,180,192,512}.png` + `logo.svg`
- iOS：`AppIcon.appiconset` 9 个尺寸
- Harmony：`app_icon.png`（1024）
- 所有 PNG 都从 1024 母版用 LANCZOS 等比缩小；`logo.svg` = 详细母版 A。
- `--check` 额外校验：1024 母版为 RGBA、`-small.svg` 与详细母版逐字节一致、`favicon.svg` 与详细母版一致。

## 边界

- **16px 细节必然模糊**：这是等比缩放的物理限制；本次裁决接受。若未来要求 16px 仍清晰，只能另做简化微缩版，需重新裁决。
- Android adaptive 矢量本身就是详细几何（枝干 + 花瓣）；iOS/Harmony 由 1024 母版生成。
- 线上站点 favicon 需把 `favicon.svg` 部署到站点根；本仓库不包含站点部署脚本。
- B 仍保留为备选；若要切 B，`gen_logo_assets.py` 的 `MASTER_SVG`/`MASTER` 需同步改为 B 的母版。
