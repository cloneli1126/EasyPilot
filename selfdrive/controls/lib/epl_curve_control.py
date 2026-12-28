"""弯道居中增强 / 弯道减速倍数（docs/28 P2-3，纯逻辑，不依赖 openpilot / cereal）。

对应 c3 的「弯道居中增强」「弯道减速倍数调整」，两项都默认关闭：

  * 弯道居中增强 `EplCurveCenteringMode`（0 关 / 1 标准 / 2 强）：
    在 latcontrol_torque 里，当 |desired_curvature| 超过 CURVATURE_START 后线性加权，
    在 CURVATURE_FULL 时把反馈项（P+I+D）放大到 GAIN 倍（标准 1.25 / 强 1.5）；
    前馈、摩擦补偿不动，直道（曲率低于阈值）完全不变。
  * 弯道减速倍数 `EplCurveSpeedFactor`（INT，0 关 / 50 / 75 / 100 / 125，单位 %）：
    按参考横向加速度 REF_LATERAL_ACCEL 算弯道限速
    `v_curve = sqrt(REF_LATERAL_ACCEL / |k|) * factor%`，
    在 longitudinal_planner 里取 `v_cruise = min(v_cruise, v_curve)`；
    曲率小于 CURVATURE_MIN 的直道不设上限。0 = 关闭。

默认关闭时：centering_gain 恒 1.0（P+I+D 逐位不变），curve_speed_limit_kph 恒 0
（v_cruise 不变），与官方行为一致。只改 openpilot 侧输出，不写 CAN。
"""

from __future__ import annotations

import math

PARAM_CENTERING_MODE = "EplCurveCenteringMode"
PARAM_CURVE_SPEED_FACTOR = "EplCurveSpeedFactor"

CENTERING_LABELS = ("关", "标准", "强")
CENTERING_GAINS = (1.0, 1.25, 1.5)
CENTERING_MAX = 2

# 曲率阈值 (1/m)：0.002 ≈ R500m 开始加强，0.01 ≈ R100m 达到满增益
CURVATURE_START = 0.002
CURVATURE_FULL = 0.01

CURVE_SPEED_OPTIONS = (0, 50, 75, 100, 125)
CURVE_SPEED_LABELS = ("关", "50%", "75%", "100%", "125%")
CURVE_SPEED_FACTOR_MIN = 0
CURVE_SPEED_FACTOR_MAX = 150
REF_LATERAL_ACCEL = 2.5   # m/s²，参考舒适横向加速度（官方 clip 上限为 3.0）
CURVATURE_MIN = 0.0005    # 更小的曲率不触发弯道限速

READ_EVERY = 100


def _as_int(value, default: int = 0) -> int:
  if value is None:
    return default
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("ascii", "ignore")
  try:
    return int(float(str(value).strip() or default))
  except (TypeError, ValueError):
    return default


def _clamp(value: int, lo: int, hi: int) -> int:
  return lo if value < lo else (hi if value > hi else value)


def clamp_centering_mode(value) -> int:
  return _clamp(_as_int(value, 0), 0, CENTERING_MAX)


def clamp_curve_speed_factor(value) -> int:
  return _clamp(_as_int(value, 0), CURVE_SPEED_FACTOR_MIN, CURVE_SPEED_FACTOR_MAX)


def read_config(params) -> tuple[int, int]:
  """读 Params -> (centering_mode, curve_speed_factor)；异常 / 缺失回落 (0, 0)。"""
  def get(key):
    try:
      return params.get(key)
    except Exception:
      return None

  return clamp_centering_mode(get(PARAM_CENTERING_MODE)), \
         clamp_curve_speed_factor(get(PARAM_CURVE_SPEED_FACTOR))


def centering_gain(desired_curvature, mode) -> float:
  """弯道居中增益：直道 1.0；曲率越大越接近档位增益。"""
  m = clamp_centering_mode(mode)
  if m == 0:
    return 1.0
  try:
    k = abs(float(desired_curvature))
  except (TypeError, ValueError):
    return 1.0
  if not math.isfinite(k) or k <= CURVATURE_START:
    return 1.0
  w = min(1.0, (k - CURVATURE_START) / (CURVATURE_FULL - CURVATURE_START))
  return 1.0 + (CENTERING_GAINS[m] - 1.0) * w


def boost_feedback(output, feedforward, gain, pos_limit=None, neg_limit=None) -> float:
  """把 P+I+D 部分乘以 gain，前馈保持不变；结果再按 pid 限幅。"""
  try:
    out = float(output)
    ff = float(feedforward)
    g = float(gain)
  except (TypeError, ValueError):
    return 0.0
  if g == 1.0:
    return out
  boosted = ff + (out - ff) * g
  if pos_limit is not None and neg_limit is not None:
    boosted = min(float(pos_limit), max(float(neg_limit), boosted))
  return boosted


def curve_speed_limit_kph(desired_curvature, factor_percent) -> float:
  """弯道限速（km/h）；factor=0 / 曲率过小 / 非法输入返回 0（不限制）。"""
  factor = clamp_curve_speed_factor(factor_percent)
  if factor <= 0:
    return 0.0
  try:
    k = abs(float(desired_curvature))
  except (TypeError, ValueError):
    return 0.0
  if not math.isfinite(k) or k < CURVATURE_MIN:
    return 0.0
  v_ms = math.sqrt(REF_LATERAL_ACCEL / k)
  return float(v_ms * 3.6 * factor / 100.0)


def _cached_config(controller, params_factory=None) -> tuple[int, int]:
  tick = int(getattr(controller, "_epl_curve_tick", 0) or 0) + 1
  controller._epl_curve_tick = tick
  if tick == 1 or tick % READ_EVERY == 0 or not hasattr(controller, "_epl_curve_cfg"):
    try:
      if params_factory is None:
        from openpilot.common.params import Params
        params = Params()
      else:
        params = params_factory()
      cfg = read_config(params)
    except Exception:
      cfg = (0, 0)
    controller._epl_curve_cfg = cfg
  return controller._epl_curve_cfg


def epl_curve_centering_gain(controller, desired_curvature, params_factory=None) -> float:
  """给 latcontrol_torque 每拍调用：返回当前弯道居中增益（默认 1.0）。"""
  mode, _ = _cached_config(controller, params_factory)
  return centering_gain(desired_curvature, mode)


def epl_curve_speed_cap_kph(controller, desired_curvature, params_factory=None) -> float:
  """给 longitudinal_planner 每拍调用：返回弯道限速 km/h（默认 0 = 不限制）。"""
  _, factor = _cached_config(controller, params_factory)
  return curve_speed_limit_kph(desired_curvature, factor)
