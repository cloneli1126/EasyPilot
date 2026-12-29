"""P2-5 强制扭矩横向控制纯逻辑（不依赖 openpilot / opendbc 运行时）。

对应 sunnypilot / C3 的 `EnforceTorqueControl`：
  * 默认关闭；
  * 开启后，对不在 TORQUE_LAT_CAR 里的 BYD 车型（默认走 PID 横向）在
    CarParams 初始化时改用扭矩横向（configure_torque_tune）；
  * 已经在 TORQUE_LAT_CAR 里的车型（含唐 DM-i 2021）本来就是扭矩横向，
    开关对其没有增量；
  * 参数只在 card 初始化 _get_params 时读取，修改后需重启 card / 车机生效。
"""

ENFORCE_TORQUE_CONTROL = "EnforceTorqueControl"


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


def read_enforce_torque_control_enabled(params=None) -> bool:
  """读取 EnforceTorqueControl；读不到 / 出错时回退 False（保持官方路径）。"""
  if params is None:
    try:
      from openpilot.common.params import Params
      params = Params()
    except Exception:
      return False
  return _as_bool(params, ENFORCE_TORQUE_CONTROL, False)


def use_torque_lateral(candidate, torque_candidates, enforce_enabled: bool,
                       torque_data_candidates=None) -> bool:
  """该车型本次初始化是否使用扭矩横向。

  candidate 已在原扭矩车型表里 → True（原行为不变）；
  否则只有开关打开且该车型有扭矩标定数据时才允许切到扭矩横向。
  """
  if candidate in torque_candidates:
    return True
  if not bool(enforce_enabled):
    return False
  if torque_data_candidates is None:
    torque_data_candidates = _torque_data_candidates()
  return candidate in torque_data_candidates


def _torque_data_candidates():
  """读取 opendbc 扭矩数据覆盖表里的车型集合（运行时可用时）。

  读不到时返回空集合，调用方会退回 PID —— 宁可不切，也不用无标定的扭矩参数。
  """
  try:
    from opendbc.car.interfaces import get_torque_params
    return set(get_torque_params().keys())
  except Exception:
    return set()
