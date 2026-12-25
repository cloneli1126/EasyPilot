"""GlassPanel —— 毛玻璃面板。

设计约束（见 docs/02-UI设计体系.md）：

- **不做真高斯模糊**。行车页要稳定 55fps，车机 CPU 跑两级降采样 blur 会掉帧。
  这里用"看起来像玻璃"的四层叠加代替：柔和投影 / 半透明填充 / 顶部高光 / 细描边。
- 颜色、圆角、间距一律取 epl_theme 的常量，禁止硬编码。
- 面板只负责画底，内容由调用方在 `content_rect()` 给出的区域内自己画。

1.0 绑定注意：API 是 snake_case（draw_rectangle_rounded / draw_rectangle_rounded_lines_ex）。

用法：

    draw_glass_panel(rect)                       # 标准卡片
    draw_glass_panel(rect, strong=True)           # 浮层（Sheet / Toast）
    inner = content_rect(rect, padding=SPACING_LG)
"""

from __future__ import annotations

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl

from openpilot.selfdrive.ui.epl_theme import (
  GLASS_FILL,
  GLASS_FILL_STRONG,
  GLASS_HIGHLIGHT,
  GLASS_SHEET,
  GLASS_STROKE,
  RADIUS_LG,
  SPACING_LG,
)

SHADOW_OFFSET_Y = 6
SHADOW_SPREAD = 2
SHADOW_COLOR = rl.Color(0, 0, 0, 70)
TRACK_COLOR = rl.Color(255, 255, 255, 18)


def roundness_for(rect: rl.Rectangle, radius: float) -> float:
  """raylib 的圆角参数是"半径 / 短边的一半"，钳到 [0, 1]。"""
  short = min(rect.width, rect.height)
  if short <= 0:
    return 0.0
  return max(0.0, min(1.0, (2.0 * radius) / short))


def content_rect(rect: rl.Rectangle, padding: float = SPACING_LG) -> rl.Rectangle:
  """面板内部的可用区域（扣掉 padding）。宽高不会变负。"""
  return rl.Rectangle(
    rect.x + padding,
    rect.y + padding,
    max(0.0, rect.width - 2.0 * padding),
    max(0.0, rect.height - 2.0 * padding),
  )


def draw_glass_panel(rect: rl.Rectangle, radius: float = RADIUS_LG, *, strong: bool = False,
                     sheet: bool = False, shadow: bool = True) -> None:
  """画一块玻璃底板。

  strong=True  用于浮在内容之上的卡片（更高不透明度，保证可读性）
  sheet=True   用于底部抽屉（接近不透明，避免透视后方内容）
  shadow=False 用于紧贴屏幕边缘的面板（投影会被裁掉，白画）
  """
  if rect.width <= 0 or rect.height <= 0:
    return

  roundness = roundness_for(rect, radius)

  if shadow:
    shadow_rect = rl.Rectangle(
      rect.x - SHADOW_SPREAD, rect.y + SHADOW_OFFSET_Y - SHADOW_SPREAD,
      rect.width + 2 * SHADOW_SPREAD, rect.height + 2 * SHADOW_SPREAD,
    )
    rl.draw_rectangle_rounded(shadow_rect, roundness_for(shadow_rect, radius + SHADOW_SPREAD), 12, SHADOW_COLOR)

  fill = GLASS_SHEET if sheet else (GLASS_FILL_STRONG if strong else GLASS_FILL)
  rl.draw_rectangle_rounded(rect, roundness, 16, fill)

  # 顶部高光：内缩 1px 的上缘描边，模拟玻璃表面反光
  hl = rl.Rectangle(rect.x + 1, rect.y + 1, rect.width - 2, rect.height - 2)
  rl.draw_rectangle_rounded_lines_ex(hl, roundness, 16, 1.0, GLASS_HIGHLIGHT)

  # 外描边：勾勒边界，让半透明底在深色背景上也能看出轮廓
  rl.draw_rectangle_rounded_lines_ex(rect, roundness, 16, 1.0, GLASS_STROKE)


def draw_glass_panel_with_padding(rect: rl.Rectangle, padding: float = SPACING_LG, **kwargs) -> rl.Rectangle:
  """画板并返回内容区，省得调用方算两遍。"""
  draw_glass_panel(rect, **kwargs)
  return content_rect(rect, padding)
