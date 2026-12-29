"""NNLC 横向控制辅助类（从 sunnypilot nnlc.py 移植到 0.10.3 控制循环）。

与 sunnypilot 的差异只在宿主接口：
  - 0.10.3 没有 `LatControlTorqueExtBase` / `CarInterfaceBaseSP`，这里直接读
    CS/VM/params/desired_curvature，使用传入的独立 PID（限幅在扭矩空间）；
  - 没有 `CP_SP.neuralNetworkLateralControl.model.path`，模型路径由
    `epl_nnlc.resolve_active()` 从内置 Tang 权重或 NNLC 市场模型解析；
  - 开关参数是 `EplNnlcEnabled`（默认关闭）。

模型输出直接是归一化扭矩；反馈误差也在扭矩空间，PID 限幅为
`[-steer_max, +steer_max]`。
"""

from __future__ import annotations

import math
from collections import deque

import numpy as np

from opendbc.car.lateral import FRICTION_THRESHOLD, get_friction
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.controls.lib.drive_helpers import CONTROL_N
from openpilot.selfdrive.modeld.constants import ModelConstants

try:
  from .epl_nnlc_model import NNTorqueModel
except ImportError:  # 平铺进 selfdrive/controls/lib 后的导入方式
  from epl_nnlc_model import NNTorqueModel

LOW_SPEED_X = [0, 10, 20, 30]
LOW_SPEED_Y = [12, 3, 1, 0]
LAT_PLAN_MIN_IDX = 5
LATERAL_LAG_MOD = 0.0
JERK_LOOKAHEAD_SECONDS = 0.19


def roll_pitch_adjust(roll, pitch):
  return roll * math.cos(pitch)


def sign(x):
  return 1.0 if x > 0.0 else (-1.0 if x < 0.0 else 0.0)


def get_predicted_lateral_jerk(lat_accels, t_diffs):
  lat_accel_diffs = np.diff(lat_accels)
  lat_jerk = lat_accel_diffs / t_diffs
  return lat_jerk.tolist()


def get_lookahead_value(future_vals, current_val):
  if len(future_vals) == 0:
    return current_val
  same_sign_vals = [v for v in future_vals if sign(v) == sign(current_val)]
  if len(same_sign_vals) < len(future_vals):
    return 0.0
  return min(same_sign_vals + [current_val], key=lambda x: abs(x))


class NeuralNetworkLateralControl:
  """NNLC 控制状态机：每拍由 LatControlTorque 调用 compute()。"""

  def __init__(self, lac_torque, CP, model_path, pid, params=None):
    self.lac_torque = lac_torque
    self.torque_params = lac_torque.torque_params
    self.pid = pid
    self.model_path = model_path or ""
    self.enabled = False
    self.model = None
    self.error = ""

    try:
      get_bool = getattr(params, "get_bool", None)
      if get_bool is not None:
        self.enabled = bool(get_bool("EplNnlcEnabled"))
    except Exception:
      self.enabled = False

    if self.model_path:
      try:
        self.model = NNTorqueModel(self.model_path)
      except Exception as exc:
        self.model = None
        self.error = f"NNLC 模型加载失败: {exc}"
    else:
      self.error = "当前车型没有可用的 NNLC 模型"

    self.model_v2 = None
    self.model_valid = False
    self.actual_lateral_jerk = 0.0
    self.lateral_jerk_setpoint = 0.0
    self.lateral_jerk_measurement = 0.0
    self.lookahead_lateral_jerk = 0.0
    self._ff = 0.0
    self._setpoint = 0.0
    self._measurement = 0.0
    self._roll_compensation = 0.0
    self._lateral_accel_deadzone = 0.0
    self._desired_lateral_accel = 0.0
    self._actual_lateral_accel = 0.0
    self._desired_curvature = 0.0
    self._actual_curvature = 0.0
    self._gravity_adjusted_lateral_accel = 0.0

    self.friction_look_ahead_v = [1.4, 2.0]
    self.friction_look_ahead_bp = [9.0, 30.0]
    self.lat_jerk_friction_factor = 0.4
    self.lat_accel_friction_factor = 0.7

    self.t_diffs = np.diff(ModelConstants.T_IDXS)
    self.desired_lat_jerk_time = max(0.0, float(getattr(CP, "steerActuatorDelay", 0.0))) + LATERAL_LAG_MOD

    self.pitch = FirstOrderFilter(0.0, 0.5, 0.01)
    self.pitch_last = 0.0
    self.future_times = [0.3, 0.6, 1.0, 1.5]
    self.nn_future_times = [i + self.desired_lat_jerk_time for i in self.future_times]
    self.past_times = [-0.3, -0.2, -0.1]
    history_check_frames = [int(abs(i) * 100) for i in self.past_times]
    self.history_frame_offsets = [history_check_frames[0] - i for i in history_check_frames]
    self.lateral_accel_desired_deque = deque(maxlen=history_check_frames[0])
    self.roll_deque = deque(maxlen=history_check_frames[0])
    self.error_deque = deque(maxlen=history_check_frames[0])
    self.past_future_len = len(self.past_times) + len(self.nn_future_times)

    try:
      self.pid.reset()
    except Exception:
      pass
    self._set_torque_limits()

  def _set_torque_limits(self):
    try:
      self.pid.set_limits(self.lac_torque.steer_max, -self.lac_torque.steer_max)
    except Exception:
      pass

  @property
  def available(self) -> bool:
    return self.model is not None

  @property
  def active(self) -> bool:
    return bool(self.enabled and self.model is not None)

  def reset(self):
    try:
      self.pid.reset()
    except Exception:
      pass

  def _update_calculations(self, CS, VM, model_v2, desired_lateral_accel):
    self.actual_lateral_jerk = 0.0
    self.lateral_jerk_setpoint = 0.0
    self.lateral_jerk_measurement = 0.0
    self.lookahead_lateral_jerk = 0.0

    steer_rate = float(getattr(CS, "steeringRateDeg", 0.0) or 0.0)
    actual_curvature_rate = -VM.calc_curvature(math.radians(steer_rate), CS.vEgo, 0.0)
    self.actual_lateral_jerk = actual_curvature_rate * CS.vEgo ** 2

    if self.model_valid:
      lookahead = float(np.interp(CS.vEgo, self.friction_look_ahead_bp, self.friction_look_ahead_v))
      friction_upper_idx = next((i for i, val in enumerate(ModelConstants.T_IDXS) if val > lookahead), 16)
      predicted_lateral_jerk = get_predicted_lateral_jerk(model_v2.acceleration.y, self.t_diffs)
      desired_lateral_jerk = (
        np.interp(self.desired_lat_jerk_time, ModelConstants.T_IDXS, model_v2.acceleration.y)
        - desired_lateral_accel
      ) / max(self.desired_lat_jerk_time, 1e-3)
      self.lookahead_lateral_jerk = get_lookahead_value(
        predicted_lateral_jerk[LAT_PLAN_MIN_IDX:friction_upper_idx], desired_lateral_jerk)
      if self.lookahead_lateral_jerk == 0.0:
        self.actual_lateral_jerk = 0.0
        self.lat_accel_friction_factor = 1.0
      self.lateral_jerk_setpoint = self.lat_jerk_friction_factor * self.lookahead_lateral_jerk
      self.lateral_jerk_measurement = self.lat_jerk_friction_factor * self.actual_lateral_jerk

  def _model_input_valid(self, model_v2) -> bool:
    if model_v2 is None:
      return False
    try:
      return (len(model_v2.orientation.x) >= CONTROL_N and
              len(model_v2.orientation.y) >= CONTROL_N and
              len(model_v2.acceleration.y) >= CONTROL_N)
    except Exception:
      return False

  def compute(self, CS, VM, params, model_v2, calibrated_pose, *,
              desired_curvature, desired_lateral_accel, actual_curvature,
              actual_lateral_accel, roll_compensation, lateral_accel_deadzone,
              steer_limited_by_safety) -> dict | None:
    """算一拍 NNLC 输出；模型未启用/无效/车型模型缺失时返回 None（回退 stock）。"""
    if not self.active:
      return None
    if not self._model_input_valid(model_v2):
      return None
    try:
      self.model_v2 = model_v2
      self.model_valid = True
      self._desired_curvature = float(desired_curvature)
      self._desired_lateral_accel = float(desired_lateral_accel)
      self._actual_curvature = float(actual_curvature)
      self._actual_lateral_accel = float(actual_lateral_accel)
      self._roll_compensation = float(roll_compensation)
      self._lateral_accel_deadzone = float(lateral_accel_deadzone)
      self._gravity_adjusted_lateral_accel = float(desired_lateral_accel - roll_compensation)

      self._update_calculations(CS, VM, model_v2, self._desired_lateral_accel)

      low_speed_factor = float(np.interp(CS.vEgo, LOW_SPEED_X, LOW_SPEED_Y)) ** 2
      self._setpoint = self._desired_lateral_accel + low_speed_factor * self._desired_curvature
      self._measurement = self._actual_lateral_accel + low_speed_factor * self._actual_curvature

      # 0.10.3 没有 sunnypilot 的 torque_trim_gain 接口，trim 固定 1.0（保持原网络权重）。
      setpoint = self._setpoint
      measurement = self._measurement
      desired = self._desired_lateral_accel
      jerk_setpoint = self.lateral_jerk_setpoint
      jerk_measurement = self.lateral_jerk_measurement

      roll = float(params.roll)
      if calibrated_pose is not None:
        pitch = float(self.pitch.update(calibrated_pose.orientation.pitch))
        roll = roll_pitch_adjust(roll, pitch)
        self.pitch_last = pitch
      self.roll_deque.append(roll)
      self.lateral_accel_desired_deque.append(self._desired_lateral_accel)

      adjusted_future_times = [
        t + 0.5 * CS.aEgo * (t / max(CS.vEgo, 1.0)) for t in self.nn_future_times]
      past_rolls = [self.roll_deque[min(len(self.roll_deque) - 1, i)]
                    for i in self.history_frame_offsets]
      future_rolls = [
        roll_pitch_adjust(float(np.interp(t, ModelConstants.T_IDXS, model_v2.orientation.x)) + roll,
                          float(np.interp(t, ModelConstants.T_IDXS, model_v2.orientation.y)) + self.pitch_last)
        for t in adjusted_future_times
      ]
      past_lateral_accels_desired = [
        self.lateral_accel_desired_deque[min(len(self.lateral_accel_desired_deque) - 1, i)]
        for i in self.history_frame_offsets]
      future_planned_lateral_accels = [
        float(np.interp(t, ModelConstants.T_IDXS, model_v2.acceleration.y))
        for t in adjusted_future_times]

      nnff_setpoint_input = (
        [CS.vEgo, setpoint, jerk_setpoint, roll]
        + [setpoint] * self.past_future_len
        + past_rolls + future_rolls)
      nnff_measurement_input = (
        [CS.vEgo, measurement, jerk_measurement, roll]
        + [measurement] * self.past_future_len
        + past_rolls + future_rolls)
      torque_from_setpoint = self.model.evaluate(nnff_setpoint_input)
      torque_from_measurement = self.model.evaluate(nnff_measurement_input)
      error = torque_from_setpoint - torque_from_measurement

      error_blend_factor = float(np.interp(abs(desired), [1.0, 2.0], [0.0, 1.0]))
      if error_blend_factor > 0.0:
        nnff_error_input = [CS.vEgo, setpoint - measurement, jerk_setpoint - jerk_measurement, 0.0]
        torque_from_error = self.model.evaluate(nnff_error_input)
        if sign(error) == sign(torque_from_error) and abs(error) < abs(torque_from_error):
          error = error * (1.0 - error_blend_factor) + torque_from_error * error_blend_factor

      friction_input = (self.lat_accel_friction_factor * (self._setpoint - self._measurement)
                        + self.lat_jerk_friction_factor * self.lookahead_lateral_jerk)
      nn_input = (
        [CS.vEgo, desired, friction_input, roll]
        + past_lateral_accels_desired + future_planned_lateral_accels
        + past_rolls + future_rolls)
      ff = self.model.evaluate(nn_input)

      if self.model.friction_override:
        error += get_friction(friction_input, self._lateral_accel_deadzone,
                              FRICTION_THRESHOLD, self.torque_params)

      freeze_integrator = bool(steer_limited_by_safety or CS.steeringPressed or CS.vEgo < 5.0)
      self._set_torque_limits()
      output_torque = self.pid.update(error,
                                      feedforward=ff,
                                      speed=CS.vEgo,
                                      freeze_integrator=freeze_integrator)
      self._ff = float(ff)
      return {
        "output_torque": float(output_torque),
        "error": float(error),
        "ff": float(ff),
        "p": float(self.pid.p),
        "i": float(getattr(self.pid, "i", 0.0)),
        "d": float(getattr(self.pid, "d", 0.0)),
        "setpoint": float(self._setpoint),
        "measurement": float(self._measurement),
        "lateral_jerk_setpoint": float(self.lateral_jerk_setpoint),
        "lateral_jerk_measurement": float(self.lateral_jerk_measurement),
        "model_path": self.model_path,
      }
    except Exception as exc:
      # NNLC 任何异常都不能让横向控制停摆：记录并永久回退到 stock 控制器。
      self.error = f"NNLC 运行异常，已回退原控制器: {exc}"
      self.enabled = False
      return None
