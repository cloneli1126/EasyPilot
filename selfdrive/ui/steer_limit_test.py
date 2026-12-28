"""转向极限测试（只读记录，不主动施加转向指令）：纯逻辑，不依赖 raylib / openpilot。

对应 docs/28 C3-D12「转向极限测试（开关/轮数/报告）」：
  * 车辆静止时由用户人工左右打方向，绝不发转向指令
  * 以 carState.steeringAngleDeg 为准：左右各到达一次 ±LIMIT_DEG 记一轮
  * 满 N 轮（默认 10，可配 1..50）后 HUD 把文字报告写入 EplSteerLimitReport
  * 同时记录全程左右极限角度与最大转向速率，供调参/排查传感器范围
"""

from __future__ import annotations

import math

LIMIT_DEG = 180.0
ROUNDS_MIN = 1
ROUNDS_MAX = 50
ROUNDS_DEFAULT = 10
# 只有低于这个车速（m/s）才计入，避免行车中误触发记录
STANDSTILL_MPS = 0.5


def clamp_rounds(value) -> int:
  try:
    v = int(float(value))
  except (TypeError, ValueError):
    return ROUNDS_DEFAULT
  return max(ROUNDS_MIN, min(v, ROUNDS_MAX))


def _finite(value) -> float:
  try:
    f = float(value)
  except (TypeError, ValueError):
    return 0.0
  return f if math.isfinite(f) else 0.0


class SteerLimitTest:
  def __init__(self, limit_deg: float = LIMIT_DEG):
    self.limit_deg = max(10.0, _finite(limit_deg) or LIMIT_DEG)
    self.rounds_target = ROUNDS_DEFAULT
    self.reset()

  def reset(self, rounds=None) -> None:
    if rounds is not None:
      self.rounds_target = clamp_rounds(rounds)
    self.rounds_done = 0
    self.min_deg = 0.0
    self.max_deg = 0.0
    self.max_rate_dps = 0.0
    self._last_deg: float | None = None
    self._seen_left = False
    self._seen_right = False
    self.finished = False

  def update(self, angle_deg, dt) -> bool:
    """喂一帧方向角（度）与帧间隔（秒）；满轮返回 True（此后保持 finished）。"""
    if self.finished:
      return True
    angle = _finite(angle_deg)
    if self._last_deg is None:
      self.min_deg = self.max_deg = angle
    else:
      self.min_deg = min(self.min_deg, angle)
      self.max_deg = max(self.max_deg, angle)
      step_dt = _finite(dt)
      if step_dt > 1e-4:
        rate = abs(angle - self._last_deg) / step_dt
        self.max_rate_dps = max(self.max_rate_dps, rate)
    self._last_deg = angle

    if angle <= -self.limit_deg:
      self._seen_left = True
    if angle >= self.limit_deg:
      self._seen_right = True
    if self._seen_left and self._seen_right:
      self.rounds_done += 1
      self._seen_left = False
      self._seen_right = False
      if self.rounds_done >= self.rounds_target:
        self.rounds_done = self.rounds_target
        self.finished = True
    return self.finished

  def progress_text(self) -> str:
    return f"{self.rounds_done}/{self.rounds_target} 轮"

  def report(self) -> str:
    state = "完成" if self.finished else "已记录"
    return (f"转向极限测试：{state} {self.rounds_done}/{self.rounds_target} 轮；"
            f"左 {self.min_deg:.0f}° / 右 {self.max_deg:.0f}°；"
            f"最大速率 {self.max_rate_dps:.0f}°/s")
