"""把 chip_logic 的结论画成行车界面左上角的一列小胶囊。

只解决一个问题：车在开的时候，用户得**看得出**"横向是谁在控制、变道进行到哪一步、
为什么没变"。官方界面只表达"整体激活 / 未激活"，MADS 让这两件事分开了，界面必须跟上。

取值全部来自已订阅的消息，不新增 cereal 字段：

  横向是否在控制   carControl.latActive
  纵向是否激活     selfdriveState.active
  变道阶段         modelV2.meta.laneChangeState / laneChangeDirection
  打灯             carState.leftBlinker / rightBlinker
  盲区             carState.leftBlindspot / rightBlindspot

注意 modelV2.meta 的变道阶段是 modeld 里 DesireHelper 算出来的，而打灯自动变道正是
给 DesireHelper 注入 desire，所以这里读到的就是"我们自己决定要做的事"，不是模型的猜测。
"""

from __future__ import annotations

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl

from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.ui_state import ui_state

from openpilot.selfdrive.ui.epl_theme import (
  ACCENT_INFO, ACCENT_SUCCESS, ACCENT_WARNING, FONT_TITLE, GLASS_FILL_STRONG, GLASS_STROKE, TEXT_PRIMARY,
)
from openpilot.selfdrive.ui.onroad.chip_logic import compute_chips, update_latch

ACCENT = {
  "lat_only": ACCENT_SUCCESS,   # 绿：方向盘在 openpilot 手里
  "changing": ACCENT_SUCCESS,
  "waiting": ACCENT_INFO,       # 蓝：已受理、还没动
  "blindspot": ACCENT_WARNING,  # 黄：被拦，不是故障
  "latched": ACCENT_INFO,       # 蓝：提示要松杆才能再变
}
DEFAULT_ACCENT = TEXT_PRIMARY

LABELS = {
  "changing": "变道中",
  "waiting": "等待变道",
  "blindspot": "盲区有车",
  "latched": "已变道·松杆解锁",
  "lat_only": "横向独立",
}

ARROWS = {"left": "←", "right": "→"}

BG = GLASS_FILL_STRONG
BORDER = GLASS_STROKE


def chip_text(chip: dict) -> str:
  text = tr(LABELS.get(chip["key"], chip["key"]))
  arrow = ARROWS.get(chip.get("dir") or "")
  return f"{text} {arrow}" if arrow else text


class EplChipRenderer(Widget):
  """左上角一列小胶囊。没有内容时不画，不占位。"""

  CHIP_H = 74            # = FONT_TITLE 40 + 上下各 17
  CHIP_GAP = 12          # tokens.spacing.md
  PAD_X = 28
  FONT_SIZE = FONT_TITLE
  TOP = 320  # 让开 300px 的顶部渐变和 MAX 框

  def __init__(self):
    super().__init__()
    self._chips: list[dict] = []
    self._font = gui_app.font(FontWeight.MEDIUM)
    self._prev_lane_change_state = None
    self._latched = False
    self._latch_dir = None

  # ---------------------------------------------------------------- 状态

  @staticmethod
  def snapshot() -> dict:
    sm = ui_state.sm
    out = {
      "lat_active": False,
      "op_active": False,
      "lane_change_state": None,
      "lane_change_direction": None,
      "left_blinker": False,
      "right_blinker": False,
      "left_blindspot": False,
      "right_blindspot": False,
    }
    try:
      out["op_active"] = bool(sm["selfdriveState"].active)
      out["lat_active"] = bool(sm["carControl"].latActive)

      meta = sm["modelV2"].meta
      out["lane_change_state"] = str(meta.laneChangeState)
      out["lane_change_direction"] = str(meta.laneChangeDirection)

      cs = sm["carState"]
      out["left_blinker"] = bool(cs.leftBlinker)
      out["right_blinker"] = bool(cs.rightBlinker)
      out["left_blindspot"] = bool(cs.leftBlindspot)
      out["right_blindspot"] = bool(cs.rightBlindspot)
    except (KeyError, AttributeError):
      # 没启动 / 消息还没到：全空，角标自然不画
      pass
    return out

  def _update_state(self) -> None:
    snap = self.snapshot()
    state = snap.get("lane_change_state")
    self._latched, self._latch_dir = update_latch(
      self._prev_lane_change_state, state, snap.get("lane_change_direction"),
      snap.get("left_blinker"), snap.get("right_blinker"), self._latched, self._latch_dir)
    self._prev_lane_change_state = state
    snap["latched"] = self._latched
    snap["latch_dir"] = self._latch_dir
    self._chips = compute_chips(snap)

  # ---------------------------------------------------------------- 绘制

  def _render(self, rect: rl.Rectangle) -> None:
    if not self._chips:
      return

    x = rect.x + 60
    y = rect.y + self.TOP

    for chip in self._chips:
      text = chip_text(chip)
      text_size = measure_text_cached(self._font, text, self.FONT_SIZE)
      w = text_size.x + self.PAD_X * 2

      rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, self.CHIP_H), 0.5, 12, BG)
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x, y, w, self.CHIP_H), 0.5, 12, 3, BORDER)
      rl.draw_text_ex(
        self._font,
        text,
        rl.Vector2(x + self.PAD_X, y + (self.CHIP_H - text_size.y) / 2),
        self.FONT_SIZE,
        0,
        ACCENT.get(chip["key"], DEFAULT_ACCENT),
      )

      y += self.CHIP_H + self.CHIP_GAP
