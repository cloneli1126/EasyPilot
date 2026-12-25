"""EasyPilot 主题常量。**自动生成，别手改。**

来源：design/tokens/design_tokens.json (v0.1.0, dark-glass)
重新生成：python tools/gen_theme.py

字号已按实机宽度放大 2×（tokens 按 1080 逻辑宽设计，实机 2160）。
"""

from __future__ import annotations

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl


BG_BASE = rl.Color(11, 13, 16, 255)
BG_SCRIM = rl.Color(0, 0, 0, 115)
GLASS_FILL = rl.Color(18, 20, 24, 140)
GLASS_FILL_STRONG = rl.Color(18, 20, 24, 184)
GLASS_SHEET = rl.Color(16, 18, 22, 245)
GLASS_STROKE = rl.Color(255, 255, 255, 31)
GLASS_HIGHLIGHT = rl.Color(255, 255, 255, 15)
TEXT_PRIMARY = rl.Color(242, 244, 247, 255)
TEXT_SECONDARY = rl.Color(242, 244, 247, 184)
TEXT_TERTIARY = rl.Color(242, 244, 247, 122)
TEXT_INVERSE = rl.Color(11, 13, 16, 255)
ACCENT_INFO = rl.Color(77, 163, 255, 255)
ACCENT_SUCCESS = rl.Color(61, 220, 151, 255)
ACCENT_WARNING = rl.Color(255, 176, 32, 255)
ACCENT_DANGER = rl.Color(255, 90, 95, 255)
ACCENT_NAV = rl.Color(139, 124, 255, 255)
STATE_DISABLED = rl.Color(242, 244, 247, 82)
STATE_OVERLAY_PRESSED = rl.Color(255, 255, 255, 20)
STATE_FOCUS_RING = rl.Color(77, 163, 255, 166)

RADIUS_SM = 12
RADIUS_MD = 16
RADIUS_LG = 24
RADIUS_PILL = 999
SPACING_XS = 4
SPACING_SM = 8
SPACING_MD = 12
SPACING_LG = 16
SPACING_XL = 24
SPACING_XXL = 32

UI_SCALE = 2
FONT_DISPLAY = 88
FONT_TITLE = 40
FONT_BODY = 32
FONT_CAPTION = 26
FONT_MICRO = 22

