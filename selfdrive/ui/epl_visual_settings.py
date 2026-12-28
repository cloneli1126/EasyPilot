"""视觉设置的参数键、默认值与纯逻辑（不依赖 raylib / openpilot，方便单测）。

对应 docs/28 的 P0 视觉类设置：
  P0-1 视觉设置基础包（转向灯 / 隐藏车速 / 真实速度 / 追踪车辆数据 / 开发人员 UI）
  P0-2 视觉氛围包（Tesla 彩虹 / 静止计时器 / 前车起步提醒）
  P0-3 独立盲点警示
  P0-6 HUD 校准进度提示

设计约束：
  * 所有开关默认关闭；关闭时 HUD / 模型渲染结果与改造前一致。
  * 这里只放纯函数和小状态机，实际绘制在 hud_renderer / model_renderer /
    设置页 visuals.py 里。
  * ui_state.update_params() 每 0.2 s 调 read_visual_settings() 刷新一次，
    HUD / ModelRenderer 通过 ui_state.epl_visual 读取（getattr 兜底默认值）。
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

# ---------------------------------------------------------------- 参数键
# 需与 params_keys.h 里注册的字符串完全一致
PARAM_SHOW_TURN_SIGNALS = "EplShowTurnSignals"
PARAM_HIDE_SPEED = "EplHideSpeed"
PARAM_SHOW_TRUE_SPEED = "EplShowTrueSpeed"
PARAM_LEAD_DATA_MODE = "EplLeadDataMode"
PARAM_DEV_UI_POS = "EplDevUiPos"
PARAM_BLINDSPOT_WARNING = "EplBlindspotWarning"
PARAM_RAINBOW_MODE = "EplRainbowMode"
PARAM_STANDSTILL_TIMER = "EplStandstillTimer"
PARAM_LEAD_START_ALERT = "EplLeadStartAlert"
PARAM_DISABLE_GPS_ALERT = "EplDisableNoGpsAlert"
PARAM_HIGH_QUALITY_VIDEO = "EplHighQualityVideo"
PARAM_SPEED_LIMIT_OFFSET = "EplSpeedLimitOffset"
PARAM_SPEED_LIMIT_ALERT = "EplSpeedLimitAlert"
PARAM_SPEED_LIMIT_CRUISE = "EplSpeedLimitCruise"
# P2-7 调试增强（C3-D08/10/11/12）：全部默认关闭
PARAM_SHOW_ADVANCED_CONTROLS = "EplShowAdvancedControls"
PARAM_TUNING_CURVE_MODE = "EplTuningCurveMode"
PARAM_STEER_LIMIT_TEST = "EplSteerLimitTest"
PARAM_STEER_LIMIT_ROUNDS = "EplSteerLimitRounds"
PARAM_STEER_LIMIT_REPORT = "EplSteerLimitReport"

# 调参曲线模式：0 关闭 / 1 横向加速度（期望 vs 实际）/ 2 曲率（期望 vs 实际）
TUNING_CURVE_OFF = 0
TUNING_CURVE_MAX = 2

# 转向极限测试轮数（设置页预设 5/10/20，参数允许更宽再夹紧）
STEER_LIMIT_ROUNDS_MIN = 1
STEER_LIMIT_ROUNDS_MAX = 50
STEER_LIMIT_ROUNDS_DEFAULT = 10

# 限速偏移（km/h）：默认 0；UI 预设 -10/-5/0/+5/+10，参数允许更宽再夹紧
SPEED_LIMIT_OFFSET_MIN = -20
SPEED_LIMIT_OFFSET_MAX = 20
SPEED_LIMIT_OFFSET_PRESETS = (-10, -5, 0, 5, 10)
SPEED_LIMIT_OFFSET_LABELS = ("-10", "-5", "0", "+5", "+10")
# 超过有效限速多少 km/h 才判超速（避免 GPS/车速微小波动一直闪红）
OVERSPEED_MARGIN_KPH = 2.0
MPH_PER_KPH = 0.621371

# 追踪车辆数据：关 / 距离 / 速度 / 时间 / 全部
LEAD_DATA_OFF = 0
LEAD_DATA_DISTANCE = 1
LEAD_DATA_SPEED = 2
LEAD_DATA_TIME = 3
LEAD_DATA_ALL = 4
LEAD_DATA_MAX = LEAD_DATA_ALL
LEAD_DATA_LABELS = ("关", "距离", "速度", "时间", "全部")

# 开发人员 UI：关 / 右侧 / 右&下
DEV_UI_OFF = 0
DEV_UI_RIGHT = 1
DEV_UI_RIGHT_BOTTOM = 2
DEV_UI_MAX = DEV_UI_RIGHT_BOTTOM
DEV_UI_LABELS = ("关", "右侧", "右&下")

# 校准目标速度：公制 24 km/h，英制 15 mph（与 c3 截图一致）
CALIB_MIN_SPEED_KMH = 24.0
CALIB_MIN_SPEED_MPH = 15.0

M_TO_FT = 3.280839895
MS_TO_KPH = 3.6
MS_TO_MPH = 2.2369362920544


def _as_bool(value) -> bool:
  if value is None:
    return False
  if isinstance(value, (bytes, bytearray)):
    return value.decode("utf-8", "replace").strip().lower() in ("1", "true", "yes", "on")
  if isinstance(value, str):
    return value.strip().lower() in ("1", "true", "yes", "on")
  return bool(value)


def _as_int(value, default: int = 0) -> int:
  if value is None:
    return default
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("ascii", "ignore")
  try:
    return int(float(str(value).strip() or default))
  except (TypeError, ValueError):
    return default


def _clamp_int(value, lo: int, hi: int) -> int:
  try:
    v = int(value)
  except (TypeError, ValueError):
    v = lo
  return lo if v < lo else (hi if v > hi else v)


@dataclass(frozen=True)
class VisualSettings:
  show_turn_signals: bool = False
  hide_speed: bool = False
  show_true_speed: bool = False
  lead_data_mode: int = LEAD_DATA_OFF
  dev_ui_pos: int = DEV_UI_OFF
  blindspot_warning: bool = False
  rainbow_mode: bool = False
  standstill_timer: bool = False
  lead_start_alert: bool = False
  disable_gps_alert: bool = False
  high_quality_video: bool = False
  speed_limit_offset_kph: int = 0
  speed_limit_alert: bool = False
  speed_limit_cruise: bool = False
  # P2-7 调试增强
  tuning_curve_mode: int = TUNING_CURVE_OFF
  steer_limit_test: bool = False
  steer_limit_rounds: int = STEER_LIMIT_ROUNDS_DEFAULT


DEFAULT_VISUAL_SETTINGS = VisualSettings()


def read_visual_settings(params) -> VisualSettings:
  """从 Params 读全部视觉设置；任何键缺失/类型异常都退回关闭默认值。"""
  def get(key):
    try:
      return params.get(key)
    except Exception:
      return None

  def get_bool(key) -> bool:
    try:
      return bool(params.get_bool(key))
    except Exception:
      return _as_bool(get(key))

  return VisualSettings(
    show_turn_signals=get_bool(PARAM_SHOW_TURN_SIGNALS),
    hide_speed=get_bool(PARAM_HIDE_SPEED),
    show_true_speed=get_bool(PARAM_SHOW_TRUE_SPEED),
    lead_data_mode=_clamp_int(_as_int(get(PARAM_LEAD_DATA_MODE)), LEAD_DATA_OFF, LEAD_DATA_MAX),
    dev_ui_pos=_clamp_int(_as_int(get(PARAM_DEV_UI_POS)), DEV_UI_OFF, DEV_UI_MAX),
    blindspot_warning=get_bool(PARAM_BLINDSPOT_WARNING),
    rainbow_mode=get_bool(PARAM_RAINBOW_MODE),
    standstill_timer=get_bool(PARAM_STANDSTILL_TIMER),
    lead_start_alert=get_bool(PARAM_LEAD_START_ALERT),
    disable_gps_alert=get_bool(PARAM_DISABLE_GPS_ALERT),
    high_quality_video=get_bool(PARAM_HIGH_QUALITY_VIDEO),
    speed_limit_offset_kph=_clamp_int(_as_int(get(PARAM_SPEED_LIMIT_OFFSET)),
                                      SPEED_LIMIT_OFFSET_MIN, SPEED_LIMIT_OFFSET_MAX),
    speed_limit_alert=get_bool(PARAM_SPEED_LIMIT_ALERT),
    speed_limit_cruise=get_bool(PARAM_SPEED_LIMIT_CRUISE),
    tuning_curve_mode=_clamp_int(_as_int(get(PARAM_TUNING_CURVE_MODE)),
                                 TUNING_CURVE_OFF, TUNING_CURVE_MAX),
    steer_limit_test=get_bool(PARAM_STEER_LIMIT_TEST),
    steer_limit_rounds=_clamp_int(_as_int(get(PARAM_STEER_LIMIT_ROUNDS), STEER_LIMIT_ROUNDS_DEFAULT),
                                  STEER_LIMIT_ROUNDS_MIN, STEER_LIMIT_ROUNDS_MAX),
  )


# ---------------------------------------------------------------- 限速偏移 / 超速提醒

def effective_speed_limit_kph(limit_kph, offset_kph=0) -> int:
  """原车限速 + 用户偏移；未知限速（<=0）返回 0。"""
  limit = _clamp_int(limit_kph, 0, 1000)
  if limit <= 0:
    return 0
  offset = _clamp_int(offset_kph, SPEED_LIMIT_OFFSET_MIN, SPEED_LIMIT_OFFSET_MAX)
  # 偏移后不能小于 0（例如 5 km/h 限速 + -10 => 0，视作无有效限速）
  return max(0, limit + offset)


def speed_limit_text(limit_kph, offset_kph=0, metric: bool = True) -> str:
  """限速圆标文字；未知/调整后为 0 返回空串。"""
  eff = effective_speed_limit_kph(limit_kph, offset_kph)
  if eff <= 0:
    return ""
  if metric:
    return str(int(eff))
  return str(int(round(eff * MPH_PER_KPH)))


def speed_limit_overspeed(speed_kph, limit_kph, offset_kph=0,
                          alert_enabled: bool = False) -> bool:
  """当前速度是否超过「限速 + 偏移 + 2 km/h」；提醒关闭或限速未知返回 False。"""
  if not alert_enabled:
    return False
  eff = effective_speed_limit_kph(limit_kph, offset_kph)
  if eff <= 0:
    return False
  try:
    speed = float(speed_kph)
  except (TypeError, ValueError):
    return False
  return speed > eff + OVERSPEED_MARGIN_KPH


def speed_limit_offset_index(offset_kph) -> int:
  """参数值 -> 设置页分段控件下标（就近吸附到预设）。"""
  value = _clamp_int(offset_kph, SPEED_LIMIT_OFFSET_MIN, SPEED_LIMIT_OFFSET_MAX)
  return min(range(len(SPEED_LIMIT_OFFSET_PRESETS)),
             key=lambda i: abs(SPEED_LIMIT_OFFSET_PRESETS[i] - value))


# ---------------------------------------------------------------- 追踪车辆数据

def lead_data_text(mode: int, d_rel_m: float, v_rel_ms: float = 0.0,
                   v_ego_ms: float = 0.0, metric: bool = True) -> str:
  """追踪车辆下方的小字。mode=0 或无有效距离返回空串。

  - 距离：米（英制 ft），四舍五入到整数
  - 速度：相对速度（前车 - 本车），带符号；英制 mph
  - 时间：车距时距 d_rel / v_ego，本车静止时不显示（避免除零/无穷大）
  - 全部：上面三项用 " · " 连接
  """
  mode = _clamp_int(mode, LEAD_DATA_OFF, LEAD_DATA_MAX)
  if mode == LEAD_DATA_OFF:
    return ""
  try:
    d_rel = float(d_rel_m)
    v_rel = float(v_rel_ms)
    v_ego = max(0.0, float(v_ego_ms))
  except (TypeError, ValueError):
    return ""
  if d_rel < 0.0:
    return ""

  parts: list[str] = []
  if mode in (LEAD_DATA_DISTANCE, LEAD_DATA_ALL):
    if metric:
      parts.append(f"{d_rel:.0f} m")
    else:
      parts.append(f"{d_rel * M_TO_FT:.0f} ft")
  if mode in (LEAD_DATA_SPEED, LEAD_DATA_ALL):
    if metric:
      parts.append(f"{v_rel * MS_TO_KPH:+.0f} km/h")
    else:
      parts.append(f"{v_rel * MS_TO_MPH:+.0f} mph")
  if mode in (LEAD_DATA_TIME, LEAD_DATA_ALL):
    if v_ego > 0.3:
      parts.append(f"{d_rel / v_ego:.1f} s")
  return " · ".join(parts)


# ---------------------------------------------------------------- 彩虹模式

def rainbow_lane_color(t: float, index: int = 0, alpha: float = 0.7) -> tuple[int, int, int, int]:
  """车道线彩虹色。t 秒、index 车道线序号 -> (r, g, b, a)。

  色相随时间匀速旋转（约 7 秒转一圈），相邻车道线错开 1/5 圈，保证同屏多条线不同色。
  """
  hue = (float(t) * 0.15 + int(index) * 0.2) % 1.0
  r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
  a = max(0.0, min(1.0, float(alpha)))
  return int(r * 255), int(g * 255), int(b * 255), int(a * 255)


# ---------------------------------------------------------------- 盲点 / 静止

def blindspot_warning_side(left: bool, right: bool) -> str | None:
  """返回 "left" / "right" / "both" / None，决定 HUD 在哪些边缘画警示条。"""
  if left and right:
    return "both"
  if left:
    return "left"
  if right:
    return "right"
  return None


def format_mmss(seconds: float) -> str:
  """秒 -> mm:ss（负值按 0，超过 99 分钟继续累加分钟）。"""
  total = int(max(0.0, float(seconds)))
  return f"{total // 60:02d}:{total % 60:02d}"


def standstill_text(elapsed_s: float) -> str:
  return f"静止 {format_mmss(elapsed_s)}"


# ---------------------------------------------------------------- 校准进度

CAL_STATUS_UNCALIBRATED = 0
CAL_STATUS_CALIBRATED = 1
CAL_STATUS_INVALID = 2
CAL_STATUS_RECALIBRATING = 3


def calibration_overlay_text(cal_status: int, cal_perc: int, speed_kmh: float,
                             metric: bool = True) -> str:
  """HUD 校准提示文案；已校准/无效状态返回空串（不画）。"""
  status = _clamp_int(cal_status, CAL_STATUS_UNCALIBRATED, CAL_STATUS_RECALIBRATING)
  if status not in (CAL_STATUS_UNCALIBRATED, CAL_STATUS_RECALIBRATING):
    return ""
  pct = max(0, min(100, _clamp_int(cal_perc, 0, 100)))
  min_speed = CALIB_MIN_SPEED_KMH if metric else CALIB_MIN_SPEED_MPH
  unit = "km/h" if metric else "mph"
  text = f"校准进行中：{pct}%"
  try:
    speed = float(speed_kmh)
  except (TypeError, ValueError):
    speed = 0.0
  if speed < min_speed:
    text += f" / 车速需高于 {min_speed:.0f} {unit}"
  return text


# ---------------------------------------------------------------- 前车起步提醒

class LeadStartAlert:
  """前车起步提醒状态机（纯逻辑，可单测）。

  条件：
    * 本车静止（v_ego < 0.5 m/s）且 detection 到前车时记录最小车距；
    * 车距比最小车距增加 >= move_dist_m，或前车相对速度 v_rel >= move_speed_ms
      （v_rel = 前车速度 - 本车速度）→ 触发提醒；
    * 提醒保持 hold_s 秒，或本车起步（v_ego > 1.5 m/s）立即清除；
    * 前车丢失只重置锚点，不会误触发。
  """

  def __init__(self, hold_s: float = 4.0, move_dist_m: float = 1.5,
               move_speed_ms: float = 0.8, stop_speed_ms: float = 0.5,
               resume_speed_ms: float = 1.5):
    self.hold_s = max(0.0, float(hold_s))
    self.move_dist_m = max(0.1, float(move_dist_m))
    self.move_speed_ms = max(0.1, float(move_speed_ms))
    self.stop_speed_ms = max(0.0, float(stop_speed_ms))
    self.resume_speed_ms = max(self.stop_speed_ms, float(resume_speed_ms))
    self.active = False
    self._hold_left = 0.0
    self._min_d: float | None = None

  def reset(self) -> None:
    self.active = False
    self._hold_left = 0.0
    self._min_d = None

  def update(self, dt: float, v_ego_ms: float, lead_present: bool,
             d_rel_m: float = 0.0, v_rel_ms: float = 0.0) -> bool:
    """喂一帧，返回当前是否应该显示「前车起步」。"""
    try:
      dt = max(0.0, float(dt))
      v_ego = max(0.0, float(v_ego_ms))
    except (TypeError, ValueError):
      return False

    if v_ego > self.resume_speed_ms:
      self.active = False
      self._hold_left = 0.0
      self._min_d = None
      return False

    if self._hold_left > 0.0:
      self._hold_left -= dt
      if self._hold_left <= 0.0:
        self.active = False

    stopped = v_ego < self.stop_speed_ms
    if stopped and lead_present:
      try:
        d_rel = max(0.0, float(d_rel_m))
        v_rel = float(v_rel_ms)
      except (TypeError, ValueError):
        d_rel, v_rel = 0.0, 0.0
      if self._min_d is None or d_rel < self._min_d:
        self._min_d = d_rel
      if (d_rel - self._min_d >= self.move_dist_m) or (v_rel >= self.move_speed_ms):
        self.active = True
        self._hold_left = self.hold_s
        # 重新锚定，避免同一段位移在保持期内每帧重复触发、永远不消失
        self._min_d = d_rel
    elif not lead_present:
      self._min_d = None

    return self.active
