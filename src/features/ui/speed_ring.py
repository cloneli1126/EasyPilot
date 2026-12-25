"""SpeedRing —— 环形速度表。

造型来源：design/preview/shots/onroad.png（右下角）
- 270° 弧，缺口朝正下方
- 进度弧由青（ACCENT_INFO）渐变到绿（ACCENT_SUCCESS），按角度分段插值实现
  （raylib 的 draw_ring 只吃单色，所以拆成小段逐段插值，视觉上是连续渐变）
- 圆心画大号速度数字 + 单位

1.0 绑定注意：
- API 是 snake_case（draw_ring / draw_text_ex），不是 pyray 的 PascalCase
- 文字尺寸走 measure_text_cached，和 draw_text_ex 共用 FONT_SCALE，两边一致

设计约束：
- 数字不做滚动动画（设计文档 motion 段：行车中禁超过 260ms 的动画），
  只用一阶滤波让读数不抖；真正要跳动感时改 `SMOOTH_TAU`。
- 颜色全部取 epl_theme。
"""

from __future__ import annotations

import math

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl

from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.selfdrive.ui.epl_theme import (
  ACCENT_INFO,
  ACCENT_SUCCESS,
  FONT_DISPLAY,
  FONT_MICRO,
  TEXT_PRIMARY,
  TEXT_TERTIARY,
)

# 弧的几何：raylib 角度约定 0° = 3 点钟方向、顺时针为正
ARC_START_DEG = 135.0
ARC_SWEEP_DEG = 270.0
# 渐变要几段才看不出阶梯（270° / 45 段 = 每段 6°）
ARC_SEGMENTS = 45
# 一阶滤波时间常数（秒）：越小越跟手，越大越稳
SMOOTH_TAU = 0.12
TRACK_COLOR = rl.Color(255, 255, 255, 18)


def clamp(x: float, lo: float, hi: float) -> float:
  return lo if x < lo else (hi if x > hi else x)


def speed_to_progress(kmh: float, max_kmh: float) -> float:
  """速度 -> 弧占比 [0, 1]。负速度按 0，超上限按 1。"""
  if max_kmh <= 0:
    return 0.0
  return clamp(kmh / max_kmh, 0.0, 1.0)


def smooth_speed(prev: float, target: float, dt: float, tau: float = SMOOTH_TAU) -> float:
  """一阶低通。dt<=0 时保持原值（避免除零把读数打飞）。"""
  if dt <= 0:
    return prev
  alpha = 1.0 - math.exp(-dt / max(tau, 1e-3))
  return prev + (target - prev) * alpha


def lerp_color(a: rl.Color, b: rl.Color, t: float) -> rl.Color:
  """线性插值两个颜色（含 alpha）。"""
  t = clamp(t, 0.0, 1.0)
  return rl.Color(
    int(a.r + (b.r - a.r) * t),
    int(a.g + (b.g - a.g) * t),
    int(a.b + (b.b - a.b) * t),
    int(a.a + (b.a - a.a) * t),
  )


def speed_text(kmh: float) -> str:
  """显示用的速度文本：取整，负数归零。"""
  return str(int(max(0.0, round(kmh))))


def hud_ring_geometry(rect: rl.Rectangle, radius_ratio: float = 0.175,
                      margin_ratio: float = 0.045) -> tuple[rl.Vector2, float]:
  """行车页右下角速度环的圆心与半径。

  半径与边距都按屏高归一化，换分辨率不用改常量。
  """
  radius = rect.height * radius_ratio
  margin = rect.height * margin_ratio
  center = rl.Vector2(rect.x + rect.width - radius - margin, rect.y + rect.height - radius - margin)
  return center, radius


class SpeedRing:
  """环形速度表。持有平滑后的速度，render() 只读状态不修改。"""

  def __init__(self, max_kmh: float = 180.0):
    self.max_kmh = max_kmh
    self.speed = 0.0

  def update(self, kmh: float, dt: float) -> None:
    self.speed = smooth_speed(self.speed, kmh, dt)

  def reset(self, kmh: float = 0.0) -> None:
    self.speed = kmh

  @property
  def progress(self) -> float:
    return speed_to_progress(self.speed, self.max_kmh)

  def render(self, center: rl.Vector2, outer_radius: float, font_display: rl.Font,
             font_caption: rl.Font, unit: str = "KM/H", font_size: int = FONT_DISPLAY) -> None:
    inner = outer_radius * 0.82
    track_inner = outer_radius * 0.86

    # 轨道：整段暗色
    rl.draw_ring(center, track_inner, outer_radius, ARC_START_DEG, ARC_START_DEG + ARC_SWEEP_DEG,
                 ARC_SEGMENTS, TRACK_COLOR)

    # 进度弧：逐段插值，青 -> 绿
    steps = int(ARC_SEGMENTS * self.progress)
    if steps > 0:
      step_deg = ARC_SWEEP_DEG / ARC_SEGMENTS
      for i in range(steps):
        t = i / max(1, ARC_SEGMENTS - 1)
        color = lerp_color(ACCENT_INFO, ACCENT_SUCCESS, t)
        a0 = ARC_START_DEG + i * step_deg
        # 多画一点点避免段间缝隙（0.6° 重叠在视觉上不可察）
        rl.draw_ring(center, inner, outer_radius, a0, a0 + step_deg * 1.15, 3, color)

    # 中心数字
    text = speed_text(self.speed)
    size = measure_text_cached(font_display, text, font_size)
    rl.draw_text_ex(font_display, text, rl.Vector2(center.x - size.x / 2, center.y - size.y * 0.62),
                    font_size, 0, TEXT_PRIMARY)

    # 单位
    u_size = measure_text_cached(font_caption, unit, FONT_MICRO)
    rl.draw_text_ex(font_caption, unit, rl.Vector2(center.x - u_size.x / 2, center.y + size.y * 0.28),
                    FONT_MICRO, 0, TEXT_TERTIARY)


def draw_speed_limit_badge(center: rl.Vector2, radius: float, limit_kmh: int,
                           font: rl.Font, ring: rl.Color, fill: rl.Color) -> None:
  """限速圆标（设计稿里速度环左上角那个红圈 80）。"""
  rl.draw_circle_v(center, radius, fill)
  rl.draw_ring(center, radius - 4, radius, 0, 360, 32, ring)
  text = str(limit_kmh)
  size = measure_text_cached(font, text, FONT_MICRO)
  rl.draw_text_ex(font, text, rl.Vector2(center.x - size.x / 2, center.y - size.y / 2), FONT_MICRO, 0, ring)
