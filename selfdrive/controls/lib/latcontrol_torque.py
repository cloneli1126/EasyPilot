import math
import numpy as np
from collections import deque

from cereal import log
from opendbc.car.lateral import FRICTION_THRESHOLD, get_friction
from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.controls.lib.latcontrol import LatControl
from openpilot.common.pid import PIDController
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.epl_torque_tuning import LiveTorqueGuard, TorqueOverride  # EPL torque tuning
from openpilot.selfdrive.controls.lib.epl_curve_control import epl_curve_centering_gain, boost_feedback as epl_boost_feedback  # EPL curve control
from openpilot.selfdrive.controls.lib.epl_nnlc import resolve_active  # EPL NNLC
from openpilot.selfdrive.controls.lib.epl_nnlc_control import NeuralNetworkLateralControl  # EPL NNLC

# At higher speeds (25+mph) we can assume:
# Lateral acceleration achieved by a specific car correlates to
# torque applied to the steering rack. It does not correlate to
# wheel slip, or to speed.

# This controller applies torque to achieve desired lateral
# accelerations. To compensate for the low speed effects the
# proportional gain is increased at low speeds by the PID controller.
# Additionally, there is friction in the steering wheel that needs
# to be overcome to move it at all, this is compensated for too.

KP = 0.8
KI = 0.15

INTERP_SPEEDS = [1, 1.5, 2.0, 3.0, 5, 7.5, 10, 15, 30]
KP_INTERP = [250, 120, 65, 30, 11.5, 5.5, 3.5, 2.0, KP]

LP_FILTER_CUTOFF_HZ = 1.2
JERK_LOOKAHEAD_SECONDS = 0.19
JERK_GAIN = 0.3
LAT_ACCEL_REQUEST_BUFFER_SECONDS = 1.0
VERSION = 1

class LatControlTorque(LatControl):
  def __init__(self, CP, CI, dt):
    super().__init__(CP, CI, dt)
    self.torque_params = CP.lateralTuning.torque.as_builder()
    self._epl_baseline = (self.torque_params.latAccelFactor, self.torque_params.latAccelOffset,
                          self.torque_params.friction)
    self._epl_params = Params()
    self._epl_live_guard = LiveTorqueGuard(self._epl_baseline)
    self._epl_override = TorqueOverride(self._epl_params, self._epl_baseline)
    self.torque_from_lateral_accel = CI.torque_from_lateral_accel()
    self.lateral_accel_from_torque = CI.lateral_accel_from_torque()
    self.pid = PIDController([INTERP_SPEEDS, KP_INTERP], KI, rate=1/self.dt)
    self.update_limits()
    self.steering_angle_deadzone_deg = self.torque_params.steeringAngleDeadzoneDeg
    self.lat_accel_request_buffer_len = int(LAT_ACCEL_REQUEST_BUFFER_SECONDS / self.dt)
    self.lat_accel_request_buffer = deque([0.] * self.lat_accel_request_buffer_len , maxlen=self.lat_accel_request_buffer_len)
    self.lookahead_frames = int(JERK_LOOKAHEAD_SECONDS / self.dt)
    self.jerk_filter = FirstOrderFilter(0.0, 1 / (2 * np.pi * LP_FILTER_CUTOFF_HZ), self.dt)

    # EPL NNLC：按当前车型解析内置（唐）/市场模型；没有模型时 active=False，原控制器不变。
    self._nnlc_model_v2 = None
    self._nnlc_calibrated_pose = None
    self._nnlc_pid = PIDController([INTERP_SPEEDS, KP_INTERP], KI, rate=1/self.dt)
    self._nnlc_pid.set_limits(self.steer_max, -self.steer_max)
    nnlc_path = ""
    try:
      car_fp = str(getattr(CP, "carFingerprint", "") or "")
      raw_active = self._epl_params.get("EplNnlcActive")
      if isinstance(raw_active, (bytes, bytearray)):
        raw_active = raw_active.decode("utf-8", "replace")
      nnlc_path = resolve_active(car_fp, active=str(raw_active or "")).get("path", "")
    except Exception:
      nnlc_path = ""
    self._nnlc = NeuralNetworkLateralControl(self, CP, nnlc_path, self._nnlc_pid,
                                             params=self._epl_params)

  def set_epl_nnlc_context(self, model_v2, calibrated_pose) -> None:
    """由 controlsd 每拍调用：NNLC 需要 modelV2 的横向计划与 calibratedPose 俯仰。"""
    self._nnlc_model_v2 = model_v2
    self._nnlc_calibrated_pose = calibrated_pose

  def update_live_torque_params(self, latAccelFactor, latAccelOffset, friction):
    self.torque_params.latAccelFactor = latAccelFactor
    self.torque_params.latAccelOffset = latAccelOffset
    self.torque_params.friction = friction
    self.update_limits()

  def consume_live_torque_params(self, message, valid):
    return self._epl_live_guard.apply(self, self._epl_params, message, valid)

  def update_limits(self):
    self.pid.set_limits(self.lateral_accel_from_torque(self.steer_max, self.torque_params),
                        self.lateral_accel_from_torque(-self.steer_max, self.torque_params))

  def update(self, active, CS, VM, params, steer_limited_by_safety, desired_curvature, curvature_limited, lat_delay):
    if self._epl_override.step(self.torque_params):
      self.update_limits()
    pid_log = log.ControlsState.LateralTorqueState.new_message()
    pid_log.version = VERSION
    if not active:
      output_torque = 0.0
      pid_log.active = False
    else:
      measured_curvature = -VM.calc_curvature(math.radians(CS.steeringAngleDeg - params.angleOffsetDeg), CS.vEgo, params.roll)
      roll_compensation = params.roll * ACCELERATION_DUE_TO_GRAVITY
      curvature_deadzone = abs(VM.calc_curvature(math.radians(self.steering_angle_deadzone_deg), CS.vEgo, 0.0))
      lateral_accel_deadzone = curvature_deadzone * CS.vEgo ** 2

      delay_frames = int(np.clip(lat_delay / self.dt, 1, self.lat_accel_request_buffer_len))
      expected_lateral_accel = self.lat_accel_request_buffer[-delay_frames]
      lookahead_idx = int(np.clip(-delay_frames + self.lookahead_frames, -self.lat_accel_request_buffer_len+1, -2))
      raw_lateral_jerk = (self.lat_accel_request_buffer[lookahead_idx+1] - self.lat_accel_request_buffer[lookahead_idx-1]) / (2 * self.dt)
      desired_lateral_jerk = self.jerk_filter.update(raw_lateral_jerk)
      future_desired_lateral_accel = desired_curvature * CS.vEgo ** 2
      self.lat_accel_request_buffer.append(future_desired_lateral_accel)
      gravity_adjusted_future_lateral_accel = future_desired_lateral_accel - roll_compensation
      setpoint = expected_lateral_accel

      measurement = measured_curvature * CS.vEgo ** 2
      error = setpoint - measurement

      # do error correction in lateral acceleration space, convert at end to handle non-linear torque responses correctly
      pid_log.error = float(error)
      ff = gravity_adjusted_future_lateral_accel
      # latAccelOffset corrects roll compensation bias from device roll misalignment relative to car roll
      ff -= self.torque_params.latAccelOffset
      ff += get_friction(error + JERK_GAIN * desired_lateral_jerk, lateral_accel_deadzone, FRICTION_THRESHOLD, self.torque_params)

      freeze_integrator = steer_limited_by_safety or CS.steeringPressed or CS.vEgo < 5
      output_lataccel = self.pid.update(pid_log.error, speed=CS.vEgo, feedforward=ff, freeze_integrator=freeze_integrator)
      # EPL curve centering: 弯道里放大反馈项（默认关闭时增益 1.0，不改变输出）
      epl_gain = epl_curve_centering_gain(self, desired_curvature)
      if epl_gain != 1.0:
        output_lataccel = epl_boost_feedback(output_lataccel, self.pid.f, epl_gain,
                                             self.pid.pos_limit, self.pid.neg_limit)
      output_torque = self.torque_from_lateral_accel(output_lataccel, self.torque_params)

      # EPL NNLC：启用且当前车型有模型时接管横向输出；任何异常/无模型回退 stock。
      nnlc_used = False
      if self._nnlc.active:
        nnlc_out = self._nnlc.compute(
          CS, VM, params, self._nnlc_model_v2, self._nnlc_calibrated_pose,
          desired_curvature=desired_curvature,
          desired_lateral_accel=future_desired_lateral_accel,
          actual_curvature=measured_curvature,
          actual_lateral_accel=measurement,
          roll_compensation=roll_compensation,
          lateral_accel_deadzone=lateral_accel_deadzone,
          steer_limited_by_safety=steer_limited_by_safety,
        )
        if nnlc_out is not None:
          nnlc_used = True
          output_torque = nnlc_out["output_torque"]
          pid_log.error = float(nnlc_out["error"])
          pid_log.p = float(nnlc_out["p"])
          pid_log.i = float(nnlc_out["i"])
          pid_log.d = float(nnlc_out["d"])
          pid_log.f = float(nnlc_out["ff"])
          pid_log.desiredLateralJerk = float(nnlc_out["lateral_jerk_setpoint"])

      pid_log.active = True
      if not nnlc_used:
        pid_log.p = float(self.pid.p)
        pid_log.i = float(self.pid.i)
        pid_log.d = float(self.pid.d)
        pid_log.f = float(self.pid.f)
        pid_log.desiredLateralJerk = float(desired_lateral_jerk)
      pid_log.output = float(-output_torque) # TODO: log lat accel?
      pid_log.actualLateralAccel = float(measurement)
      pid_log.desiredLateralAccel = float(setpoint)
      pid_log.saturated = bool(self._check_saturation(self.steer_max - abs(output_torque) < 1e-3, CS, steer_limited_by_safety, curvature_limited))

    # TODO left is positive in this convention
    return -output_torque, 0.0, pid_log
