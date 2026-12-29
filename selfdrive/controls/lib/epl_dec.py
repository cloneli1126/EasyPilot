"""车速控制模式动态切换（DEC, Dynamic Experimental Control）纯逻辑（docs/28 P2-9）。

对应 c3「车速控制模式动态切换 DEC」（sunnypilot DEC 思路的本地实现，不需要地图/navd）。
只在 openpilot 纵向控制（ExperimentalMode）已开启时生效，在两种纵向模式之间自动切换：

  * ACC（`acc`）：平稳跟车，适合高速/有稳定前车的路况
  * Experimental（`blended`）：端到端纵向，适合城市低速、前方预测要减速/停车的路况

输入信号（全部来自 0.10.3 现有数据，无地图依赖）：
  * 模型预测轨迹末端距离 vs 当前车速 * 10s 的期望距离 -> 减速/停车紧迫度
  * 前车置信度：radarState.leadOne 状态/模型概率 + modelV2.leadsV3[0].prob
  * 当前车速（越低越偏向 blended）
  * standstill：静止时保持当前模式不切换

切换逻辑：
  * 目标概率 p：速度项 0.65 * speed_score + 减速项 0.70 * urgency_score（夹到 0..1）
  * urgency >= 0.30 -> p 至少 0.65（明确要求减速/停车，偏向 blended）
  * 前车置信度 >= 0.45 且 urgency < 0.30 -> p 至多 0.25（稳定跟车，偏向 acc）
  * 一阶低通滤波（tau=0.6s）+ 滞回：p>=0.6 切 blended，p<=0.4 切 acc
  * 最短保持 10 帧（20Hz 下 0.5s），静止时只保持、不切换
  * 启用且母开关打开时初始为 acc，之后按上述逻辑切换

默认关闭（EplDynamicExperimentalControl=0）：直接返回母开关 ExperimentalMode 的值，
longitudinal_planner 的 mode 与官方逐拍一致。只改 openpilot 内部纵向模式选择，不写 CAN。
"""

from __future__ import annotations

import math

PARAM_DEC_ENABLED = "EplDynamicExperimentalControl"
READ_EVERY = 20          # 20Hz planner 下约 1 s 读一次 Params
MODEL_HORIZON_S = 10.0   # openpilot 0.10.3 模型轨迹时长 T_IDXS[-1] = 10 s

# 速度区间（m/s）：<= 8 m/s (~29 km/h) 完全偏向 blended；>= 22 m/s (~79 km/h) 完全偏向 acc
V_BLENDED_FULL_MPS = 8.0
V_ACC_FULL_MPS = 22.0
SPEED_WEIGHT = 0.65
URGENCY_WEIGHT = 0.70

LEAD_CONF_THRESHOLD = 0.45
URGENCY_THRESHOLD = 0.30
LEAD_CAP_P = 0.25
URGENCY_FLOOR_P = 0.65

SWITCH_ON_P = 0.60
SWITCH_OFF_P = 0.40
MIN_HOLD_FRAMES = 10
FILTER_TAU_S = 0.6


def _finite(value) -> float:
  try:
    f = float(value)
  except (TypeError, ValueError):
    return 0.0
  return f if math.isfinite(f) else 0.0


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
  return lo if value < lo else (hi if value > hi else value)


def _as_bool(value) -> bool:
  if value is None:
    return False
  if isinstance(value, bool):
    return value
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("utf-8", "ignore")
  if isinstance(value, (int, float)):
    return value != 0
  return str(value).strip().lower() in ("1", "true", "yes", "on")


def read_enabled(params) -> bool:
  try:
    return _as_bool(params.get(PARAM_DEC_ENABLED))
  except Exception:
    return False


def slowdown_urgency(v_ego, pred_end_x, horizon_s: float = MODEL_HORIZON_S) -> float:
  """模型轨迹末端比「匀速走完同样时间」近多少 -> 0..1 的减速紧迫度。"""
  v = _finite(v_ego)
  pred_x = _finite(pred_end_x)
  horizon = _finite(horizon_s)
  if v <= 0.5 or horizon <= 0.0 or pred_x <= 0.5:
    return 0.0
  expected = v * horizon
  if expected <= 1.0:
    return 0.0
  return _clamp((expected - pred_x) / expected)


def lead_confidence(radar_status, radar_model_prob=0.0, model_lead_prob=0.0) -> float:
  """前车置信度 0..1：雷达有前车 / 模型前车概率取较大者。

  雷达确认有前车但模型概率为 0 时给 0.5（刚好越过 0.45 阈值，按有前车处理）。
  """
  conf = 0.0
  if bool(radar_status):
    p = _clamp(_finite(radar_model_prob))
    conf = max(conf, p if p > 0.0 else 0.5)
  conf = max(conf, _clamp(_finite(model_lead_prob)))
  return conf


class DynamicExperimentalControl:
  """DEC 状态机：带滤波 + 滞回 + 最短保持。"""

  def __init__(self):
    self.enabled = False
    self.master = False
    self.blended = False
    self.filtered_p = 0.5
    self.last_urgency = 0.0
    self.hold_frames = 0
    self._active = False

  def reset(self) -> None:
    self._active = False
    self.blended = False
    self.hold_frames = 0
    self.last_urgency = 0.0
    self.filtered_p = 0.5

  def target_probability(self, v_ego, pred_end_x, lead_conf, horizon_s: float = MODEL_HORIZON_S) -> tuple[float, float]:
    """返回 (目标概率 p, urgency)。"""
    v = max(0.0, _finite(v_ego))
    urgency = slowdown_urgency(v, pred_end_x, horizon_s)
    speed_score = _clamp((V_ACC_FULL_MPS - v) / (V_ACC_FULL_MPS - V_BLENDED_FULL_MPS))
    urgency_score = _clamp(urgency / 0.6)
    p = _clamp(SPEED_WEIGHT * speed_score + URGENCY_WEIGHT * urgency_score)
    if urgency >= URGENCY_THRESHOLD:
      p = max(p, URGENCY_FLOOR_P)
    if _finite(lead_conf) >= LEAD_CONF_THRESHOLD and urgency < URGENCY_THRESHOLD:
      p = min(p, LEAD_CAP_P)
    return p, urgency

  def update(self, enabled, master_experimental, v_ego, pred_end_x, horizon_s, lead_conf,
             standstill, dt) -> bool:
    """每拍调用；返回有效 experimental 开关（True -> blended，False -> acc）。"""
    enabled = bool(enabled)
    master = bool(master_experimental)
    self.enabled = enabled
    self.master = master
    if not enabled:
      self._active = False
      self.blended = master
      self.hold_frames = 0
      self.filtered_p = 0.5
      return master
    if not master:
      self._active = False
      self.blended = False
      self.hold_frames = 0
      self.filtered_p = 0.5
      return False

    if not self._active:
      self._active = True
      self.blended = False        # 启用后先按 acc 走，满足条件再切 blended
      self.hold_frames = 0
      p0, u0 = self.target_probability(v_ego, pred_end_x, lead_conf, horizon_s)
      self.last_urgency = u0
      self.filtered_p = p0
    elif bool(standstill):
      # 静止：保持当前模式，只累计保持计时
      self.hold_frames += 1
      return self.blended
    else:
      p_target, urgency = self.target_probability(v_ego, pred_end_x, lead_conf, horizon_s)
      self.last_urgency = urgency
      step = _finite(dt)
      if step <= 0.0:
        step = 0.05
      # 时间常数滤波：alpha = 1 - exp(-dt/tau)
      alpha = 1.0 - math.exp(-min(step, 1.0) / FILTER_TAU_S)
      self.filtered_p += alpha * (p_target - self.filtered_p)

    self.hold_frames = min(self.hold_frames + 1, MIN_HOLD_FRAMES + 1)
    if self.hold_frames >= MIN_HOLD_FRAMES:
      if not self.blended and self.filtered_p >= SWITCH_ON_P:
        self.blended = True
        self.hold_frames = 0
      elif self.blended and self.filtered_p <= SWITCH_OFF_P:
        self.blended = False
        self.hold_frames = 0
    return self.blended


def epl_dec_experimental(controller, master_experimental, v_ego, pred_end_x, horizon_s,
                         lead_conf, standstill, dt, params_factory=None) -> bool:
  """给 longitudinal_planner 每拍调用：返回有效 experimental（默认关闭时等于母开关）。"""
  tick = int(getattr(controller, "_epl_dec_tick", 0) or 0) + 1
  controller._epl_dec_tick = tick
  if tick == 1 or tick % READ_EVERY == 0 or not hasattr(controller, "_epl_dec_cfg"):
    try:
      if params_factory is None:
        from openpilot.common.params import Params
        params = Params()
      else:
        params = params_factory()
      enabled = read_enabled(params)
    except Exception:
      enabled = False
    controller._epl_dec_cfg = enabled
  enabled = bool(getattr(controller, "_epl_dec_cfg", False))
  dec = getattr(controller, "_epl_dec_ctrl", None)
  if dec is None:
    dec = DynamicExperimentalControl()
    controller._epl_dec_ctrl = dec
  return dec.update(enabled, master_experimental, v_ego, pred_end_x, horizon_s,
                    lead_conf, standstill, dt)
