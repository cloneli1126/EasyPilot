"""限速标志识别（ACC_MPC_STATE）→ 限速 km/h。

唐 DM-i 的 `ACC_MPC_STATE`（0x316）里有两路与限速牌有关的信号：

    TrafficSignRecognition_OnOff   1 bit   识别功能是否在工作
    TrafficSignRecognition_Result  8 bit   (5, -5) 物理值，即 5 km/h 步进

CANParser 给的已经是物理值（raw * 5 - 5）。纯函数放这里是为了能脱离
opendbc / cereal 单测；`carstate.update()` 每帧调它，值变了再写
`EplSpeedLimit` 给 HUD 画限速圆标（见 docs/26）。
"""

from __future__ import annotations

# 结果字段的合理上限：DBC 里能到 1270（255*5-5），超过这个数一定是脏值/解析错位
MAX_PLAUSIBLE_KPH = 200


def parse_speed_limit_kph(onoff, result) -> int:
  """把 (OnOff, Result) 变成限速 km/h；0 = 未知 / 关闭 / 不可信。"""
  if not onoff:
    return 0
  try:
    val = int(round(float(result)))
  except (TypeError, ValueError):
    return 0
  if 0 < val <= MAX_PLAUSIBLE_KPH:
    return val
  return 0
