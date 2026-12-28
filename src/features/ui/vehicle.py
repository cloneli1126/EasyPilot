"""EasyPilot 设置 →「车辆设定」面板（P2-6 BYD 车辆设定项）。

默认全部关闭 / 偏移 0 度，关闭时所有控制路径保持原有行为不变。
参数读取在 opendbc/car/byd/byd_vehicle_settings.py，UI 只读写 Params。
"""

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray
  import pyray as rl

from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import ItemAction, ListItem, toggle_item
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop

from opendbc.car.byd.byd_vehicle_settings import (
  ANGLE_OFFSET, ANGLE_OFFSET_MAX, ANGLE_OFFSET_MIN, FORCE_TORQUE_CORRECTION,
  LOW_TORQUE, RADAR_DISTANCE, clamp_angle_offset, format_angle_offset_deg,
)

DESC = {
  "force_torque": tr_noop(
    "规避方向机离手检测（宋 Plus 2022 / 唐 DM-i 2021 / 宋 Pro 2022 出现行驶中方向盘"
    "不控制、扭一下方向盘恢复时打开）。实现：横向激活时在 LKAS_Output 上叠加 ±1 count、"
    "约 1s 周期的微幅修正。默认关闭，需实车确认效果。"),
  "low_torque": tr_noop(
    "扭矩车型使用，角度车型无效。遇到 LKAS 报错或方向机过载时打开，降低转向扭力、减少报错。"
    "本实现将 LKAS_Output 上限压到 STEER_MAX 的 60%（300→180）；可能降低最大转向助力，默认关闭。"),
  "radar_distance": tr_noop(
    "启用前向雷达测距：HUD 显示前车米数，并让 openpilot 使用前车雷达数据。"
    "C3 说明可能引起幽灵刹车或报错；只建议需要时打开，默认关闭。修改后需重启车机/card 生效；"
    "后向雷达缺少 CAN 数据，暂不支持。"),
  "angle_offset": tr_noop(
    "仅角度控制车型生效；唐 DM-i 为扭矩控制，打开无效。范围 -10 ~ +10 度，默认 0 度。"
    "偏移直接加到角度控制器的目标方向盘角度上；请小步调整并在安全路段实车确认。"),
}


class _OffsetAction(ItemAction):
  """紧凑的 - 值 + 步进器（角度偏移用），不依赖图标字体。"""

  BUTTON_W = 90
  BUTTON_H = 84
  VALUE_W = 170
  GAP = 10

  def __init__(self, value_fn, on_minus, on_plus):
    super().__init__(width=self.BUTTON_W * 2 + self.VALUE_W + self.GAP * 2, enabled=True)
    self._value_fn = value_fn
    self._minus = Button("-", button_style=ButtonStyle.LIST_ACTION, text_padding=0, click_callback=on_minus)
    self._plus = Button("+", button_style=ButtonStyle.LIST_ACTION, text_padding=0, click_callback=on_plus)

  def _rects(self, rect):
    y = rect.y + (rect.height - self.BUTTON_H) / 2
    left = rl.Rectangle(rect.x, y, self.BUTTON_W, self.BUTTON_H)
    value = rl.Rectangle(rect.x + self.BUTTON_W + self.GAP, y, self.VALUE_W, self.BUTTON_H)
    right = rl.Rectangle(rect.x + self.BUTTON_W + self.GAP + self.VALUE_W + self.GAP, y,
                         self.BUTTON_W, self.BUTTON_H)
    return left, value, right

  def _render(self, rect):
    left, value, right = self._rects(rect)
    self._minus.render(left)
    self._plus.render(right)
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    from openpilot.system.ui.lib.application import gui_app, FontWeight
    font = gui_app.font(FontWeight.MEDIUM)
    text = self._value_fn()
    size = measure_text_cached(font, text, 44)
    rl.draw_text_ex(font, text,
                    rl.Vector2(value.x + (value.width - size.x) / 2,
                               value.y + (value.height - size.y) / 2),
                    44, 0, rl.Color(242, 244, 247, 255))
    return None


class VehicleLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()

    self._force_torque = toggle_item(
      lambda: tr("强制扭矩修正"),
      description=lambda: tr(DESC["force_torque"]),
      initial_state=self._params.get_bool(FORCE_TORQUE_CORRECTION),
      callback=self._on_force_torque,
    )
    self._low_torque = toggle_item(
      lambda: tr("强制使用低扭参数"),
      description=lambda: tr(DESC["low_torque"]),
      initial_state=self._params.get_bool(LOW_TORQUE),
      callback=self._on_low_torque,
    )
    self._radar_distance = toggle_item(
      lambda: tr("打开雷达测距"),
      description=lambda: tr(DESC["radar_distance"]),
      initial_state=self._params.get_bool(RADAR_DISTANCE),
      callback=self._on_radar_distance,
    )
    self._angle_offset = ListItem(
      lambda: tr("角度控制器偏移"),
      description=lambda: tr(DESC["angle_offset"]),
      action_item=_OffsetAction(self._offset_text, self._on_offset_minus, self._on_offset_plus),
    )

    self._scroller = Scroller([
      self._force_torque,
      self._low_torque,
      self._radar_distance,
      self._angle_offset,
    ], line_separator=True, spacing=0)

  def _render(self, rect):
    self._scroller.render(rect)

  def show_event(self):
    self._scroller.show_event()
    self._update_toggles()

  def _offset_deg(self) -> int:
    raw = None
    try:
      raw = self._params.get(ANGLE_OFFSET)
    except Exception:
      raw = None
    if raw is None:
      return 0
    if isinstance(raw, (bytes, bytearray)):
      raw = raw.decode("ascii", "ignore")
    try:
      return clamp_angle_offset(int(float(str(raw).strip() or 0)))
    except (TypeError, ValueError):
      return 0

  def _offset_text(self) -> str:
    return format_angle_offset_deg(self._offset_deg())

  def _set_offset(self, value: int):
    self._params.put(ANGLE_OFFSET, clamp_angle_offset(value))

  def _update_toggles(self):
    for key, item in (
      (FORCE_TORQUE_CORRECTION, self._force_torque),
      (LOW_TORQUE, self._low_torque),
      (RADAR_DISTANCE, self._radar_distance),
    ):
      item.action_item.set_state(self._params.get_bool(key))

  def _on_force_torque(self, state: bool):
    self._params.put_bool(FORCE_TORQUE_CORRECTION, bool(state))
    self._update_toggles()

  def _on_low_torque(self, state: bool):
    self._params.put_bool(LOW_TORQUE, bool(state))
    self._update_toggles()

  def _on_radar_distance(self, state: bool):
    self._params.put_bool(RADAR_DISTANCE, bool(state))
    self._update_toggles()

  def _on_offset_minus(self):
    self._set_offset(self._offset_deg() - 1)

  def _on_offset_plus(self):
    self._set_offset(self._offset_deg() + 1)
