"""C3-R10 扭矩横向自定义参数纯逻辑（P2-8）。

对应 sunnypilot 的：
  - TorqueEstimatorExt / live_torque_policy
  - LatControlTorqueExtOverride
  - TorqueLateralControlSettings / TorqueLateralControlCustomParams

所有函数不依赖 openpilot 运行时，方便单测；默认全部关闭时与官方行为一致。
参数键与 sunnypilot 保持同名，值范围按 C3 UI 的固定缩放（×100）处理：
  - TorqueParamsOverrideLatAccelFactor: 0.01 ~ 5.00 m/s²（默认 2.50）
  - TorqueParamsOverrideFriction:       0.01 ~ 1.00（默认 0.10）
"""

from __future__ import annotations

import math

# 参数键（与 sunnypilot common/params_keys.h 同名）
CUSTOM_TORQUE_PARAMS = "CustomTorqueParams"
LIVE_TORQUE_PARAMS_TOGGLE = "LiveTorqueParamsToggle"
LIVE_TORQUE_PARAMS_RELAXED = "LiveTorqueParamsRelaxedToggle"
TORQUE_PARAMS_OVERRIDE_ENABLED = "TorqueParamsOverrideEnabled"
TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR = "TorqueParamsOverrideLatAccelFactor"
TORQUE_PARAMS_OVERRIDE_FRICTION = "TorqueParamsOverrideFriction"
ENFORCE_TORQUE_CONTROL = "EnforceTorqueControl"

# 与 C3 OptionControlSP 的 {min, max} 与 scale_float=true 一致（单位 0.01）
LAT_ACCEL_FACTOR_MIN_SCALED = 1
LAT_ACCEL_FACTOR_MAX_SCALED = 500
DEFAULT_LAT_ACCEL_FACTOR_SCALED = 250
FRICTION_MIN_SCALED = 1
FRICTION_MAX_SCALED = 100
DEFAULT_FRICTION_SCALED = 10

# sunnypilot: live_torque_policy.MAX_LATERAL_BIAS
MAX_LATERAL_BIAS = 0.5

# sunnypilot: torqued_ext.RELAXED_MIN_BUCKET_POINTS
RELAXED_MIN_BUCKET_POINTS = (1, 200, 300, 500, 500, 300, 200, 1)

# sunnypilot: selfdrive/controls/lib/latcontrol_torque_ext_override.py
OVERRIDE_UPDATE_FRAMES = 300

# sunnypilot: PARAMS_UPDATE_PERIOD = 3s
PARAMS_UPDATE_PERIOD = 3.0


def _raw_to_str(raw) -> str:
  if raw is None:
    return ""
  if isinstance(raw, (bytes, bytearray)):
    return raw.decode("utf-8", "replace").strip()
  return str(raw).strip()


def safe_bool_param(params, key: str, default: bool = False) -> bool:
  """读取 BOOL 参数，缺失/损坏时回退默认值。"""
  try:
    return bool(params.get_bool(key))
  except Exception:
    try:
      raw = _raw_to_str(params.get(key))
    except Exception:
      return default
    if not raw:
      return default
    return raw.lower() not in ("0", "false", "no", "off")


def safe_float_param(params, key: str, default: float) -> float:
  """读取 FLOAT 参数；非有限/损坏时回退默认值。"""
  try:
    raw = _raw_to_str(params.get(key))
    if not raw:
      return float(default)
    value = float(raw)
    return value if math.isfinite(value) else float(default)
  except Exception:
    return float(default)


def param_scaled(params, key: str, low: int, high: int, default_scaled: int) -> int:
  """把参数读成 ×100 整数并夹紧到 [low, high]。"""
  value = safe_float_param(params, key, default_scaled / 100.0)
  scaled = int(round(value * 100.0))
  return max(low, min(high, scaled))


def lat_accel_factor_scaled(params) -> int:
  return param_scaled(params, TORQUE_PARAMS_OVERRIDE_LAT_ACCEL_FACTOR,
                      LAT_ACCEL_FACTOR_MIN_SCALED, LAT_ACCEL_FACTOR_MAX_SCALED,
                      DEFAULT_LAT_ACCEL_FACTOR_SCALED)


def friction_scaled(params) -> int:
  return param_scaled(params, TORQUE_PARAMS_OVERRIDE_FRICTION,
                      FRICTION_MIN_SCALED, FRICTION_MAX_SCALED,
                      DEFAULT_FRICTION_SCALED)


def scaled_to_float(scaled: int) -> float:
  return round(int(scaled) / 100.0, 2)


def format_scaled(scaled: int) -> str:
  return f"{scaled_to_float(scaled):.2f}"


def write_scaled_param(params, key: str, low: int, high: int, scaled: int) -> int:
  """写回 ×100 参数（固定两位小数字符串），返回夹紧后的整数值。"""
  clamped = max(low, min(high, int(scaled)))
  params.put(key, format_scaled(clamped))
  return clamped


def override_lat_accel_factor(params) -> float:
  return scaled_to_float(lat_accel_factor_scaled(params))


def override_friction(params) -> float:
  return scaled_to_float(friction_scaled(params))


def learning_requested(live_toggle: bool, override_enabled: bool) -> bool:
  """sunnypilot live_torque_policy.learning_requested：手动覆盖优先，关闭自学习。"""
  return bool(live_toggle) and not bool(override_enabled)


def learning_values_valid(values, baseline) -> bool:
  """sunnypilot live_torque_policy.learning_values_valid 的逐位移植。"""
  try:
    factor, offset, friction = (float(v) for v in values)
    base_factor, _, base_friction = (float(v) for v in baseline)
    return bool(
      all(math.isfinite(v) for v in (factor, offset, friction, base_factor, base_friction))
      and base_factor > 0
      and base_friction >= 0
      and 0.5 * base_factor <= factor <= 2.0 * base_factor
      and abs(offset) <= MAX_LATERAL_BIAS
      and 0 <= friction <= max(0.5, 5.0 * base_friction)
    )
  except (TypeError, ValueError, OverflowError):
    return False


def custom_estimator_baseline(enforce_enabled: bool, custom_enabled: bool, params,
                              base_lat_accel_factor: float, base_friction: float) -> tuple[float, float]:
  """sunnypilot torqued_ext.initialize_custom_params 的离线初值选择。

  只有 EnforceTorqueControl 与 CustomTorqueParams 同时开启时，才用自定义值
  替换 torqued 的离线基准；否则保持原车 CarParams 标定。
  """
  if enforce_enabled and custom_enabled:
    return override_lat_accel_factor(params), override_friction(params)
  return float(base_lat_accel_factor), float(base_friction)


def custom_sanity_bounds(enforce_enabled: bool, relaxed_enabled: bool, decimated: bool,
                         default_factor_sanity: float, default_friction_sanity: float) -> tuple[float, float]:
  """sunnypilot TorqueEstimatorExt 的宽松边界；默认关闭时返回原值。"""
  if enforce_enabled and relaxed_enabled:
    return (0.5 if decimated else 1.0), (0.8 if decimated else 1.0)
  return float(default_factor_sanity), float(default_friction_sanity)


def relaxed_bucket_points(decimated: bool) -> list[float]:
  return [p / (10 if decimated else 1) for p in RELAXED_MIN_BUCKET_POINTS]


class LiveTorqueGuard:
  """自学习参数的选择与回退策略。

  - Self-Tune 开且 Manual Real-Time Tuning 关，且消息有效并通过安全检查：
    使用学习值；
  - 否则若正在使用学习值，回退到 baseline 并重置横向 PID；
  - 其它情况不改动控制器（保持静态/覆盖值）。
  """

  def __init__(self, baseline):
    self.baseline = tuple(float(v) for v in baseline)
    self.using_live = False

  def select(self, params, message, valid: bool) -> tuple[str, tuple[float, float, float] | None]:
    try:
      requested = learning_requested(
        safe_bool_param(params, LIVE_TORQUE_PARAMS_TOGGLE),
        safe_bool_param(params, TORQUE_PARAMS_OVERRIDE_ENABLED),
      )
      if (requested and valid and bool(getattr(message, "useParams", False))
          and bool(getattr(message, "liveValid", False))):
        candidate = (
          float(message.latAccelFactorFiltered),
          float(message.latAccelOffsetFiltered),
          float(message.frictionCoefficientFiltered),
        )
        if learning_values_valid(candidate, self.baseline):
          self.using_live = True
          return "live", candidate
    except (AttributeError, TypeError, ValueError):
      pass

    if self.using_live:
      self.using_live = False
      return "baseline", self.baseline
    return "static", None

  def apply(self, controller, params, message, valid: bool) -> str:
    mode, values = self.select(params, message, valid)
    if mode == "live" and values is not None:
      controller.update_live_torque_params(*values)
      return "live"
    if mode == "baseline" and values is not None:
      controller.update_live_torque_params(*values)
      try:
        controller.pid.reset()
      except Exception:
        pass
      return "static"
    return "static"


class TorqueOverride:
  """sunnypilot LatControlTorqueExtOverride 的实时覆盖。

  EnforceTorqueControl 只在初始化时读取（与源码一致）；每 OVERRIDE_UPDATE_FRAMES
  帧重读 TorqueParamsOverrideEnabled。启用时写入固定的 LAF / friction；关闭时
  恢复 baseline 的 LAF / friction（比源码更安全，避免覆盖值在关闭后残留）。
  """

  def __init__(self, params, baseline, enforce_enabled: bool | None = None,
               update_frames: int = OVERRIDE_UPDATE_FRAMES):
    self.params = params
    self.baseline = tuple(float(v) for v in baseline)
    self.enforce_enabled = (safe_bool_param(params, ENFORCE_TORQUE_CONTROL)
                            if enforce_enabled is None else bool(enforce_enabled))
    self.enabled = safe_bool_param(params, TORQUE_PARAMS_OVERRIDE_ENABLED)
    self.update_frames = max(1, int(update_frames))
    self.frame = -1
    self.active = False

  def step(self, torque_params) -> bool:
    if not self.enforce_enabled:
      return False

    self.frame += 1
    if self.frame % self.update_frames != 0:
      return False

    enabled = safe_bool_param(self.params, TORQUE_PARAMS_OVERRIDE_ENABLED)
    self.enabled = enabled
    if enabled:
      torque_params.latAccelFactor = override_lat_accel_factor(self.params)
      torque_params.friction = override_friction(self.params)
      self.active = True
      return True

    if self.active:
      torque_params.latAccelFactor = self.baseline[0]
      torque_params.friction = self.baseline[2]
      self.active = False
      return True
    return False
