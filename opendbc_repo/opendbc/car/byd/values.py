import json
import os
from dataclasses import dataclass, field
from enum import IntFlag
from opendbc.car import Bus, DbcDict, PlatformConfig, Platforms, CarSpecs
from opendbc.car.structs import CarParams
from opendbc.car.docs_definitions import CarHarness, CarDocs, CarParts
from opendbc.car.fw_query_definitions import FwQueryConfig, Request, StdQueries

Ecu = CarParams.Ecu


class CarControllerParams:
  STEER_MAX = 300
  STEER_DELTA_UP = 7
  STEER_DELTA_DOWN = 10

  STEER_DRIVER_ALLOWANCE = 68
  STEER_DRIVER_MULTIPLIER = 3
  STEER_DRIVER_FACTOR = 1
  STEER_ERROR_MAX = 50

  STEER_STEP = 2  # 100/2=50hz
  STEER_SOFTSTART_STEP = 6  # 20ms(50Hz) * 300 / 6 = 1000ms. clip ceiling increases to 300 in 1000ms

  ACC_STEP = 2  # 50hz

  ACCEL_MAX = 2.0
  ACCEL_MIN = -3.5

  K_DASHSPEED = 0.0719088  # convert pulse to kph

  USE_STEERING_SPEED_LIMITER = False

  # op long control
  K_accel_jerk_upper = 0.1
  K_accel_jerk_lower = 0.5
  K_jerk_xp = [4, 10, 20, 40, 80]  # meters
  K_jerk_base_lower_fp = [-2.3, -1.8, -1.4, -1.0, -0.4]
  K_jerk_base_upper_fp = [0.8, 0.7, 0.6, 0.3, 0.2]

  def __init__(self, CP):
    pass


# FD to be added later
class BydSafetyFlags(IntFlag):
  HAN_TANG_DMEV = 0x1  # pre 2021 models with veoneer mpc/radar solution
  TANG_DMI = 0x2  # note tang dmi is not tang dm
  SONG_PLUS_DMI = 0x4  # note song pro is similar but not song dmi
  QIN_PLUS_DMI = 0x8
  YUAN_PLUS_DMI_ATTO3 = 0x10  # yuan plus is atto3
  # 非平台位：MADS 允许横向脱离 AccState（对应 byd.h 的 BYD_PARAM_MADS_LAT_ONLY）。
  # 由 card 在启动时按 MadsLatOnly 参数叠加，属于能力开关而不是车型。
  MADS_LAT_ONLY = 0x20
  # 非平台位：纵向校验放开（对应 byd.h 的 BYD_PARAM_LONGITUDINAL）。
  # 只在 openpilotLongitudinalControl 为真时下发；关掉纵向后一行校验都不少。
  LONGITUDINAL = 0x40


@dataclass
class BydCarDocs(CarDocs):
  package: str = "All"
  car_parts: CarParts = field(default_factory=lambda: CarParts.common([CarHarness.custom]))


@dataclass
class BydPlatformConfig(PlatformConfig):
  dbc_dict: DbcDict = field(default_factory=lambda: {Bus.pt: "byd_tang_dmi_21"})


class CAR(Platforms):
  BYD_HAN_DM_20 = BydPlatformConfig(
    [BydCarDocs("BYD HAN DM 2020")],
    CarSpecs(mass=2080., wheelbase=2.920, steerRatio=16.8, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )
  BYD_HAN_EV_20 = BydPlatformConfig(
    [BydCarDocs("BYD HAN EV 2020")],
    CarSpecs(mass=2100., wheelbase=2.959, steerRatio=16.8, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  # The following parameters are likely to be incorrect, developers please fill and fix them.

  BYD_TANG_DM = BydPlatformConfig(
    [BydCarDocs("BYD TANG DM 2018-20")],
    CarSpecs(mass=2250., wheelbase=2.820, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_TANG_DMI_21 = BydPlatformConfig(
    [BydCarDocs("BYD TANG DM-i 2021")],
    CarSpecs(mass=2153., wheelbase=2.820, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_SONG_PLUS_DMI_21 = BydPlatformConfig(
    [BydCarDocs("BYD SONG PLUS DM-i 2021")],
    CarSpecs(mass=1785., wheelbase=2.765, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_SONG_PLUS_DMI_22 = BydPlatformConfig(
    [BydCarDocs("BYD SONG PLUS DM-i 2022")],
    CarSpecs(mass=1785., wheelbase=2.765, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_SONG_PLUS_DMI_23 = BydPlatformConfig(
    [BydCarDocs("BYD SONG PLUS DM-i 2023")],
    CarSpecs(mass=1785., wheelbase=2.765, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_SONG_PRO_DMI_22 = BydPlatformConfig(
    [BydCarDocs("BYD SONG PRO DM-i 2022")],
    CarSpecs(mass=1670., wheelbase=2.712, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_QIN_PLUS_DMI_23 = BydPlatformConfig(
    [BydCarDocs("BYD QIN PLUS DM-i 2023")],
    CarSpecs(mass=1580., wheelbase=2.718, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )

  BYD_YUAN_PLUS_DMI_22 = BydPlatformConfig(
    [BydCarDocs("BYD YUAN PLUS (ATTO 3) 2022")],
    CarSpecs(mass=1625., wheelbase=2.720, steerRatio=15.0, centerToFrontRatio=0.44, tireStiffnessFactor=1.0),
  )


class LKASConfig:
  DISABLE = 0
  ALARM = 1
  LKA = 2
  ALARM_AND_LKA = 3


class CanBus:
  ESC = 0
  MRR = 1
  MPC = 2


FW_QUERY_CONFIG = FwQueryConfig(
  requests=[
    Request(
      [StdQueries.MANUFACTURER_SOFTWARE_VERSION_REQUEST],
      [StdQueries.MANUFACTURER_SOFTWARE_VERSION_RESPONSE],
      bus=CanBus.ESC,
    ),
  ],
)

PLATFORM_HANTANG_DMEV = {CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM}
PLATFORM_TANG_DMI = {CAR.BYD_TANG_DMI_21}
PLATFORM_SONG_PLUS_DMI = {CAR.BYD_SONG_PLUS_DMI_21, CAR.BYD_SONG_PLUS_DMI_22, CAR.BYD_SONG_PLUS_DMI_23, CAR.BYD_SONG_PRO_DMI_22}
PLATFORM_QIN_PLUS_DMI = {CAR.BYD_QIN_PLUS_DMI_23}
PLATFORM_YUAN_PLUS_DMI_ATTO3 = {CAR.BYD_YUAN_PLUS_DMI_22}

# power train canbus is located and accessible in in MPC connector
MPC_ACC_CAR = {CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM}

# power train canbus contains mrr radar info
PT_RADAR_CAR = {CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM}

# 车主自己的车：唐 DM-i 2021。只有它允许被 openpilot 控制（dashcamOnly=False）
OWN_CAR = {CAR.BYD_TANG_DMI_21}

# use torque lat control, otherwise use angle mode
# 唐 DM-i 2021 使用扭矩模型（overrides: [2.50, 2.50, 0.10]，见 patches/05_torque_params.md）
TORQUE_LAT_CAR = {CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM, CAR.BYD_TANG_DMI_21}

# use experimental long mode
EXP_LONG_CAR = {CAR.BYD_HAN_DM_20, CAR.BYD_HAN_EV_20, CAR.BYD_TANG_DM, CAR.BYD_TANG_DMI_21}

DBC = CAR.create_dbc_map()


# =============================================================================
# NNLC（神经网络横向）接线
#
# sunnypilot 的 nnlc/helpers.py 与 nnlc/model.py 都这样做：
#   try: from opendbc.car.byd.values import lateral_weights
#   except: lateral_weights = lambda fp: None
# 然后 model.py 先找 <CAR>.json，找不到再向 lateral_weights(car_model) 要权重。
#
# 设备那版把权重字典直接硬编码在加密的 values.py 里（所以设备上没有 BYD 的 json）；
# 我们改成读磁盘 json：权重一到就点亮，不用改代码。
# 返回 None = 这台车没有网络 → NNLC 开关保持灰，属于 fail-safe。
# =============================================================================
NNLC_WEIGHTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nnlc_weights")


def lateral_weights(car_model: str) -> dict | None:
  path = os.path.join(NNLC_WEIGHTS_DIR, f"{car_model}.json")
  if not os.path.isfile(path):
    return None
  with open(path, encoding="utf-8") as f:
    return json.load(f)
