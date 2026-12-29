#!/usr/bin/env python3
from math import exp

from opendbc.car import get_safety_config, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.interfaces import CarInterfaceBase, TorqueFromLateralAccelCallbackType
from opendbc.car.byd.values import CAR, CanBus, BydSafetyFlags, MPC_ACC_CAR, TORQUE_LAT_CAR, EXP_LONG_CAR, OWN_CAR, \
                PT_RADAR_CAR, \
                PLATFORM_HANTANG_DMEV, PLATFORM_TANG_DMI, PLATFORM_SONG_PLUS_DMI, PLATFORM_QIN_PLUS_DMI, PLATFORM_YUAN_PLUS_DMI_ATTO3
from opendbc.car.byd.carcontroller import CarController
from opendbc.car.byd.carstate import CarState
from opendbc.car.byd.radar_interface import RadarInterface

ButtonType = structs.CarState.ButtonEvent.Type
GearShifter = structs.CarState.GearShifter
TransmissionType = structs.CarParams.TransmissionType
NetworkLocation = structs.CarParams.NetworkLocation

NON_LINEAR_TORQUE_PARAMS = {
  CAR.BYD_HAN_DM_20: [1.807, 1.674, 0.04],
  CAR.BYD_HAN_EV_20: [1.807, 1.674, 0.04],
}


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  def torque_from_lateral_accel_siglin(self, lateral_acceleration: float,
                                       torque_params: structs.CarParams.LateralTorqueTuning) -> float:
    def sig(val):
      # https://timvieira.github.io/blog/post/2014/02/11/exp-normalize-trick
      if val >= 0:
        return 1 / (1 + exp(-val)) - 0.5
      else:
        z = exp(val)
        return z / (1 + z) - 0.5

    # The "lat_accel vs torque" relationship is assumed to be the sum of "sigmoid + linear" curves
    # An important thing to consider is that the slope at 0 should be > 0 (ideally >1)
    # This has big effect on the stability about 0 (noise when going straight)
    non_linear_torque_params = NON_LINEAR_TORQUE_PARAMS.get(self.CP.carFingerprint)
    assert non_linear_torque_params, "The params are not defined"
    a, b, c = non_linear_torque_params
    steer_torque = (sig(lateral_acceleration * a) * b) + (lateral_acceleration * c)
    return float(steer_torque)

  def torque_from_lateral_accel(self) -> TorqueFromLateralAccelCallbackType:
    if self.CP.carFingerprint in NON_LINEAR_TORQUE_PARAMS:
      return self.torque_from_lateral_accel_siglin
    else:
      return self.torque_from_lateral_accel_linear

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:  # type: ignore
    ret.brand = "byd"
    ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.byd)]

    # EasyPilot 策略：默认全部 dashcamOnly，只对自己的车放开控制权。
    # 想验证别的平台时，把对应 CAR 加进 values.OWN_CAR 即可。
    ret.dashcamOnly = candidate not in OWN_CAR

    # disable simple pt radar due to mpc solver issue in official OP. It works with carrot/sunny/forg.
    # EPL P2-6：打开「雷达测距」时允许唐 DM-i 启用前向 RadarInterface（重启 card 生效）。
    radar_distance = False
    try:
      from opendbc.car.byd.byd_vehicle_settings import read_byd_radar_distance_enabled
      radar_distance = read_byd_radar_distance_enabled()
    except Exception:
      radar_distance = False
    radar_capable = candidate in PT_RADAR_CAR or (candidate == CAR.BYD_TANG_DMI_21 and radar_distance)
    ret.radarUnavailable = not radar_capable

    # 0x418 (BSD_RADAR) is on the ESC bus on most platforms but on the MPC
    # connector on others -- accept either so blind spot data is not lost.
    ret.enableBsm = 0x418 in fingerprint[CanBus.ESC] or 0x418 in fingerprint[CanBus.MPC]
    ret.transmissionType = TransmissionType.direct

    ret.minEnableSpeed = -1.
    ret.minSteerSpeed = 0.1 * CV.KPH_TO_MS

    ret.steerActuatorDelay = 0.05
    ret.steerLimitTimer = 0.4

    if candidate in PLATFORM_HANTANG_DMEV:
      ret.safetyConfigs[0].safetyParam |= BydSafetyFlags.HAN_TANG_DMEV.value
    elif candidate in PLATFORM_TANG_DMI:
      ret.safetyConfigs[0].safetyParam |= BydSafetyFlags.TANG_DMI.value
    elif candidate in PLATFORM_SONG_PLUS_DMI:
      ret.safetyConfigs[0].safetyParam |= BydSafetyFlags.SONG_PLUS_DMI.value
    elif candidate in PLATFORM_QIN_PLUS_DMI:
      ret.safetyConfigs[0].safetyParam |= BydSafetyFlags.QIN_PLUS_DMI.value
    elif candidate in PLATFORM_YUAN_PLUS_DMI_ATTO3:
      ret.safetyConfigs[0].safetyParam |= BydSafetyFlags.YUAN_PLUS_DMI_ATTO3.value

    if candidate in MPC_ACC_CAR:
      ret.networkLocation = NetworkLocation.fwdCamera

    # EPL P2-5：强制扭矩横向控制。默认关闭；开启后把默认 PID 的 BYD 车型
    # 切到扭矩横向（需该车型有扭矩标定数据）。唐 DM-i 本来就在 TORQUE_LAT_CAR，
    # 开关对其无增量。参数只在 card 初始化时读取，修改后需重启 card / 车机。
    enforce_torque = False
    try:
      from opendbc.car.byd.byd_lateral_control import (
        read_enforce_torque_control_enabled, use_torque_lateral,
      )
      enforce_torque = read_enforce_torque_control_enabled()
      use_torque_lat = use_torque_lateral(candidate, TORQUE_LAT_CAR, enforce_torque)
    except Exception:
      use_torque_lat = candidate in TORQUE_LAT_CAR

    if use_torque_lat:
      try:
        CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
      except (KeyError, NotImplementedError):
        # 缺少扭矩标定的车型不强行切，退回原有 PID 横向。
        use_torque_lat = False

    if not use_torque_lat:
      ret.lateralTuning.init('pid')
      ret.lateralTuning.pid.kpBP, ret.lateralTuning.pid.kiBP = [[8.3, 27.8], [8.3, 27.8]]
      ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.6, 0.3], [0.2, 0.1]]
      ret.lateralTuning.pid.kf = 0.000072

    use_experimental_long = candidate in EXP_LONG_CAR

    ret.alphaLongitudinalAvailable = use_experimental_long
    ret.openpilotLongitudinalControl = alpha_long and ret.alphaLongitudinalAvailable

    # 纵向真正接管时，安全层要放开 ACC_CMD 的额外校验（油门冲突 / ACC 未激活时减速）。
    # 必须在上面算完 openpilotLongitudinalControl 之后置位 —— 这个位只表示"允许 OP 控纵向"，
    # 不等于"现在就在控"，实际接管仍然由 longActive 逐帧决定。
    if ret.openpilotLongitudinalControl:
      for cfg in ret.safetyConfigs:
        cfg.safetyParam |= BydSafetyFlags.LONGITUDINAL.value

    ret.longitudinalTuning.kpBP, ret.longitudinalTuning.kiBP = [[0.], [0.]]
    ret.longitudinalTuning.kpV, ret.longitudinalTuning.kiV = [[1.5], [0.3]]

    # 唐 DM-i 2021（车主车）：纵向默认不开，但允许在「实验性纵向」里手动启用。
    # 形态是"原车 ACC 激活期间接管加速度"，不是 OP 自己激活 ACC。
    # 标定未验证：K 值、执行器延迟、起步/停车阈值都是汉的起点值，验证流程见 docs/21。
    if candidate == CAR.BYD_TANG_DMI_21:
      ret.longitudinalActuatorDelay = 0.5
      ret.startingState = True
      ret.startAccel = 0.8
      ret.stopAccel = -0.5
      ret.vEgoStarting = 0.2 * CV.KPH_TO_MS
      ret.vEgoStopping = 0.1 * CV.KPH_TO_MS

    # model specific parameters
    # Todo: Developers please fill or add more models.
    if candidate in (CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM):
      ret.minSteerSpeed = 0
      ret.autoResumeSng = True
      ret.startingState = True
      ret.startAccel = 0.8
      ret.stopAccel = -0.5
      ret.vEgoStarting = 0.2 * CV.KPH_TO_MS
      ret.vEgoStopping = 0.1 * CV.KPH_TO_MS
      ret.longitudinalActuatorDelay = 0.5

    return ret


# byd tuning suggestions
# torque mode (linear):
#   -Start with P = 1.0 and I = 0, FRICTION = 0, change the LAT_ACCEL_FACTOR until
#    vehicle can just about to go thought a medium curve at medium speed(say 50kph)
#   -Find a straight road and tune FRICTION until car stay in same position of lane,
#    don't worry if car hugs to left or right.
#   -I = 0.1 (default) then try. Keep tuning all values until you get a good enough
#    result. Commaai's PI loop have a funny anti-wind up method.
#   -Add the steering angle speed (angle slew rate) to stop the control loop from
#    tuning wheel too sharp.
