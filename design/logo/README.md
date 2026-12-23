# 豹子头 mark（EasyPilot logo）

用户的多平台网名是「豹子头 | 零充」，品牌 mark 用豹子头形象。

- `epl-mark.svg` — 源文件（64 网格：深色圆角底 + 青绿渐变描边 + 白色豹头，
  短三角耳 / 杏仁眼带高光 / 宽鼻 / 额头和脸颊豹斑）
- `preview.html` + `shoot.py` — 多尺寸预览（256/96/48/26/16）→ `shots/mark.png`
- `export.py` — 导出 PNG（`mark-512.png` / `mark-128.png`）

```bash
python design/logo/shoot.py               # 预览截图
python design/logo/export.py --size 512   # 导出 512 PNG（应用内用这份）
```

配色（取自 design tokens）：底 `#0C1116`，描边渐变 `#4DA3FF → #3DDC97`，
毛色 `#FFFFFF → #D6DEE8`。

应用内位置：`openpilot/selfdrive/assets/images/epl_mark.png`，
在 `settings.py` 侧栏顶部绘制（84×84），见 `tools/patches/0004-settings-logo.patch`。
设计稿 `design/preview/index.html` 侧栏 `.mark` 用 `mark-128.png`。
