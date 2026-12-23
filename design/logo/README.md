# 豹子头 mark（EasyPilot logo）

用户的多平台网名是「豹子头 | 零充」，品牌 mark 用豹子头形象。

## 当前版本（用户提供）

源图：`H:\Openpilot\example\pic\easypilot_logo.png`（1536×1536 RGB，白底圆形徽章，
侧脸豹头 + EasyPilot 字样）。

`prep_user_logo.py` 做三步：按阈值 200 找徽章 bbox → 圆外白底转透明（软边）→ 导出方形 PNG。

- `mark-512.png` / `mark-128.png` — 当前使用（圆形、透明角）
- `prep_user_logo.py` — 预处理脚本（`--src` / `--threshold`）

应用内位置：`openpilot/selfdrive/assets/images/epl_mark.png`（由 `mark-512.png` 拷贝），
在 `settings.py` 侧栏顶部绘制 84×84，见 `tools/patches/0004-settings-logo.patch`。
设计稿 `design/preview/index.html` 侧栏 `.mark` 用 `mark-128.png`。

注意：openpilot-1.0 的 `.gitattributes` 默认 `*.png filter=lfs`，补丁 0004 里给
`epl_mark.png` 单独加了 `-filter -diff -merge -text`，否则补丁里只会是 LFS pointer。

## 早期自绘版（备用）

- `epl-mark.svg` — 64 网格几何版（深色圆角底 + 青绿渐变描边 + 白色豹头）
- `preview.html` + `shoot.py` — 多尺寸预览（256/96/48/26/16）→ `shots/mark.png`
- `export.py` — SVG 导出 PNG（先导出会覆盖 mark-512/128）
- `SPEC.md` — 尺寸/配色/构图规格书
