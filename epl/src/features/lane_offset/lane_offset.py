"""车道内偏移（纯逻辑，不依赖 openpilot / raylib）。

对应 docs/28 P1-4「车道内偏移」与 c3 截图 302：
  * 参数 `EplLaneOffsetCm`，单位 cm，负值向右、正值向左（屏幕坐标 +y 向左）；
  * 0 表示关闭，0.10.x 行为与官方完全一致；
  * 通过给模型 desiredCurvature 叠加一个小曲率偏置实现，属于近似偏移，
    不是重写路径规划：低速时用最小预瞄距离避免曲率爆炸。

公式：横向偏移 e（米），在预瞄距离 d 处到达，近似 e ≈ 0.5 * κ * d²
  => κ = 2e / d²，其中 d = max(v * preview_t, min_distance)。
"""

from __future__ import annotations

PARAM_LANE_OFFSET = "EplLaneOffsetCm"

MIN_CM = -20
MAX_CM = 20
STEP_CM = 5

PREVIEW_TIME_S = 1.5
MIN_DISTANCE_M = 10.0


def _as_int(value, default: int = 0) -> int:
  if value is None:
    return default
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("ascii", "ignore")
  try:
    return int(float(str(value).strip() or default))
  except (TypeError, ValueError):
    return default


def clamp_offset_cm(value) -> int:
  v = _as_int(value, 0)
  return MIN_CM if v < MIN_CM else (MAX_CM if v > MAX_CM else v)


def snap_offset_cm(value) -> int:
  """把任意设置值吸附到 5 cm 网格（UI 写参数前用）。"""
  v = clamp_offset_cm(value)
  snapped = int(round(v / float(STEP_CM)) * STEP_CM)
  return clamp_offset_cm(snapped)


def read_lane_offset_cm(params) -> int:
  try:
    return clamp_offset_cm(params.get(PARAM_LANE_OFFSET))
  except Exception:
    return 0


def lane_offset_curvature(offset_cm, v_ego: float,
                          preview_t: float = PREVIEW_TIME_S,
                          min_distance: float = MIN_DISTANCE_M) -> float:
  """偏移 -> 期望曲率增量（1/m）。0 偏移或静止返回 0.0。"""
  offset = clamp_offset_cm(offset_cm) / 100.0
  try:
    v = float(v_ego)
  except (TypeError, ValueError):
    return 0.0
  if offset == 0.0 or v <= 0.0:
    return 0.0
  try:
    d = max(v * float(preview_t), float(min_distance))
  except (TypeError, ValueError):
    d = float(min_distance)
  if d <= 0.0:
    return 0.0
  return 2.0 * offset / (d * d)


def apply_lane_offset(desired_curvature: float, offset_cm, v_ego: float,
                      preview_t: float = PREVIEW_TIME_S,
                      min_distance: float = MIN_DISTANCE_M) -> float:
  """在模型给出的期望曲率上叠加车道偏移；0 偏移时原样返回。"""
  bias = lane_offset_curvature(offset_cm, v_ego, preview_t, min_distance)
  if bias == 0.0:
    return desired_curvature
  return float(desired_curvature) + bias
