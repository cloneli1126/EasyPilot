"""EasyPilot 设置 →「视觉」面板。

对应 docs/28 的 P0 视觉类设置：
  P0-1 转向灯 / 隐藏车速 / 真实速度 / 追踪车辆数据 / 开发人员 UI
  P0-2 Tesla 彩虹 / 静止计时器 / 前车起步提醒
  P0-3 独立盲点警示
  P0-5 关闭 GPS 无信号提示、录制高清视频
  P0-6 HUD 校准进度提示为自动显示，无需开关

界面只读写 Params；实际绘制在 hud_renderer / model_renderer，GPS 提示在
selfdrived，高清录制在 loggerd。所有开关默认关闭，行为与官方一致。
"""

try:
  import raylib_nb as rl
except ImportError:
  import pyray as rl

from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import multiple_button_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.epl_visual_settings import (
  DEV_UI_LABELS, DEV_UI_MAX, LEAD_DATA_LABELS, LEAD_DATA_MAX,
  PARAM_BLINDSPOT_WARNING, PARAM_DEV_UI_POS, PARAM_DISABLE_GPS_ALERT,
  PARAM_HIDE_SPEED, PARAM_HIGH_QUALITY_VIDEO, PARAM_LEAD_DATA_MODE,
  PARAM_LEAD_START_ALERT, PARAM_RAINBOW_MODE, PARAM_SHOW_TRUE_SPEED,
  PARAM_SHOW_TURN_SIGNALS, PARAM_SPEED_LIMIT_ALERT, PARAM_SPEED_LIMIT_CRUISE,
  PARAM_SPEED_LIMIT_OFFSET, PARAM_STANDSTILL_TIMER, SPEED_LIMIT_OFFSET_LABELS,
  SPEED_LIMIT_OFFSET_PRESETS,
  read_visual_settings, speed_limit_offset_index,
)

DESC = {
  "TurnSignals": tr_noop("在画面顶部显示左右转向灯箭头，跟随原车转向灯信号闪烁。"),
  "HideSpeed": tr_noop("隐藏速度环中央的速度数字与单位（速度环圆弧保留）。"),
  "TrueSpeed": tr_noop("默认显示原车仪表车速；开启后始终显示车辆真实速度（vEgo）。"),
  "LeadData": tr_noop("在追踪到的前车下方显示数据：车距、相对速度、时距，或全部显示。"),
  "DevUi": tr_noop("开发人员 UI 的显示位置：关闭 / 右侧 / 右侧和下方。显示帧率、车速与控制状态。"),
  "Blindspot": tr_noop("盲点监测到左右有车时，在屏幕对应侧边缘显示醒目警示条。"),
  "Rainbow": tr_noop("Tesla 风格彩虹车道线，颜色随时间流动。"),
  "Standstill": tr_noop("车辆静止时显示等待计时。"),
  "LeadStart": tr_noop("等红灯时前车驶离而本车仍静止，在 HUD 上提示「前车起步」。"),
  "GpsAlert": tr_noop("关闭「GPS 无信号」提示。只隐藏该条提醒，不影响定位数据。"),
  "HighQuality": tr_noop("录像使用更高码率（约 2 倍）。会占用更多存储、增加车机负载；"
                         "重启 openpilot 后生效（下次上电或切换设置时）。"),
  "LimitOffset": tr_noop("限速圆标显示的限速值加上这个偏移（km/h）。"
                         "0 表示按原车限速显示；偏移也会影响超速判断。"),
  "LimitAlert": tr_noop("车速超过「限速 + 偏移 + 2 km/h」时，限速圆标变成红底白字并呼吸闪烁。"
                        "关闭时只显示限速，不提醒超速。"),
  "LimitCruise": tr_noop("智能巡航-限速：识别到限速后，把巡航设定速度跟随「限速 + 偏移」调整一次；"
                         "之后手动加减速不会被拉回。限速变化时再跟随。只在巡航激活时生效，"
                         "不改变原车仪表上的设定值。关闭时与官方巡航完全一致。"),
}


class VisualsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._frame = 0

    self._turn_signals = toggle_item(lambda: tr("显示转向灯"), lambda: tr(DESC["TurnSignals"]),
                                     False, callback=lambda s: self._on_bool(PARAM_SHOW_TURN_SIGNALS, s),
                                     icon="road.png")
    self._hide_speed = toggle_item(lambda: tr("隐藏车速"), lambda: tr(DESC["HideSpeed"]),
                                   False, callback=lambda s: self._on_bool(PARAM_HIDE_SPEED, s),
                                   icon="speed_limit.png")
    self._true_speed = toggle_item(lambda: tr("始终显示真实速度"), lambda: tr(DESC["TrueSpeed"]),
                                   False, callback=lambda s: self._on_bool(PARAM_SHOW_TRUE_SPEED, s),
                                   icon="speed_limit.png")
    self._lead_data = multiple_button_item(
      lambda: tr("追踪车辆下方显示数据"), lambda: tr(DESC["LeadData"]),
      buttons=[lambda s=s: tr(s) for s in LEAD_DATA_LABELS], button_width=130,
      callback=self._on_lead_data, selected_index=0, icon="monitoring.png")

    self._blindspot = toggle_item(lambda: tr("盲点警示"), lambda: tr(DESC["Blindspot"]),
                                  False, callback=lambda s: self._on_bool(PARAM_BLINDSPOT_WARNING, s),
                                  icon="warning.png")
    self._rainbow = toggle_item(lambda: tr("Tesla 彩虹模式"), lambda: tr(DESC["Rainbow"]),
                                False, callback=lambda s: self._on_bool(PARAM_RAINBOW_MODE, s),
                                icon="road.png")
    self._standstill = toggle_item(lambda: tr("静止计时器"), lambda: tr(DESC["Standstill"]),
                                   False, callback=lambda s: self._on_bool(PARAM_STANDSTILL_TIMER, s),
                                   icon="speed_limit.png")
    self._lead_start = toggle_item(lambda: tr("前车起步提醒"), lambda: tr(DESC["LeadStart"]),
                                   False, callback=lambda s: self._on_bool(PARAM_LEAD_START_ALERT, s),
                                   icon="warning.png")

    self._dev_ui = multiple_button_item(
      lambda: tr("开发人员 UI 显示设置"), lambda: tr(DESC["DevUi"]),
      buttons=[lambda s=s: tr(s) for s in DEV_UI_LABELS], button_width=150,
      callback=self._on_dev_ui, selected_index=0, icon="settings.png")
    self._gps_alert = toggle_item(lambda: tr("关闭 GPS 无信号提示"), lambda: tr(DESC["GpsAlert"]),
                                  False, callback=lambda s: self._on_bool(PARAM_DISABLE_GPS_ALERT, s),
                                  icon="network.png")
    self._hq_video = toggle_item(lambda: tr("录制高清视频"), lambda: tr(DESC["HighQuality"]),
                                 False, callback=self._on_high_quality, icon="wifi_uploading.png")
    self._limit_offset = multiple_button_item(
      lambda: tr("限速偏移"), lambda: tr(DESC["LimitOffset"]),
      buttons=[lambda s=s: s for s in SPEED_LIMIT_OFFSET_LABELS], button_width=110,
      callback=self._on_limit_offset, selected_index=2, icon="speed_limit.png")
    self._limit_alert = toggle_item(
      lambda: tr("超速提醒"), lambda: tr(DESC["LimitAlert"]), False,
      callback=lambda s: self._on_bool(PARAM_SPEED_LIMIT_ALERT, s), icon="warning.png")
    self._limit_cruise = toggle_item(
      lambda: tr("智能巡航-限速"), lambda: tr(DESC["LimitCruise"]), False,
      callback=lambda s: self._on_bool(PARAM_SPEED_LIMIT_CRUISE, s), icon="speed_limit.png")

    self._scroller = Scroller(
      [self._turn_signals, self._hide_speed, self._true_speed, self._lead_data,
       self._limit_offset, self._limit_alert, self._limit_cruise,
       self._blindspot, self._rainbow, self._standstill, self._lead_start,
       self._dev_ui, self._gps_alert, self._hq_video],
      line_separator=True, spacing=0,
      group_breaks=[self._lead_data, self._limit_cruise, self._lead_start])
    self._refresh()

  # ------------------------------------------------------------ 参数读写

  def _refresh(self) -> None:
    s = read_visual_settings(self._params)
    self._turn_signals.action_item.set_state(s.show_turn_signals)
    self._hide_speed.action_item.set_state(s.hide_speed)
    self._true_speed.action_item.set_state(s.show_true_speed)
    self._lead_data.action_item.set_selected_button(min(s.lead_data_mode, LEAD_DATA_MAX))
    self._blindspot.action_item.set_state(s.blindspot_warning)
    self._rainbow.action_item.set_state(s.rainbow_mode)
    self._standstill.action_item.set_state(s.standstill_timer)
    self._lead_start.action_item.set_state(s.lead_start_alert)
    self._dev_ui.action_item.set_selected_button(min(s.dev_ui_pos, DEV_UI_MAX))
    self._gps_alert.action_item.set_state(s.disable_gps_alert)
    self._hq_video.action_item.set_state(s.high_quality_video)
    self._limit_offset.action_item.set_selected_button(
      speed_limit_offset_index(s.speed_limit_offset_kph))
    self._limit_alert.action_item.set_state(s.speed_limit_alert)
    self._limit_cruise.action_item.set_state(s.speed_limit_cruise)

  # ------------------------------------------------------------ 回调

  def _on_bool(self, key: str, state: bool) -> None:
    self._params.put_bool(key, state)
    self._refresh()

  def _on_limit_offset(self, index: int) -> None:
    self._params.put(PARAM_SPEED_LIMIT_OFFSET,
                     SPEED_LIMIT_OFFSET_PRESETS[max(0, min(index, len(SPEED_LIMIT_OFFSET_PRESETS) - 1))])
    self._refresh()

  def _on_lead_data(self, index: int) -> None:
    self._params.put(PARAM_LEAD_DATA_MODE, max(0, min(index, LEAD_DATA_MAX)))
    self._refresh()

  def _on_dev_ui(self, index: int) -> None:
    self._params.put(PARAM_DEV_UI_POS, max(0, min(index, DEV_UI_MAX)))
    self._refresh()

  def _on_high_quality(self, state: bool) -> None:
    self._params.put_bool(PARAM_HIGH_QUALITY_VIDEO, state)
    # loggerd 只在启动时读取码率设置：与官方「重启生效」开关一致
    self._params.put_bool("OnroadCycleRequested", True)
    self._refresh()

  # ------------------------------------------------------------ Widget

  def _update_state(self) -> None:
    self._frame += 1
    if self._frame % 60 == 0:
      self._refresh()

  def show_event(self) -> None:
    ui_state.update_params()
    self._refresh()
    self._scroller.show_event()

  def hide_event(self) -> None:
    self._scroller.hide_event()

  def _render(self, rect) -> None:
    self._scroller.render(rect)
