"""P2-6 BYD 车辆设定项纯逻辑（不依赖 openpilot / opendbc 运行时）。

参数：
  EplBydForceTorqueCorrection  强制扭矩修正（规避方向机离手检测）
  EplBydLowTorque              强制使用低扭参数（降低 LKAS_Output 上限）
  EplBydAngleOffsetDeg         角度控制器偏移（度，仅角度控制车型）
  EplBydRadarDistance          打开雷达测距（前向雷达，重启生效）
"""

FORCE_TORQUE_CORRECTION = "EplBydForceTorqueCorrection"
LOW_TORQUE = "EplBydLowTorque"
ANGLE_OFFSET = "EplBydAngleOffsetDeg"
RADAR_DISTANCE = "EplBydRadarDistance"

LOW_TORQUE_FACTOR = 0.6
TORQUE_TRIM_AMPLITUDE = 1
TORQUE_TRIM_HALF_PERIOD = 25  # 50Hz 下 0.5s 换向，1s 周期
ANGLE_OFFSET_MIN = -10
ANGLE_OFFSET_MAX = 10


class BydVehicleSettings:
  __slots__ = ("force_torque_correction", "low_torque", "angle_offset_deg", "radar_distance")

  def __init__(self, force_torque_correction: bool = False, low_torque: bool = False,
               angle_offset_deg: int = 0, radar_distance: bool = False):
    self.force_torque_correction = bool(force_torque_correction)
    self.low_torque = bool(low_torque)
    self.angle_offset_deg = clamp_angle_offset(angle_offset_deg)
    self.radar_distance = bool(radar_distance)

  def __repr__(self) -> str:
    return (f"BydVehicleSettings(force_torque_correction={self.force_torque_correction}, "
            f"low_torque={self.low_torque}, angle_offset_deg={self.angle_offset_deg}, "
            f"radar_distance={self.radar_distance})")


def _as_bool(params, key: str, default: bool = False) -> bool:
  if params is None:
    return default
  try:
    return bool(params.get_bool(key))
  except Exception:
    pass
  try:
    raw = params.get(key)
  except Exception:
    return default
  if raw is None:
    return default
  if isinstance(raw, (bytes, bytearray)):
    raw = raw.decode("ascii", "ignore")
  return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _as_int(params, key: str, default: int = 0) -> int:
  if params is None:
    return default
  try:
    raw = params.get(key)
  except Exception:
    return default
  if raw is None:
    return default
  if isinstance(raw, (bytes, bytearray)):
    raw = raw.decode("ascii", "ignore")
  try:
    return int(float(str(raw).strip() or default))
  except (TypeError, ValueError):
    return default


def clamp_angle_offset(value) -> int:
  try:
    v = int(round(float(value)))
  except (TypeError, ValueError):
    return 0
  return max(ANGLE_OFFSET_MIN, min(ANGLE_OFFSET_MAX, v))


def format_angle_offset_deg(value: int) -> str:
  v = clamp_angle_offset(value)
  return f"{v:+d} 度" if v else "0 度"


def load_byd_vehicle_settings(params=None) -> BydVehicleSettings:
  """从 Params 读取四个开关；params 不可用时返回全部关闭/0 的默认值。"""
  if params is None:
    try:
      from openpilot.common.params import Params
      params = Params()
    except Exception:
      return BydVehicleSettings()
  return BydVehicleSettings(
    force_torque_correction=_as_bool(params, FORCE_TORQUE_CORRECTION, False),
    low_torque=_as_bool(params, LOW_TORQUE, False),
    angle_offset_deg=clamp_angle_offset(_as_int(params, ANGLE_OFFSET, 0)),
    radar_distance=_as_bool(params, RADAR_DISTANCE, False),
  )


def read_byd_radar_distance_enabled(params=None) -> bool:
  if params is None:
    try:
      from openpilot.common.params import Params
      params = Params()
    except Exception:
      return False
  return _as_bool(params, RADAR_DISTANCE, False)


def apply_low_torque_limit(torque, steer_max: int, factor: float = LOW_TORQUE_FACTOR) -> int:
  """把转向扭矩指令限制到 STEER_MAX × factor（默认 300 × 0.6 = 180）。"""
  try:
    t = int(round(float(torque)))
  except (TypeError, ValueError):
    t = 0
  limit = max(1, int(round(float(steer_max) * float(factor))))
  return max(-limit, min(limit, t))


def force_torque_trim(steer_frame: int, amplitude: int = TORQUE_TRIM_AMPLITUDE,
                      half_period: int = TORQUE_TRIM_HALF_PERIOD) -> int:
  """强制扭矩修正：激活时叠加 ±amplitude 的低频修正（默认 ±1 count，0.5s 换向）。"""
  if amplitude <= 0:
    return 0
  frame = max(0, int(steer_frame))
  hp = max(1, int(half_period))
  return int(amplitude) if ((frame // hp) % 2) == 0 else -int(amplitude)


class BydVehicleParamReader:
  """按 update 调用节流读取 Params，避免 100Hz CAN 回调里频繁访问共享内存。"""

  REFRESH_TICKS = 100

  def __init__(self, params=None, refresh_ticks: int = REFRESH_TICKS):
    self._params = params
    self._refresh_ticks = max(1, int(refresh_ticks))
    self._ticks = 0
    self._loaded = False
    self._settings = BydVehicleSettings()

  def get(self) -> BydVehicleSettings:
    if (not self._loaded) or (self._ticks % self._refresh_ticks == 0):
      if self._params is None:
        try:
          from openpilot.common.params import Params
          self._params = Params()
        except Exception:
          self._params = None
      self._settings = load_byd_vehicle_settings(self._params) if self._params is not None else BydVehicleSettings()
      self._loaded = True
    self._ticks += 1
    return self._settings
