"""智能巡航-限速（docs/28 P2-1，纯逻辑，不依赖 openpilot / cereal）。

语义（默认关闭，关闭时 card.py 完全不调用，行为与官方一致）：

  * 开关：`EplSpeedLimitCruise`（BOOL，默认 0）。
  * 限速源：`EplSpeedLimit`（km/h，由 BYD 原车限速识别写入，0 / 缺失 = 未知）。
  * 偏移：复用 `EplSpeedLimitOffset`（±20 km/h，与限速圆标显示同一偏移）。
  * 越野时把 openpilot 的 `vCruise` 设为「限速 + 偏移」，夹紧到
    [V_CRUISE_MIN, V_CRUISE_MAX]；限速变化时再跟随一次。
  * 只在「限速值（含偏移）发生变化」的边沿改写，司机手动加减速后不会被每帧拉回；
    限速消失（0）后清零记忆，下一次出现同样限速会再跟随一次。
  * 巡航未激活（carControl.enabled = False）时只清记忆，不改 `vCruise`。

注意：这里只改 openpilot 侧的 `vCruise`（纵向规划用）；原车仪表上的设定值仍由
车机按键 / 原车 ACC 决定，不会写 CAN。
"""

from __future__ import annotations

PARAM_ENABLED = "EplSpeedLimitCruise"
PARAM_LIMIT = "EplSpeedLimit"
PARAM_OFFSET = "EplSpeedLimitOffset"

# 与 selfdrive/car/cruise.py 的 V_CRUISE_MIN / V_CRUISE_MAX 保持一致
V_CRUISE_MIN = 8.0
V_CRUISE_MAX = 145.0
OFFSET_MIN = -20
OFFSET_MAX = 20

READ_EVERY = 100  # card.py 100 Hz -> 约 1 s 重读一次 Params


def _as_bool(value) -> bool:
  if value is None:
    return False
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("utf-8", "replace")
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


def _clamp(value: int, lo: int, hi: int) -> int:
  return lo if value < lo else (hi if value > hi else value)


def effective_cruise_target_kph(limit_kph, offset_kph=0) -> float:
  """限速 + 偏移 -> 目标巡航速度（km/h）；未知 / 非正返回 0.0。"""
  limit = _as_int(limit_kph, 0)
  if limit <= 0:
    return 0.0
  offset = _clamp(_as_int(offset_kph, 0), OFFSET_MIN, OFFSET_MAX)
  target = limit + offset
  if target <= 0:
    return 0.0
  return min(V_CRUISE_MAX, max(V_CRUISE_MIN, float(target)))


def read_config(params) -> tuple[bool, int, int]:
  """读 Params -> (enabled, limit_kph, offset_kph)；异常 / 缺失回落 (False, 0, 0)。"""
  def get(key):
    try:
      return params.get(key)
    except Exception:
      return None

  try:
    enabled = bool(params.get_bool(PARAM_ENABLED))
  except Exception:
    enabled = _as_bool(get(PARAM_ENABLED))

  limit = max(0, _as_int(get(PARAM_LIMIT), 0))
  offset = _clamp(_as_int(get(PARAM_OFFSET), 0), OFFSET_MIN, OFFSET_MAX)
  return enabled, limit, offset


def apply_speed_limit_cruise(helper, enabled, limit_kph, offset_kph, engaged) -> bool:
  """按限速边沿改写 helper.v_cruise_kph；返回是否改写了速度。

  helper 上只缓存 `_epl_slc_last_target`（上次已跟随的目标），不碰其它状态。
  """
  if (not enabled) or (not engaged):
    helper._epl_slc_last_target = 0.0
    return False

  target = effective_cruise_target_kph(limit_kph, offset_kph)
  if target <= 0:
    helper._epl_slc_last_target = 0.0
    return False

  last = float(getattr(helper, "_epl_slc_last_target", 0.0) or 0.0)
  if abs(target - last) < 1e-6:
    return False

  helper.v_cruise_kph = target
  helper.v_cruise_cluster_kph = target
  helper._epl_slc_last_target = target
  return True
