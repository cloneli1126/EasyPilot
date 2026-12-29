import copy
import numpy as np

#-----disabled for pytests-----
#from datetime import datetime, timedelta
#import subprocess
#from openpilot.common.time_helpers import system_time_valid
#from openpilot.common.swaglog import cloudlog

from opendbc.can import CANDefine, CANParser

from opendbc.car.common.conversions import Conversions as CV
#from opendbc.car.common.numpy_fast import mean
from opendbc.car import Bus, create_button_events, structs
from opendbc.car.interfaces import CarStateBase
from opendbc.car.byd.values import DBC, CanBus, LKASConfig, CarControllerParams
from opendbc.car.byd.speed_limit import parse_speed_limit_kph

ButtonType = structs.CarState.ButtonEvent.Type

class CarState(CarStateBase):
  def __init__(self, CP, CP_SP):
    super().__init__(CP, CP_SP)

    can_define = CANDefine(DBC[CP.carFingerprint][Bus.pt])

    self.shifter_values = can_define.dv["DRIVE_STATE"]["Gear"]

    self.speed_kph = 0

    # 限速圆标的数据源：ACC_MPC_STATE 的限速牌识别结果（0 = 未知）
    self.speed_limit_kph = 0
    self._speed_limit_published = -1   # 上次写进 Params 的值（-1 = 还没写过）
    self._speed_limit_params = None

    self.mpc_lkas_config = 0

    self.acc_hud_adas_counter = 0
    self.acc_mpc_state_counter = 0
    self.acc_cmd_counter = 0

    self.eps_warning = False

    self.acc_active_last = False
    self.low_speed_alert = False
    self.lkas_allowed_speed = False

    self.lkas_prepared = False  #318, EPS to OP
    self.acc_state = 0
    self.adas_set_dist = 0

    self.mpc_laks_output = 0
    self.mpc_laks_active = False
    self.mpc_laks_reqprepare = False

    #self.prev_angle = 0

    self.cam_lkas = 0
    self.cam_acc = 0
    self.esc_eps = 0

    self.setTimeDelay = 100

    self.mrr_leading_dist = 0

    self.btn_acc_cancel = 0
    self.btn_acc_set_reset = 0
    self.btn_acc_dist_inc = 0
    self.btn_acc_dist_dec = 0

    self.prev_steeringAngleDeg = 0
    #self.steeringRate = 0.0
    self.steeringRateDegAbs = 0



  def _publish_speed_limit(self, limit_kph: int) -> None:
    """限速变化时写 `EplSpeedLimit`（km/h，0 = 未知），供 HUD 画限速圆标。

    carstate 在 car 进程里按 CAN 频率跑，但限速变化很慢，所以只在值变了才落盘。
    openpilot 的 Params 在离线环境不可用（或键没注册），失败就静默跳过，不影响控车。
    """
    if limit_kph == self._speed_limit_published:
      return
    self._speed_limit_published = limit_kph
    try:
      if self._speed_limit_params is None:
        from openpilot.common.params import Params
        self._speed_limit_params = Params()
      self._speed_limit_params.put("EplSpeedLimit", int(limit_kph))
    except Exception:
      self._speed_limit_params = None

  def update(self, can_parsers):  # type: ignore
    cp = can_parsers[Bus.pt]
    cp_cam = can_parsers[Bus.cam]

    ret = structs.CarState()
    ret_sp = structs.CarStateSP()

    self.lkas_prepared = cp.vl["ACC_EPS_STATE"]["LKAS_Prepared"]

    mpc_state = cp_cam.vl["ACC_MPC_STATE"]
    self.mpc_lkas_config = int(mpc_state["LKAS_Config"])
    self.speed_limit_kph = parse_speed_limit_kph(
        mpc_state["TrafficSignRecognition_OnOff"], mpc_state["TrafficSignRecognition_Result"])
    self._publish_speed_limit(self.speed_limit_kph)
    lkas_config_isAccOn = (self.mpc_lkas_config != LKASConfig.DISABLE)
    lkas_isMainSwOn = bool(cp.vl["PCM_BUTTONS"]["BTN_TOGGLE_ACC_OnOff"])

    lkas_hud_AccOn1 = bool(cp_cam.vl["ACC_HUD_ADAS"]["AccOn1"])
    self.acc_state  = cp_cam.vl["ACC_HUD_ADAS"]["AccState"]
    self.adas_set_dist = cp_cam.vl["ACC_HUD_ADAS"]["SetDistance"]

    prev_btn_acc_cancel = self.btn_acc_cancel
    prev_btn_acc_set_reset = self.btn_acc_set_reset
    prev_btn_acc_dist_inc = self.btn_acc_dist_inc
    prev_btn_acc_dist_dec = self.btn_acc_dist_dec

    self.btn_acc_cancel = cp.vl["PCM_BUTTONS"]["BTN_AccCancel"]
    # 修正：原先误读 BTN_AccCancel，导致 SET/RES 按键失效（1=减速 3=加速）
    self.btn_acc_set_reset = cp.vl["PCM_BUTTONS"]["BTN_AccUpDown_Cmd"]
    self.btn_acc_dist_inc = cp.vl["PCM_BUTTONS"]["BTN_AccDistanceIncrease"]
    self.btn_acc_dist_dec = cp.vl["PCM_BUTTONS"]["BTN_AccDistanceDecrease"]

    # use wheels averages if you like
    # ret.wheelSpeeds = self.get_wheel_speeds(
    #     cp.vl["IPB"]["WheelSpeed_FL"],
    #     cp.vl["IPB"]["WheelSpeed_FR"],
    #     cp.vl["IPB"]["WheelSpeed_RL"],
    #     cp.vl["IPB"]["WheelSpeed_RR"],
    # )
    #speed_kph = mean([ret.wheelSpeeds.fl, ret.wheelSpeeds.fr, ret.wheelSpeeds.rl, ret.wheelSpeeds.rr])

    # use dash speedo as speed reference
    speed_raw = int(cp.vl["CARSPEED"]["CarDisplaySpeed"])
    # 注意：这是仪表车速（12bit，0.0719 kph/bit），分辨率约 0.07kph，停下时判零是可靠的，
    # 但起步/蠕行阶段的 vEgo 会偏粗。抓到轮速报文后可换成轮速平均。
    self.speed_kph = speed_raw * CarControllerParams.K_DASHSPEED

    ret.vEgoRaw = float(self.speed_kph * CV.KPH_TO_MS) # KPH to m/s
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)
    ret.vEgoCluster = ret.vEgoRaw  # 仪表显示用

    ret.standstill = (speed_raw == 0)

    if self.CP.minSteerSpeed > 0:
      if self.speed_kph > 0.5:
        self.lkas_allowed_speed = True
      elif self.speed_kph < 0.1:
        self.lkas_allowed_speed = False
    else:
      self.lkas_allowed_speed = True

    can_gear = int(cp.vl["DRIVE_STATE"]["Gear"])
    ret.gearShifter = self.parse_gear_shifter(self.shifter_values.get(can_gear, None))

    ret.genericToggle = bool(cp.vl["STALKS"]["HeadLight"])
    if self.CP.enableBsm:
      # see get_can_parsers(): the frame may live on either bus, merge both
      esc_bsm = cp.vl["BSD_RADAR"]
      cam_bsm = cp_cam.vl["BSD_RADAR"]
      ret.leftBlindspot = bool(esc_bsm["LEFT_APPROACH"]) or bool(cam_bsm["LEFT_APPROACH"])
      ret.rightBlindspot = bool(esc_bsm["RIGHT_APPROACH"]) or bool(cam_bsm["RIGHT_APPROACH"])

    ret.leftBlinker = bool(cp.vl["STALKS"]["LeftIndicator"])
    ret.rightBlinker = bool(cp.vl["STALKS"]["RightIndicator"])

    ret.steeringAngleOffsetDeg = 0
    ret.steeringAngleDeg = cp.vl["EPS"]["SteeringAngle"]

    self.steeringRateDegAbs = cp.vl["EPS"]["SteeringAngleRate"]
    ret.steeringRateDeg = self.steeringRateDegAbs

    ret.steeringTorque = cp.vl["ACC_EPS_STATE"]["SteerDriverTorque"]
    ret.steeringTorqueEps = cp.vl["ACC_EPS_STATE"]["MainTorque"]
    self.eps_warning = bool(cp.vl["ACC_EPS_STATE"]["SteerWarning"]) #Todo: some firmware have SteerWarning field asserted.
    self.eps_state_counter = int(cp.vl["ACC_EPS_STATE"]["Counter"])

    ret.steeringPressed = self.update_steering_pressed(abs(ret.steeringTorque) > 59, 5)

    ret.parkingBrake = (cp.vl["EPB"]["EPB_ActiveFlag"] == 1)

    # Pedal 报文是 8bit + 0.01 缩放（0..2.55），归一化到 0..1 再上报
    brake_pedal = float(cp.vl["PEDAL"]["BrakePedal"])
    ret.brake = float(np.clip(brake_pedal / 2.55, 0.0, 1.0))
    ret.brakePressed = brake_pedal > 0.0

    ret.seatbeltUnlatched = (cp.vl["BCM"]["DriverSeatBeltFasten"] != 1)

    ret.doorOpen = any([cp.vl["BCM"]["FrontLeftDoor"], cp.vl["BCM"]["FrontRightDoor"],
              cp.vl["BCM"]["RearLeftDoor"],  cp.vl["BCM"]["RearRightDoor"]])

    gas_pedal = float(cp.vl["PEDAL"]["AcceleratorPedal"])
    ret.gas = float(np.clip(gas_pedal / 2.55, 0.0, 1.0))
    ret.gasPressed = gas_pedal > 0.0

    ret.cruiseState.available = lkas_isMainSwOn and lkas_config_isAccOn and lkas_hud_AccOn1
    ret.cruiseState.enabled = self.acc_state in (3, 5)
    ret.cruiseState.standstill = ret.standstill
    ret.cruiseState.speed = cp_cam.vl["ACC_HUD_ADAS"]["SetSpeed"] * CV.KPH_TO_MS

    #Todo: some firmware have these fields asserted.
    ret.steerFaultTemporary = bool((self.acc_state == 7) or self.eps_warning)

    self.acc_active_last = ret.cruiseState.enabled

    self.mpc_laks_output = cp_cam.vl["ACC_MPC_STATE"]["LKAS_Output"] #use to fool mpc
    self.mpc_laks_reqprepare = cp_cam.vl["ACC_MPC_STATE"]["LKAS_ReqPrepare"] != 0 #use to fool mpc
    self.mpc_laks_active = cp_cam.vl["ACC_MPC_STATE"]["LKAS_Active"] != 0 #use to fool mpc

    self.acc_hud_adas_counter = cp_cam.vl["ACC_HUD_ADAS"]["Counter"]
    self.acc_mpc_state_counter = cp_cam.vl["ACC_MPC_STATE"]["Counter"]
    self.acc_cmd_counter = cp_cam.vl["ACC_CMD"]["Counter"]

    self.cam_lkas = copy.copy(cp_cam.vl["ACC_MPC_STATE"])
    self.cam_adas = copy.copy(cp_cam.vl["ACC_HUD_ADAS"])
    self.cam_acc = copy.copy(cp_cam.vl["ACC_CMD"])
    self.esc_eps = copy.copy(cp.vl["ACC_EPS_STATE"])

    mrr_id = int(cp_cam.vl["RADAR_MRR"]["TargetID"])

    if mrr_id == 2: #1:left, 2:front, 3:right
      if bool(cp_cam.vl["RADAR_MRR"]["IsValid"]):
        self.mrr_leading_dist = int(cp_cam.vl["RADAR_MRR"]["LongDist"])
      else:
        self.mrr_leading_dist = 199

    ret.steerFaultPermanent = bool(cp.vl["ACC_EPS_STATE"]["TorqueFailed"]) #EPS give up all inputs until restart

    # if self.setTimeDelay == 0:
    #     if not system_time_valid():
    #         yyyy = int(cp.vl["DATETIME"]["YY"] + 2000)
    #         MM = int(cp.vl["DATETIME"]["MM"])
    #         DD = int(cp.vl["DATETIME"]["DD"])
    #         hh = int(cp.vl["DATETIME"]["hh"])
    #         mm = int(cp.vl["DATETIME"]["mm"])
    #         ss = int(cp.vl["DATETIME"]["ss"])
    #         china_time = datetime(yyyy,MM,DD,hh,mm,ss)
    #         china_utc_offset = timedelta(hours=8)
    #         utc_time = china_time - china_utc_offset
    #         cloudlog.debug(f"Setting time to {utc_time}")
    #         try:
    #             subprocess.run(f"TZ=UTC date -s '{utc_time}'", shell=True, check=True)
    #         except subprocess.CalledProcessError:
    #             cloudlog.exception("timed.failed_setting_time")
    # else:
    #     self.setTimeDelay = self.setTimeDelay - 1

    ret.buttonEvents = [
      *create_button_events(self.btn_acc_cancel, prev_btn_acc_cancel, {1: ButtonType.cancel}),
      *create_button_events(self.btn_acc_set_reset, prev_btn_acc_set_reset, {1: ButtonType.decelCruise, 3: ButtonType.accelCruise}),
      *create_button_events(self.btn_acc_dist_inc, prev_btn_acc_dist_inc, {1: ButtonType.gapAdjustCruise}),
      *create_button_events(self.btn_acc_dist_dec, prev_btn_acc_dist_dec, {1: ButtonType.gapAdjustCruise}),
    ]

    return ret, ret_sp


  @staticmethod
  def get_can_parsers(CP, CP_SP):
    pt_messages = [
      # sig_address, frequency
      ("EPS", 100),
      ("CARSPEED", 50),
      ("PEDAL", 50),
      ("EPB", 1),
      ("ACC_EPS_STATE", 50),
      ("DRIVE_STATE", 50),
      ("STALKS", 1),
      ("BCM", 1),
      ("PCM_BUTTONS", 20),
      ("DATETIME", 2),
    ]

    if CP.enableBsm:
      # BSD frame ships on the ESC bus on most platforms, but some route it to
      # the MPC connector (CAN 2) -- the working sunnypilot fork ships a
      # "BYDReverseBsmCAN" switch for exactly that.  Instead of a param we
      # subscribe on both buses and OR the results in update(): the bus that
      # never sees 0x418 reads all zeros, so the merge is harmless, and a
      # mis-parse on the wrong bus only ever *adds* a blind spot (fail-safe).
      pt_messages.append(("BSD_RADAR", 20))

    cam_messages = [
      ("ACC_HUD_ADAS", 50),
      ("ACC_CMD", 50),
      ("ACC_MPC_STATE", 50),
      ("RADAR_MRR", 60),
    ]

    if CP.enableBsm:
      cam_messages.append(("BSD_RADAR", 20))

    return {
      Bus.pt: CANParser(DBC[CP.carFingerprint][Bus.pt], pt_messages, CanBus.ESC),
      Bus.cam: CANParser(DBC[CP.carFingerprint][Bus.pt], cam_messages, CanBus.MPC),
    }