"""EasyPilot 辅助面板 →「自定义参数」子页（C3-R10 / sunnypilot TorqueLateralControlSettings）。

对应 C3 源码：
  - Self-Tune: LiveTorqueParamsToggle
  - Less Restrict Settings for Self-Tune (Beta): LiveTorqueParamsRelaxedToggle
  - Enable Custom Tuning: CustomTorqueParams
      - Manual Real-Time Tuning: TorqueParamsOverrideEnabled
      - Lateral Acceleration Factor: TorqueParamsOverrideLatAccelFactor（0.01~5.00）
      - Friction: TorqueParamsOverrideFriction（0.01~1.00）

全部默认关闭；关闭时 torqued / latcontrol_torque 走官方路径。
本页是模态覆盖层，由 assist.py 的「自定义参数」行打开。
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
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached

from openpilot.selfdrive.controls.lib.epl_torque_tuning import (
  CUSTOM_TORQUE_PARAMS, LIVE_TORQUE_PARAMS_RELAXED, LIVE_TORQUE_PARAMS_TOGGLE,
  TORQUE_PARAMS_OVERRIDE_ENABLED,
  DEFAULT_LAT_ACCEL_FACTOR_SCALED, DEFAULT_FRICTION_SCALED,
  LAT_ACCEL_FACTOR_MAX_SCALED, LAT_ACCEL_FACTOR_MIN_SCALED,
  FRICTION_MAX_SCALED, FRICTION_MIN_SCALED,
  format_scaled, lat_accel_factor_scaled, friction_scaled,
  safe_bool_param, write_scaled_param,
)

DESC = {
  "self_tune": tr_noop(
    "Self-Tune：为扭矩横向控制启用自学习。torqued 会根据行车数据学习横向加速度系数、"
    "偏移与摩擦系数；手动实时调参开启时自学习暂停。默认关闭。"),
  "relaxed": tr_noop(
    "Self-Tune 宽松设置（Beta）：降低 torqued 的学习门槛并放宽参数合理性边界，"
    "更容易学到值，但误学习风险更高。仅在 Self-Tune 开启时可修改；关闭 Self-Tune 会清除本项。"),
  "custom": tr_noop(
    "启用自定义调参：修改下方横向加速度系数与摩擦系数会覆盖 opendbc/car/torque_data "
    "中的离线标定值；开启「手动实时调参」时也会实时用于扭矩横向控制器。关闭本项仅收起内部项，"
    "不会自动关闭已开启的手动实时调参。"),
  "override": tr_noop(
    "手动实时调参：强制扭矩横向控制器使用下方固定值，而不是 Self-Tune 学到的值；"
    "开启后自学习暂停。需要同时开启「强制扭矩横向控制」并在重启 card / 车机后实时生效。"),
}


class _FloatStepperAction(ItemAction):
  """紧凑的 - 值 + 步进器；值来自 ×100 整数参数。"""

  BUTTON_W = 90
  BUTTON_H = 84
  VALUE_W = 200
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
    font = gui_app.font(FontWeight.MEDIUM)
    text = self._value_fn()
    size = measure_text_cached(font, text, 44)
    rl.draw_text_ex(font, text,
                    rl.Vector2(value.x + (value.width - size.x) / 2,
                               value.y + (value.height - size.y) / 2),
                    44, 0, rl.Color(242, 244, 247, 255))
    return None


class TorqueTuningOverlay(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._closed = False

    self._back = Button(lambda: tr("返回"), click_callback=self._close,
                        button_style=ButtonStyle.LIST_ACTION, font_size=44)

    self._self_tune = toggle_item(
      lambda: tr("Self-Tune 自学习"),
      description=lambda: tr(DESC["self_tune"]),
      initial_state=safe_bool_param(self._params, LIVE_TORQUE_PARAMS_TOGGLE),
      callback=self._on_self_tune,
    )
    self._relaxed = toggle_item(
      lambda: tr("Self-Tune 宽松设置 (Beta)"),
      description=lambda: tr(DESC["relaxed"]),
      initial_state=safe_bool_param(self._params, LIVE_TORQUE_PARAMS_RELAXED),
      callback=self._on_relaxed,
    )
    self._custom = toggle_item(
      lambda: tr("启用自定义调参"),
      description=lambda: tr(DESC["custom"]),
      initial_state=safe_bool_param(self._params, CUSTOM_TORQUE_PARAMS),
      callback=self._on_custom,
    )
    self._override = toggle_item(
      lambda: tr("手动实时调参"),
      description=lambda: tr(DESC["override"]),
      initial_state=safe_bool_param(self._params, TORQUE_PARAMS_OVERRIDE_ENABLED),
      callback=self._on_override,
    )
    self._laf = ListItem(
      self._laf_title,
      action_item=_FloatStepperAction(self._laf_text, self._on_laf_minus, self._on_laf_plus),
    )
    self._friction = ListItem(
      self._friction_title,
      action_item=_FloatStepperAction(self._friction_text, self._on_friction_minus, self._on_friction_plus),
    )

    self._scroller = Scroller([
      self._self_tune, self._relaxed, self._custom,
      self._override, self._laf, self._friction,
    ], line_separator=True, spacing=0)
    self._refresh()

  # ------------------------------------------------------------ 展示

  def _laf_title(self) -> str:
    suffix = tr("实时+离线") if safe_bool_param(self._params, TORQUE_PARAMS_OVERRIDE_ENABLED) else tr("仅离线")
    return f"{tr('横向加速度系数')}（{suffix}）"

  def _friction_title(self) -> str:
    suffix = tr("实时+离线") if safe_bool_param(self._params, TORQUE_PARAMS_OVERRIDE_ENABLED) else tr("仅离线")
    return f"{tr('摩擦系数')}（{suffix}）"

  def _laf_text(self) -> str:
    return f"{format_scaled(lat_accel_factor_scaled(self._params))} m/s²"

  def _friction_text(self) -> str:
    return format_scaled(friction_scaled(self._params))

  # ------------------------------------------------------------ 回调

  def _on_self_tune(self, state: bool):
    enabled = bool(state)
    self._params.put_bool(LIVE_TORQUE_PARAMS_TOGGLE, enabled)
    if not enabled:
      # 与 C3 TorqueLateralControlSettings 一致：关 Self-Tune 一并清除宽松设置
      self._params.remove(LIVE_TORQUE_PARAMS_RELAXED)
    self._refresh()

  def _on_relaxed(self, state: bool):
    # 仅 Self-Tune 开启时可写；关闭状态下直接忽略
    if not safe_bool_param(self._params, LIVE_TORQUE_PARAMS_TOGGLE):
      self._refresh()
      return
    self._params.put_bool(LIVE_TORQUE_PARAMS_RELAXED, bool(state))
    self._refresh()

  def _on_custom(self, state: bool):
    self._params.put_bool(CUSTOM_TORQUE_PARAMS, bool(state))
    self._refresh()

  def _on_override(self, state: bool):
    if not safe_bool_param(self._params, CUSTOM_TORQUE_PARAMS):
      self._refresh()
      return
    self._params.put_bool(TORQUE_PARAMS_OVERRIDE_ENABLED, bool(state))
    self._refresh()

  def _on_laf_minus(self):
    self._bump_laf(-1)

  def _on_laf_plus(self):
    self._bump_laf(1)

  def _bump_laf(self, delta: int):
    write_scaled_param(self._params, "TorqueParamsOverrideLatAccelFactor",
                       LAT_ACCEL_FACTOR_MIN_SCALED, LAT_ACCEL_FACTOR_MAX_SCALED,
                       lat_accel_factor_scaled(self._params) + delta)
    self._refresh()

  def _on_friction_minus(self):
    self._bump_friction(-1)

  def _on_friction_plus(self):
    self._bump_friction(1)

  def _bump_friction(self, delta: int):
    write_scaled_param(self._params, "TorqueParamsOverrideFriction",
                       FRICTION_MIN_SCALED, FRICTION_MAX_SCALED,
                       friction_scaled(self._params) + delta)
    self._refresh()

  def _close(self):
    self._closed = True
    gui_app.set_modal_overlay(None)

  # ------------------------------------------------------------ 刷新与渲染

  def _refresh(self):
    self_tune = safe_bool_param(self._params, LIVE_TORQUE_PARAMS_TOGGLE)
    custom = safe_bool_param(self._params, CUSTOM_TORQUE_PARAMS)
    override = safe_bool_param(self._params, TORQUE_PARAMS_OVERRIDE_ENABLED)

    self._self_tune.action_item.set_state(self_tune)
    self._relaxed.action_item.set_state(
      self_tune and safe_bool_param(self._params, LIVE_TORQUE_PARAMS_RELAXED))
    self._relaxed.action_item.set_enabled(self_tune)

    self._custom.action_item.set_state(custom)
    self._override.action_item.set_state(override)
    for item in (self._override, self._laf, self._friction):
      item.set_visible(custom)
    for item in (self._override, self._laf, self._friction):
      item.action_item.set_enabled(custom)

  def show_event(self):
    self._closed = False
    self._refresh()
    self._scroller.show_event()

  def hide_event(self):
    pass

  def _render(self, rect) -> int:
    rl.draw_rectangle_rec(rect, rl.Color(18, 20, 24, 255))

    header_height = 130
    back_rect = rl.Rectangle(rect.x + 50, rect.y + 28, 220, 86)
    self._back.render(back_rect)

    title_font = gui_app.font(FontWeight.BOLD)
    rl.draw_text_ex(title_font, tr("自定义参数"),
                    rl.Vector2(rect.x + 310, rect.y + 42),
                    54, 0, rl.Color(242, 244, 247, 255))

    content = rl.Rectangle(rect.x + 50, rect.y + header_height,
                           rect.width - 100, rect.height - header_height - 40)
    self._scroller.render(content)
    return 0 if self._closed else -1
