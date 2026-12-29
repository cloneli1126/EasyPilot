"""EasyPilot 0.10.x 行车 HUD：速度环 + 视觉设置 + 限速圆标 + 角标。

0.10.x 与 1.0 的 HUD 布局 API 基本一致，但有几处树间差异，所以单独留一份模板：
  * 导入的是 pyray，不是 raylib_nb
  * 设定速度取 carState.vCruiseCluster，0 时退回 controlsState.vCruiseDEPRECATED
  * 校准消息是 liveCalibration（1.0 改名为 extrinsicsCalibration）
  * 保留 0.10.x 的 Experimental 按钮（ExpButton）
  * 消息新鲜度用 sm.recv_frame >= ui_state.started_frame 判断

视觉设置全部默认关闭；关闭时行为与官方 0.10.x HUD 一致（除右下角速度环外）。
"""

import time
import pyray as rl
from dataclasses import dataclass
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.onroad.exp_button import ExpButton
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.onroad.epl_chip import EplChipRenderer
from openpilot.selfdrive.ui.speed_ring import SpeedRing, SpeedLimitBadge, hud_ring_geometry
from openpilot.selfdrive.ui.epl_visual_settings import (
  DEFAULT_VISUAL_SETTINGS, DEV_UI_RIGHT, DEV_UI_RIGHT_BOTTOM, LeadStartAlert,
  PARAM_STEER_LIMIT_REPORT, PARAM_STEER_LIMIT_TEST, PARAM_TUNING_CURVE_MODE,
  blindspot_warning_side, calibration_overlay_text, standstill_text,
)
from openpilot.selfdrive.ui.tuning_curve import (
  TUNING_CURVE_CURVATURE, TUNING_CURVE_LAT_ACCEL, TUNING_CURVE_OFF, TuningCurve, mode_label,
)
from openpilot.selfdrive.ui.steer_limit_test import STANDSTILL_MPS, SteerLimitTest

# Constants
SET_SPEED_NA = 255
KM_TO_MILE = 0.621371
CRUISE_DISABLED_CHAR = '–'


@dataclass(frozen=True)
class UIConfig:
  header_height: int = 300
  border_size: int = 30
  button_size: int = 192
  set_speed_width_metric: int = 200
  set_speed_width_imperial: int = 172
  set_speed_height: int = 204
  wheel_icon_size: int = 144


@dataclass(frozen=True)
class FontSizes:
  current_speed: int = 176
  speed_unit: int = 66
  max_speed: int = 40
  set_speed: int = 90


@dataclass(frozen=True)
class Colors:  # EPL theme: 取值见 design/tokens/design_tokens.json
  WHITE = rl.Color(242, 244, 247, 255)
  DISENGAGED = rl.Color(242, 244, 247, 122)
  OVERRIDE = rl.Color(242, 244, 247, 184)
  ENGAGED = rl.Color(61, 220, 151, 255)
  DISENGAGED_BG = rl.Color(0, 0, 0, 115)
  OVERRIDE_BG = rl.Color(18, 20, 24, 184)
  ENGAGED_BG = rl.Color(61, 220, 151, 204)
  GREY = rl.Color(242, 244, 247, 122)
  DARK_GREY = rl.Color(242, 244, 247, 82)
  BLACK_TRANSLUCENT = rl.Color(18, 20, 24, 184)
  WHITE_TRANSLUCENT = rl.Color(242, 244, 247, 200)
  BORDER_TRANSLUCENT = rl.Color(255, 255, 255, 31)
  HEADER_GRADIENT_START = rl.Color(0, 0, 0, 115)
  HEADER_GRADIENT_END = rl.BLANK
  WARNING = rl.Color(255, 176, 32, 255)
  OVERLAY_BG = rl.Color(18, 20, 24, 214)


UI_CONFIG = UIConfig()
FONT_SIZES = FontSizes()
COLORS = Colors()


class HudRenderer(Widget):
  def __init__(self):
    super().__init__()
    """Initialize the HUD renderer."""
    self.is_cruise_set: bool = False
    self.is_cruise_available: bool = True
    self.set_speed: float = SET_SPEED_NA
    self.speed: float = 0.0
    self.v_ego_cluster_seen: bool = False
    # EPL 视觉设置相关状态（默认全关，行为和改造前一致）
    self.v_ego_raw: float = 0.0
    self.turn_left: bool = False
    self.turn_right: bool = False
    self.left_blindspot: bool = False
    self.right_blindspot: bool = False
    self.cal_status: int = 1
    self.cal_perc: int = 100
    self._standstill_since: float | None = None
    self.standstill_seconds: float = 0.0
    self._lead_start_alert: LeadStartAlert = LeadStartAlert()
    self.lead_start_active: bool = False
    self._dev_lines: list[str] = []
    self._frame_dt: float = 1.0 / 60.0
    # P2-7 调试增强：调参曲线 + 转向极限测试（只读记录）
    self._tuning_curve: TuningCurve = TuningCurve()
    self._tuning_mode: int = TUNING_CURVE_OFF
    self._steer_test: SteerLimitTest = SteerLimitTest()
    self._steer_test_active: bool = False
    self._steer_test_wait_disable: bool = False
    self._steer_test_status: str = ""

    self._font_semi_bold: rl.Font = gui_app.font(FontWeight.SEMI_BOLD)
    self._font_bold: rl.Font = gui_app.font(FontWeight.BOLD)
    self._font_medium: rl.Font = gui_app.font(FontWeight.MEDIUM)
    self._exp_button: ExpButton = ExpButton(UI_CONFIG.button_size, UI_CONFIG.wheel_icon_size)
    self._epl_chip: EplChipRenderer = EplChipRenderer()
    self._speed_ring: SpeedRing = SpeedRing(max_kmh=180.0 if ui_state.is_metric else 110.0)
    self._speed_limit_badge: SpeedLimitBadge = SpeedLimitBadge()

  @staticmethod
  def _fresh(key: str) -> bool:
    """该消息是否在本行程开始后收到过（0.10.x 没有 received_since_started）。"""
    try:
      if hasattr(ui_state, "received_since_started"):
        return bool(ui_state.received_since_started(key))
      return ui_state.sm.recv_frame[key] >= ui_state.started_frame
    except Exception:
      try:
        return key in ui_state.sm
      except Exception:
        return False

  def _update_state(self) -> None:
    """Update HUD state based on car state and controls state."""
    sm = ui_state.sm
    visual = getattr(ui_state, "epl_visual", DEFAULT_VISUAL_SETTINGS)
    try:
      self._frame_dt = max(1e-3, float(rl.get_frame_time()))
    except Exception:
      self._frame_dt = 1.0 / 60.0
    if not self._fresh("carState"):
      self.is_cruise_set = False
      self.set_speed = SET_SPEED_NA
      self.speed = 0.0
      self.v_ego_raw = 0.0
      self.turn_left = self.turn_right = False
      self.left_blindspot = self.right_blindspot = False
      self._standstill_since = None
      self.standstill_seconds = 0.0
      self._lead_start_alert.reset()
      self.lead_start_active = False
      return

    controls_state = sm['controlsState']
    car_state = sm['carState']

    v_cruise_cluster = car_state.vCruiseCluster
    self.set_speed = (
      controls_state.vCruiseDEPRECATED if v_cruise_cluster == 0.0 else v_cruise_cluster
    )
    self.is_cruise_set = 0 < self.set_speed < SET_SPEED_NA
    self.is_cruise_available = self.set_speed != -1

    if self.is_cruise_set and not ui_state.is_metric:
      self.set_speed *= KM_TO_MILE

    v_ego_cluster = car_state.vEgoCluster
    self.v_ego_cluster_seen = self.v_ego_cluster_seen or v_ego_cluster != 0.0
    # 默认沿用仪表车速；开启「始终显示真实速度」后强制使用 vEgo
    v_ego = car_state.vEgo if (visual.show_true_speed or not self.v_ego_cluster_seen) else v_ego_cluster
    speed_conversion = CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH
    self.speed = max(0.0, v_ego * speed_conversion)
    self.v_ego_raw = max(0.0, float(getattr(car_state, "vEgo", 0.0) or 0.0))

    # 转向灯 / 盲点（carState 字段缺失时按 False 处理）
    self.turn_left = bool(getattr(car_state, "leftBlinker", False))
    self.turn_right = bool(getattr(car_state, "rightBlinker", False))
    self.left_blindspot = bool(getattr(car_state, "leftBlindspot", False))
    self.right_blindspot = bool(getattr(car_state, "rightBlindspot", False))

    # 静止计时器
    now = time.monotonic()
    if self.v_ego_raw < 0.3:
      if self._standstill_since is None:
        self._standstill_since = now
      self.standstill_seconds = now - self._standstill_since
    else:
      self._standstill_since = None
      self.standstill_seconds = 0.0

    # 前车起步提醒：仅在开关开启时维护状态机
    if visual.lead_start_alert:
      lead_present, d_rel, v_rel = False, 0.0, 0.0
      try:
        if self._fresh("radarState"):
          lead = sm["radarState"].leadOne
          # 0.10.x 是 status，1.0 是 present
          lead_present = bool(getattr(lead, "present", False) or getattr(lead, "status", False))
          d_rel = float(getattr(lead, "dRel", 0.0) or 0.0)
          v_rel = float(getattr(lead, "vRel", 0.0) or 0.0)
      except Exception:
        lead_present, d_rel, v_rel = False, 0.0, 0.0
      self.lead_start_active = self._lead_start_alert.update(
        self._frame_dt, self.v_ego_raw, lead_present, d_rel, v_rel)
    else:
      self._lead_start_alert.reset()
      self.lead_start_active = False

    # 校准进度（0.10.x 用 liveCalibration）
    self.cal_status = 1
    self.cal_perc = 100
    try:
      if self._fresh("liveCalibration"):
        cal = sm["liveCalibration"]
        self.cal_status = int(getattr(cal, "calStatus", 1))
        self.cal_perc = int(getattr(cal, "calPerc", 100))
    except Exception:
      self.cal_status, self.cal_perc = 1, 100

    self._dev_lines = self._build_dev_lines()
    self._update_tuning_curve(visual, controls_state)
    self._update_steer_limit_test(visual, car_state)

  def _update_tuning_curve(self, visual, controls_state) -> None:
    """C3-D11：按模式缓存期望/实际两条曲线；关闭时不采样。"""
    mode = int(getattr(visual, "tuning_curve_mode", TUNING_CURVE_OFF) or TUNING_CURVE_OFF)
    if mode != self._tuning_mode:
      self._tuning_mode = mode
      self._tuning_curve.reset(mode)
    if mode == TUNING_CURVE_OFF:
      return
    desired = actual = 0.0
    try:
      if mode == TUNING_CURVE_LAT_ACCEL:
        lateral = getattr(controls_state, "lateralControlState", None)
        torque = getattr(lateral, "torqueState", None) if lateral is not None else None
        if torque is not None:
          desired = float(getattr(torque, "desiredLateralAccel", 0.0) or 0.0)
          actual = float(getattr(torque, "actualLateralAccel", 0.0) or 0.0)
      elif mode == TUNING_CURVE_CURVATURE:
        desired = float(getattr(controls_state, "desiredCurvature", 0.0) or 0.0)
        actual = float(getattr(controls_state, "curvature", 0.0) or 0.0)
    except Exception:
      desired, actual = 0.0, 0.0
    self._tuning_curve.push(desired, actual)

  def _epl_param_put(self, key: str, value, is_bool: bool = False) -> None:
    try:
      params = getattr(ui_state, "params", None)
      if params is None:
        return
      if is_bool:
        params.put_bool(key, bool(value))
      else:
        params.put(key, value)
    except Exception:
      pass

  def _update_steer_limit_test(self, visual, car_state) -> None:
    """C3-D12：车辆静止时只读记录人工左右打方向的极限与速率。"""
    active = bool(getattr(visual, "steer_limit_test", False))
    rounds = int(getattr(visual, "steer_limit_rounds", self._steer_test.rounds_target) or
                 self._steer_test.rounds_target)
    if not active:
      self._steer_test_active = False
      self._steer_test_wait_disable = False
      self._steer_test_status = ""
      self._steer_test.reset(rounds)
      return
    # 报告写完后等参数刷新（ui_state 0.2s 一次）把开关拉回 False，期间不要重开一轮
    if self._steer_test_wait_disable:
      return
    if not self._steer_test_active or rounds != self._steer_test.rounds_target:
      self._steer_test_active = True
      self._steer_test.reset(rounds)
    self._steer_test_status = (f"转向极限测试 {self._steer_test.progress_text()} · 静止人工左右打方向"
                               if self.v_ego_raw < STANDSTILL_MPS else
                               f"转向极限测试 {self._steer_test.progress_text()} · 请停车后操作")
    if self.v_ego_raw >= STANDSTILL_MPS:
      return
    angle = float(getattr(car_state, "steeringAngleDeg", 0.0) or 0.0)
    if self._steer_test.update(angle, self._frame_dt):
      self._epl_param_put(PARAM_STEER_LIMIT_REPORT, self._steer_test.report())
      self._epl_param_put(PARAM_STEER_LIMIT_TEST, False, is_bool=True)
      self._steer_test_active = False
      self._steer_test_wait_disable = True
      self._steer_test_status = ""

  def _build_dev_lines(self) -> list[str]:
    fps = int(round(1.0 / max(self._frame_dt, 1e-3)))
    lines = [f"fps {fps}", f"v {self.speed:.0f}"]
    try:
      cc = ui_state.sm["carControl"]
      lines.append(f"lat {int(bool(getattr(cc, 'latActive', False)))}")
    except Exception:
      pass
    try:
      sd = ui_state.sm["selfdriveState"]
      lines.append(f"acc {int(bool(getattr(sd, 'active', False)))}")
    except Exception:
      pass
    lines.append(f"bsd L{int(self.left_blindspot)} R{int(self.right_blindspot)}")
    return lines

  def _render(self, rect: rl.Rectangle) -> None:
    """Render HUD elements to the screen."""
    visual = getattr(ui_state, "epl_visual", DEFAULT_VISUAL_SETTINGS)
    # Draw the header background
    rl.draw_rectangle_gradient_v(
      int(rect.x),
      int(rect.y),
      int(rect.width),
      UI_CONFIG.header_height,
      COLORS.HEADER_GRADIENT_START,
      COLORS.HEADER_GRADIENT_END,
    )

    if self.is_cruise_available:
      self._draw_set_speed(rect)

    if visual.blindspot_warning:
      self._draw_blindspot(rect)
    self._draw_speed_ring(rect, visual)
    if visual.show_turn_signals:
      self._draw_turn_signals(rect)
    if visual.standstill_timer:
      self._draw_standstill(rect)
    if self.lead_start_active and visual.lead_start_alert:
      self._draw_lead_start_alert(rect)
    self._draw_calibration_overlay(rect)
    self._draw_tuning_curve(rect)
    self._draw_steer_limit_status(rect)
    if visual.dev_ui_pos in (DEV_UI_RIGHT, DEV_UI_RIGHT_BOTTOM):
      self._draw_dev_ui(rect, visual.dev_ui_pos)

    button_x = rect.x + rect.width - UI_CONFIG.border_size - UI_CONFIG.button_size
    button_y = rect.y + UI_CONFIG.border_size
    self._exp_button.render(rl.Rectangle(button_x, button_y, UI_CONFIG.button_size, UI_CONFIG.button_size))

    self._epl_chip.render(rect)

  def user_interacting(self) -> bool:
    return self._exp_button.is_pressed

  def _draw_set_speed(self, rect: rl.Rectangle) -> None:
    """Draw the MAX speed indicator box."""
    set_speed_width = UI_CONFIG.set_speed_width_metric if ui_state.is_metric else UI_CONFIG.set_speed_width_imperial
    x = rect.x + 60 + (UI_CONFIG.set_speed_width_imperial - set_speed_width) // 2
    y = rect.y + 45

    set_speed_rect = rl.Rectangle(x, y, set_speed_width, UI_CONFIG.set_speed_height)
    rl.draw_rectangle_rounded(set_speed_rect, 0.35, 10, COLORS.BLACK_TRANSLUCENT)
    rl.draw_rectangle_rounded_lines_ex(set_speed_rect, 0.35, 10, 6, COLORS.BORDER_TRANSLUCENT)

    max_color = COLORS.GREY
    set_speed_color = COLORS.DARK_GREY
    if self.is_cruise_set:
      set_speed_color = COLORS.WHITE
      if ui_state.status == UIStatus.ENGAGED:
        max_color = COLORS.ENGAGED
      elif ui_state.status == UIStatus.DISENGAGED:
        max_color = COLORS.DISENGAGED
      elif ui_state.status == UIStatus.OVERRIDE:
        max_color = COLORS.OVERRIDE

    max_text = tr("MAX")
    max_text_width = measure_text_cached(self._font_semi_bold, max_text, FONT_SIZES.max_speed).x
    rl.draw_text_ex(
      self._font_semi_bold,
      max_text,
      rl.Vector2(x + (set_speed_width - max_text_width) / 2, y + 27),
      FONT_SIZES.max_speed,
      0,
      max_color,
    )

    set_speed_text = CRUISE_DISABLED_CHAR if not self.is_cruise_set else str(round(self.set_speed))
    speed_text_width = measure_text_cached(self._font_bold, set_speed_text, FONT_SIZES.set_speed).x
    rl.draw_text_ex(
      self._font_bold,
      set_speed_text,
      rl.Vector2(x + (set_speed_width - speed_text_width) / 2, y + 77),
      FONT_SIZES.set_speed,
      0,
      set_speed_color,
    )

  def _draw_speed_ring(self, rect: rl.Rectangle, visual=None) -> None:
    """右下角环形速度表（造型见 design/preview/shots/onroad.png）。"""
    if visual is None:
      visual = getattr(ui_state, "epl_visual", DEFAULT_VISUAL_SETTINGS)
    center, radius = hud_ring_geometry(rect)

    self._speed_ring.max_kmh = 180.0 if ui_state.is_metric else 110.0
    self._speed_ring.update(self.speed, rl.get_frame_time())

    unit = tr("KM/H") if ui_state.is_metric else tr("MPH")
    self._speed_ring.render(center, radius, self._font_bold, self._font_medium, unit=unit, font_size=160,
                            show_value=not visual.hide_speed)
    self._speed_limit_badge.render(center, radius, self._font_bold, metric=ui_state.is_metric,
                                   speed_kph=self.speed)

  def _draw_turn_signals(self, rect: rl.Rectangle) -> None:
    """顶部左右转向灯箭头：跟随 carState 转向灯，约 1.4 Hz 闪烁。"""
    if not (self.turn_left or self.turn_right):
      return
    if (time.monotonic() % 0.7) > 0.45:
      return
    cx = rect.x + rect.width / 2
    y = rect.y + 96
    if self.turn_left:
      x = cx - 76
      pts = [(x - 23, y - 26), (x - 23, y + 26), (x + 24, y)]
      rl.draw_triangle_fan(pts, 3, COLORS.ENGAGED)
    if self.turn_right:
      x = cx + 76
      pts = [(x + 23, y - 26), (x + 23, y + 26), (x - 24, y)]
      rl.draw_triangle_fan(pts, 3, COLORS.ENGAGED)

  def _draw_blindspot(self, rect: rl.Rectangle) -> None:
    """盲点警示：屏幕左右边缘的琥珀色竖条，不遮挡中间行车画面。"""
    side = blindspot_warning_side(self.left_blindspot, self.right_blindspot)
    if side is None:
      return
    bar_w, bar_h = 28, 280
    y = rect.y + (rect.height - bar_h) / 2
    pulse = int(190 + 45 * ((time.monotonic() * 2.5) % 1.0))
    color = rl.Color(255, 176, 32, pulse)
    if side in ("left", "both"):
      bar = rl.Rectangle(rect.x + 24, y, bar_w, bar_h)
      rl.draw_rectangle_rounded(bar, 1.0, 12, color)
    if side in ("right", "both"):
      bar = rl.Rectangle(rect.x + rect.width - 24 - bar_w, y, bar_w, bar_h)
      rl.draw_rectangle_rounded(bar, 1.0, 12, color)

  def _draw_standstill(self, rect: rl.Rectangle) -> None:
    """静止计时：速度环上方的小胶囊。"""
    if self._standstill_since is None:
      return
    text = standstill_text(self.standstill_seconds)
    size = measure_text_cached(self._font_medium, text, 30)
    center, radius = hud_ring_geometry(rect)
    pill_w = size.x + 40
    pill_h = 52
    x = center.x - pill_w / 2
    y = center.y - radius - 72
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, pill_w, pill_h), 1.0, 12, COLORS.OVERLAY_BG)
    rl.draw_text_ex(self._font_medium, text, rl.Vector2(x + 20, y + (pill_h - size.y) / 2),
                    30, 0, COLORS.WHITE)

  def _draw_lead_start_alert(self, rect: rl.Rectangle) -> None:
    """前车起步提醒：顶部中央琥珀色胶囊。"""
    text = "前车起步 ↑"
    size = measure_text_cached(self._font_semi_bold, text, 38)
    pad_x, pad_y = 28, 14
    pill_w = size.x + pad_x * 2
    pill_h = size.y + pad_y * 2
    x = rect.x + (rect.width - pill_w) / 2
    y = rect.y + 190
    pill = rl.Rectangle(x, y, pill_w, pill_h)
    rl.draw_rectangle_rounded(pill, 0.8, 12, COLORS.OVERLAY_BG)
    rl.draw_rectangle_rounded_lines_ex(pill, 0.8, 12, 3, COLORS.WARNING)
    rl.draw_text_ex(self._font_semi_bold, text, rl.Vector2(x + pad_x, y + pad_y), 38, 0, COLORS.WARNING)

  def _draw_calibration_overlay(self, rect: rl.Rectangle) -> None:
    """校准进度提示：未校准且 calPerc<100% 时自动显示，无需开关。"""
    text = calibration_overlay_text(self.cal_status, self.cal_perc, self.speed, metric=ui_state.is_metric)
    if not text:
      return
    size = measure_text_cached(self._font_semi_bold, text, 32)
    pad_x, pad_y = 26, 12
    pill_w = size.x + pad_x * 2
    pill_h = size.y + pad_y * 2
    x = rect.x + (rect.width - pill_w) / 2
    y = rect.y + 318
    pill = rl.Rectangle(x, y, pill_w, pill_h)
    rl.draw_rectangle_rounded(pill, 0.8, 12, COLORS.OVERLAY_BG)
    rl.draw_rectangle_rounded_lines_ex(pill, 0.8, 12, 2, COLORS.WARNING)
    rl.draw_text_ex(self._font_semi_bold, text, rl.Vector2(x + pad_x, y + pad_y), 32, 0, COLORS.WHITE)

  def _draw_tuning_curve(self, rect: rl.Rectangle) -> None:
    """调参曲线小面板：橙=期望，绿=实际；关闭或样本不足时不画。"""
    mode = self._tuning_mode
    if mode == TUNING_CURVE_OFF or len(self._tuning_curve) < 2:
      return
    w, h = 440, 250
    x = rect.x + 40
    y = rect.y + rect.height - h - 40
    pad = 14
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), 0.12, 12, COLORS.OVERLAY_BG)
    rl.draw_text_ex(self._font_medium, tr("调参曲线") + " · " + tr(mode_label(mode)),
                    rl.Vector2(x + pad, y + 12), 24, 0, COLORS.WHITE)
    rl.draw_text_ex(self._font_medium, tr("期望"), rl.Vector2(x + w - 132, y + 12), 22, 0, COLORS.WARNING)
    rl.draw_text_ex(self._font_medium, tr("实际"), rl.Vector2(x + w - 72, y + 12), 22, 0, COLORS.ENGAGED)
    gx, gy = x + pad, y + 52
    gw, gh = w - pad * 2, h - 52 - 16
    rl.draw_line(rl.Vector2(gx, gy + gh / 2), rl.Vector2(gx + gw, gy + gh / 2), COLORS.DARK_GREY)

    def _pt(p: tuple[float, float]) -> rl.Vector2:
      return rl.Vector2(gx + p[0] * gw, gy + p[1] * gh)

    for pts, color in zip(self._tuning_curve.normalized(), (COLORS.WARNING, COLORS.ENGAGED)):
      for i in range(1, len(pts)):
        rl.draw_line(_pt(pts[i - 1]), _pt(pts[i]), color)

  def _draw_steer_limit_status(self, rect: rl.Rectangle) -> None:
    if not self._steer_test_active or not self._steer_test_status:
      return
    font_size = 26
    tw = measure_text_cached(self._font_medium, self._steer_test_status, font_size).x
    x = rect.x + 60
    y = rect.y + 56
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, tw + 32, 56), 0.3, 10, COLORS.OVERLAY_BG)
    rl.draw_text_ex(self._font_medium, self._steer_test_status,
                    rl.Vector2(x + 16, y + (56 - font_size) / 2 - 2), font_size, 0, COLORS.WHITE)

  def _draw_dev_ui(self, rect: rl.Rectangle, pos: int) -> None:
    """开发人员 UI：右侧 / 右侧+下方的小状态块。"""
    lines = self._dev_lines
    if not lines:
      return
    font_size, line_h, pad = 26, 34, 16
    max_w = max(measure_text_cached(self._font_medium, line, font_size).x for line in lines)
    box_w = max_w + pad * 2
    box_h = len(lines) * line_h + pad * 2

    def draw_block(x: float, y: float) -> None:
      rl.draw_rectangle_rounded(rl.Rectangle(x, y, box_w, box_h), 0.25, 12, COLORS.OVERLAY_BG)
      for i, line in enumerate(lines):
        rl.draw_text_ex(self._font_medium, line, rl.Vector2(x + pad, y + pad + i * line_h),
                        font_size, 0, COLORS.WHITE)

    draw_block(rect.x + rect.width - box_w - 40, rect.y + 330)
    if pos == DEV_UI_RIGHT_BOTTOM:
      draw_block(rect.x + 60, rect.y + rect.height - box_h - 60)
