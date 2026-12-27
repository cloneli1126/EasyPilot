"""SegmentedControl —— 分段选择器（胶囊底 + 滑动选中块）。

设计稿用途（docs/02 + design/preview/shots/settings.png）：
  「横向控制手感：舒适 / 标准 / 运动」
  「接管灵敏度：低 / 中 / 高」

1.0 的 slider/toggle 都是贴图控件（icons_mici），这个控件用纯绘制，
不新增资源、也不依赖 gui_app.texture()。字体沿用 gui_app.font() 的全局字体，
与 hud_renderer / epl_chip 一致。

交互约定与官方控件相同：父容器 set_rect() 定位，_handle_mouse_event 收点击。
"""

from __future__ import annotations

import math
from collections.abc import Callable

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl

from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.epl_theme import (
  FONT_BODY,
  GLASS_FILL,
  GLASS_STROKE,
  TEXT_PRIMARY,
  TEXT_SECONDARY,
)

DEFAULT_HEIGHT = 96
DEFAULT_WIDTH = 520
PADDING = 6
HIGHLIGHT_COLOR = rl.Color(255, 255, 255, 26)
HIGHLIGHT_STROKE = rl.Color(255, 255, 255, 20)
# 选中块滑动的指数收敛时间常数（秒），接近设计 token 的 motion.standard
ANIM_TAU = 0.06


def segment_width(width: float, count: int, padding: float = PADDING) -> float:
  """单段宽度。段数非法或宽度不足时返回 0。"""
  if count <= 0:
    return 0.0
  return max(0.0, (width - 2.0 * padding) / count)


def hit_index(x: float, width: float, count: int, padding: float = PADDING) -> int:
  """把相对控件左边缘的 x 映射到段索引；超出范围钳到首尾段。"""
  w = segment_width(width, count, padding)
  if w <= 0:
    return 0
  return max(0, min(count - 1, int((x - padding) // w)))


def highlight_x(rect: rl.Rectangle, index: float, count: int) -> float:
  """选中块的左边缘 x 坐标（index 可以是浮点，用于滑动动画）。"""
  segw = segment_width(rect.width, count)
  return rect.x + PADDING + index * segw


def draw_segmented(rect: rl.Rectangle, labels: list[str], selected: int,
                   font: rl.Font, highlight: float | None = None) -> None:
  """无状态绘制：胶囊底 + 选中块 + 均分文字。

  list_view 的多按钮行等已有自己的状态管理，直接复用这个函数即可；
  highlight 传浮点段索引就能做滑动动画，省略则直接对齐 selected。
  """
  count = len(labels)
  segw = segment_width(rect.width, count)
  if count == 0 or segw <= 0:
    return
  pos = float(selected if highlight is None else highlight)

  rl.draw_rectangle_rounded(rect, 1.0, 24, GLASS_FILL)
  rl.draw_rectangle_rounded_lines_ex(rect, 1.0, 24, 1.0, GLASS_STROKE)

  hl = rl.Rectangle(highlight_x(rect, pos, count), rect.y + PADDING, segw, rect.height - 2 * PADDING)
  rl.draw_rectangle_rounded(hl, 1.0, 24, HIGHLIGHT_COLOR)
  rl.draw_rectangle_rounded_lines_ex(hl, 1.0, 24, 1.0, HIGHLIGHT_STROKE)

  cy = rect.y + rect.height / 2.0
  for i, label in enumerate(labels):
    color = TEXT_PRIMARY if i == selected else TEXT_SECONDARY
    w = measure_text_cached(font, label, FONT_BODY).x
    cx = highlight_x(rect, i + 0.5, count)
    rl.draw_text_ex(font, label, rl.Vector2(cx - w / 2.0, cy - FONT_BODY * 0.62), FONT_BODY, 0, color)


class SegmentedControl(Widget):
  def __init__(self, options: list[str], selected: int = 0,
               on_change: Callable[[int], None] | None = None,
               height: int = DEFAULT_HEIGHT, width: int = DEFAULT_WIDTH):
    super().__init__()
    if not options:
      raise ValueError("SegmentedControl 至少需要一个选项")
    self._options = list(options)
    self._selected = max(0, min(len(self._options) - 1, selected))
    self._on_change = on_change
    # 动画位置以"段"为单位，可以是小数
    self._highlight = float(self._selected)
    self._font: rl.Font = gui_app.font(FontWeight.MEDIUM)
    self.set_rect(rl.Rectangle(0, 0, width, height))

  # ---------------------------------------------------------------- 状态
  @property
  def selected(self) -> int:
    return self._selected

  @property
  def value(self) -> str:
    return self._options[self._selected]

  def set_selected(self, index: int, notify: bool = True) -> None:
    index = max(0, min(len(self._options) - 1, index))
    if index == self._selected:
      return
    self._selected = index
    if notify and self._on_change is not None:
      self._on_change(index)

  def _update_state(self) -> None:
    super()._update_state()
    dt = rl.get_frame_time()
    if dt <= 0:
      self._highlight = float(self._selected)
      return
    alpha = 1.0 - math.exp(-dt / ANIM_TAU)
    self._highlight += (self._selected - self._highlight) * alpha

  # ---------------------------------------------------------------- 交互
  def _handle_mouse_event(self, mouse_event) -> None:
    super()._handle_mouse_event(mouse_event)
    if not getattr(mouse_event, "left_released", False):
      return
    pos = mouse_event.pos
    rect = self._rect
    if not (rect.x <= pos.x <= rect.x + rect.width and rect.y <= pos.y <= rect.y + rect.height):
      return
    self.set_selected(hit_index(pos.x - rect.x, rect.width, len(self._options)))

  # ---------------------------------------------------------------- 绘制
  def _render(self, rect: rl.Rectangle) -> None:
    draw_segmented(rect, self._options, self._selected, self._font, highlight=self._highlight)
