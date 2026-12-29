"""调参曲线缓存（HUD 调试覆盖层）：纯逻辑，不依赖 raylib / openpilot。

对应 docs/28 C3-D11「显示调参曲线（关闭模式 -/+）」：
  * 模式 0 关闭 / 1 横向加速度（期望 vs 实际）/ 2 曲率（期望 vs 实际）
  * HUD 每帧 push 两个数值，这里保存最近 N 帧并做归一化，绘制交给 HUD
  * 默认关闭，关闭时 HUD 不画任何东西
"""

from __future__ import annotations

import math
from collections import deque

TUNING_CURVE_OFF = 0
TUNING_CURVE_LAT_ACCEL = 1
TUNING_CURVE_CURVATURE = 2
TUNING_CURVE_MAX = TUNING_CURVE_CURVATURE
TUNING_CURVE_LABELS = ("关闭", "横向加速度", "曲率")
MAX_SAMPLES = 240


def clamp_tuning_mode(value) -> int:
  """任意输入 -> 合法模式 0..TUNING_CURVE_MAX；非法值按关闭处理。"""
  try:
    v = int(float(value))
  except (TypeError, ValueError):
    return TUNING_CURVE_OFF
  return max(TUNING_CURVE_OFF, min(v, TUNING_CURVE_MAX))


def mode_label(mode) -> str:
  return TUNING_CURVE_LABELS[clamp_tuning_mode(mode)]


def _finite(value) -> float:
  try:
    f = float(value)
  except (TypeError, ValueError):
    return 0.0
  return f if math.isfinite(f) else 0.0


class TuningCurve:
  """最近 N 帧的期望/实际双序列缓存 + 归一化。"""

  def __init__(self, maxlen: int = MAX_SAMPLES):
    self.maxlen = max(2, int(maxlen))
    self.mode = TUNING_CURVE_OFF
    self._desired: deque[float] = deque(maxlen=self.maxlen)
    self._actual: deque[float] = deque(maxlen=self.maxlen)

  def reset(self, mode: int = TUNING_CURVE_OFF) -> None:
    self.mode = clamp_tuning_mode(mode)
    self._desired.clear()
    self._actual.clear()

  def push(self, desired, actual) -> None:
    self._desired.append(_finite(desired))
    self._actual.append(_finite(actual))

  def __len__(self) -> int:
    return len(self._desired)

  def samples(self) -> tuple[list[float], list[float]]:
    return list(self._desired), list(self._actual)

  def range(self) -> tuple[float, float]:
    """纵轴范围（含 15% 余量）；全平线时给一个可读的小窗口。"""
    values = list(self._desired) + list(self._actual)
    if not values:
      return -1.0, 1.0
    lo, hi = min(values), max(values)
    span = hi - lo
    if span < 1e-6:
      pad = max(abs(hi) * 0.2, 0.05)
      return hi - pad, hi + pad
    pad = span * 0.15
    return lo - pad, hi + pad

  def normalized(self) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """返回 (desired_pts, actual_pts)，x/y 都在 0..1，y=1 在顶部。"""
    lo, hi = self.range()
    span = hi - lo
    denom = span if span > 1e-9 else 1.0

    def _pts(values: list[float]) -> list[tuple[float, float]]:
      n = len(values)
      if n == 0:
        return []
      out = []
      for i, v in enumerate(values):
        x = 0.0 if n == 1 else i / (n - 1)
        y = 1.0 - (v - lo) / denom
        out.append((x, max(0.0, min(1.0, y))))
      return out

    return _pts(list(self._desired)), _pts(list(self._actual))

  def scale_text(self) -> str:
    """当前纵轴最大绝对值，给 HUD 角落显示量级。"""
    lo, hi = self.range()
    return f"{max(abs(lo), abs(hi)):.2f}"
