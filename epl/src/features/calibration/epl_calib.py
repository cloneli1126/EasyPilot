"""原地标定的纯逻辑：步骤表、状态机、数据摘要（零 openpilot / cereal 依赖）。

需求背景见 docs/27-原地标定.md：唐 DM-i 缺少标定数据，让驾驶员按提示在原地完成
一组动作（打方向、踩油门 / 刹车、按按键、打转向灯），采集转向角 / 驾驶员扭矩 /
EPS 主扭矩 / 踏板 / 按键信号；设备端给摘要，导出后可用 tools/calib_analyze.py 细看。

本文件只做「给定一帧 carState 采样，现在该走哪一步 / 是否安全 / 记下了什么」，
不读 Params、不碰网络、不写文件 —— 守护进程 epl_calibd.py 负责这些 I/O。

符号约定：**不假设本车 steeringAngleDeg 的左右符号**。第一次「向左打 90°」时，
驾驶员按提示打出来的方向符号就记作 `left_sign`，后面的右打 / 满舵 / 摘要都按它换算。
这样 DBC 符号约定错了也不会让整场标定白做。
"""

from __future__ import annotations

from dataclasses import dataclass

# --------------------------------------------------------------------------- 阈值

MOVE_ABORT_MS = 0.5       # 车速超过 0.5 m/s（1.8 km/h）视为在移动 → 中止标定
GAS_ABORT = 0.2           # 非 P 挡踩下油门超过 20% → 立即中止（安全断言）
FULL_LOCK_DEG = 150.0     # 满舵判定：方向打到 150° 以上（方向盘极限一般在 400°+）
CENTER_DEG = 10.0         # 回正判定：|转角| <= 10°
READY_VEGO_MS = 0.1       # 准备步骤要求车速低于 0.1 m/s
PARK_GEAR = ("park", "p")  # gearShifter 归一化后的 P 挡写法


def is_park(gear) -> bool:
  return str(gear).strip().lower() in PARK_GEAR


# --------------------------------------------------------------------------- 步骤表

@dataclass(frozen=True)
class Step:
  id: str
  prompt: str
  hint: str
  kind: str             # ready / turn / center / full / gas / brake / button / blinker
  side: int = 0         # turn/full/blinker: -1=左, +1=右（相对 left_sign）；其余 0
  param: float = 0.0    # turn: 目标角度; center: 容差; gas/brake: 阈值
  hold_s: float = 0.0   # 条件需要连续保持多久（秒）
  timeout_s: float = 60.0


STEPS = (
  Step("ready", "准备：停在安全位置，挂 P 挡、保持车辆静止",
       "标定全程在原地完成，车辆不能移动", "ready", hold_s=1.0, timeout_s=90.0),
  Step("left90", "向左打方向约 90°",
       "慢慢打，打到大概 90° 即可", "turn", side=-1, param=90.0, hold_s=0.3, timeout_s=45.0),
  Step("center1", "把方向盘回正", "", "center", param=CENTER_DEG, hold_s=0.3, timeout_s=45.0),
  Step("right90", "向右打方向约 90°", "", "turn", side=1, param=90.0, hold_s=0.3, timeout_s=45.0),
  Step("center2", "把方向盘回正", "", "center", param=CENTER_DEG, hold_s=0.3, timeout_s=45.0),
  Step("left_full", "向左打死方向，保持 2 秒",
       "打到底后保持不动，系统会记录极限角度与扭矩", "full", side=-1, hold_s=1.5, timeout_s=45.0),
  Step("center3", "把方向盘回正", "", "center", param=CENTER_DEG, hold_s=0.3, timeout_s=45.0),
  Step("right_full", "向右打死方向，保持 2 秒",
       "打到底后保持不动", "full", side=1, hold_s=1.5, timeout_s=45.0),
  Step("center4", "把方向盘回正", "", "center", param=CENTER_DEG, hold_s=0.3, timeout_s=45.0),
  Step("gas", "P 挡下把油门踩到一半左右，保持 1 秒",
       "只有 P 挡才会放行油门步骤；D 挡踩油门会立即中止标定", "gas", param=0.5, hold_s=1.0, timeout_s=30.0),
  Step("brake", "P 挡下踩住刹车，保持 1 秒", "", "brake", param=0.5, hold_s=1.0, timeout_s=30.0),
  Step("button", "按一下方向盘上的任意按键（例如巡航 SET-）",
       "用于确认按键信号能读到", "button", hold_s=0.0, timeout_s=30.0),
  Step("blinker_left", "打开左转向灯，再关掉", "打一下左转向灯杆即可", "blinker", side=-1, hold_s=0.0, timeout_s=30.0),
  Step("blinker_right", "打开右转向灯，再关掉", "", "blinker", side=1, hold_s=0.0, timeout_s=30.0),
)

STEP_BY_ID = {s.id: s for s in STEPS}


# --------------------------------------------------------------------------- 采样

def sample_from_car_state(cs, t: float) -> dict:
  """capnp CarState（或测试里的假对象）→ 一帧标定采样。

  只取标定用得到的字段：转角 / 驾驶员扭矩 / EPS 主扭矩 / 踏板 / 挡位 / 车速 /
  转向灯 / 按键事件名。
  """
  buttons = []
  try:
    for ev in cs.buttonEvents:
      buttons.append(str(ev.type))
  except Exception:
    pass
  return {
    "t": round(float(t), 3),
    "v_ego": float(cs.vEgo),
    "gear": str(cs.gearShifter),
    "steer_deg": float(cs.steeringAngleDeg),
    "driver_torque": float(cs.steeringTorque),
    "eps_torque": float(cs.steeringTorqueEps),
    "gas": float(cs.gas),
    "brake": float(cs.brake),
    "left_blinker": bool(cs.leftBlinker),
    "right_blinker": bool(cs.rightBlinker),
    "buttons": buttons,
  }


def make_sample(t: float = 0.0, **kw) -> dict:
  """测试/回放用的采样构造器：只给关心的字段，其余取默认值。"""
  base = {
    "t": round(float(t), 3),
    "v_ego": 0.0,
    "gear": "park",
    "steer_deg": 0.0,
    "driver_torque": 0.0,
    "eps_torque": 0.0,
    "gas": 0.0,
    "brake": 0.0,
    "left_blinker": False,
    "right_blinker": False,
    "buttons": [],
  }
  base.update(kw)
  return base


# --------------------------------------------------------------------------- 会话状态机

class CalibSession:
  """一次原地标定会话：update(sample) 推进；危险动作立即进入 aborted。"""

  def __init__(self, started_wall: float = 0.0):
    self.started_wall = float(started_wall)
    self.state = "running"          # running / done / aborted
    self.index = 0
    self.error = ""
    self.left_sign = 0              # +1 / -1：本车「向左」对应的 steeringAngleDeg 符号；0=未定
    self.first_t = None
    self.last_t = None
    self.samples = 0
    self._step_started_t = None
    self._cond_since = None
    self._seen_blinker = False
    self._step_times = []           # [(step_id, started_t, completed_t)]
    self.meas = {
      "left90_driver_torque": 0.0, "left90_eps_torque": 0.0,
      "right90_driver_torque": 0.0, "right90_eps_torque": 0.0,
      "left_full_driver_torque": 0.0, "left_full_eps_torque": 0.0,
      "right_full_driver_torque": 0.0, "right_full_eps_torque": 0.0,
      "gas_max": 0.0, "brake_max": 0.0,
      "buttons": [], "blinker_left": False, "blinker_right": False,
    }

  # ------------------------------------------------------------ 只读属性

  @property
  def step(self):
    return STEPS[self.index] if self.index < len(STEPS) else None

  @property
  def step_id(self) -> str:
    s = self.step
    return s.id if s is not None else "done"

  @property
  def prompt(self) -> str:
    s = self.step
    return s.prompt if s is not None else "标定完成"

  @property
  def hint(self) -> str:
    s = self.step
    return s.hint if s is not None else ""

  @property
  def total(self) -> int:
    return len(STEPS)

  @property
  def progress(self) -> float:
    return min(1.0, self.index / float(len(STEPS)))

  # ------------------------------------------------------------ 推进

  def stop(self) -> str:
    """用户主动停止。"""
    if self.state == "running":
      return self._abort("用户停止")
    return self.state

  def _abort(self, reason: str) -> str:
    self.state = "aborted"
    self.error = reason
    return self.state

  def update(self, sample: dict) -> str:
    if self.state != "running":
      return self.state

    t = float(sample.get("t", 0.0))
    if self.first_t is None:
      self.first_t = t
    self.last_t = t
    self.samples += 1

    # ---- 安全断言（任何步骤都生效）
    v_ego = float(sample.get("v_ego", 0.0))
    if abs(v_ego) > MOVE_ABORT_MS:
      return self._abort(f"车辆在移动（{abs(v_ego) * 3.6:.1f} km/h），已中止标定")
    gear = sample.get("gear", "")
    gas = float(sample.get("gas", 0.0))
    if not is_park(gear) and gas > GAS_ABORT:
      return self._abort("检测到非 P 挡踩油门，已中止标定")

    step = self.step
    if step is None:
      self.state = "done"
      return self.state
    if self._step_started_t is None:
      self._step_started_t = t
    if t - self._step_started_t > step.timeout_s:
      return self._abort(f"步骤超时：{step.prompt}")

    steer = float(sample.get("steer_deg", 0.0))
    driver = float(sample.get("driver_torque", 0.0))
    eps = float(sample.get("eps_torque", 0.0))

    # 满舵步骤里持续记录该方向的扭矩峰值（不只记最后一帧）
    if step.kind == "full" and self.left_sign:
      d = steer * self.left_sign
      if (step.side < 0 and d >= FULL_LOCK_DEG) or (step.side > 0 and d <= -FULL_LOCK_DEG):
        key = "left" if step.side < 0 else "right"
        self.meas[f"{key}_full_driver_torque"] = max(self.meas[f"{key}_full_driver_torque"], abs(driver))
        self.meas[f"{key}_full_eps_torque"] = max(self.meas[f"{key}_full_eps_torque"], abs(eps))

    # 油门 / 刹车：整个步骤里记最大值（只在 P 挡时）
    if step.kind == "gas" and is_park(gear):
      self.meas["gas_max"] = max(self.meas["gas_max"], gas)
    if step.kind == "brake" and is_park(gear):
      self.meas["brake_max"] = max(self.meas["brake_max"], float(sample.get("brake", 0.0)))

    cond = self._step_condition(step, sample)
    if cond:
      if self._cond_since is None:
        self._cond_since = t
      if t - self._cond_since >= step.hold_s - 1e-9:
        return self._complete_step(step, t, sample)
    else:
      self._cond_since = None
    return self.state

  def _step_condition(self, step: Step, sample: dict) -> bool:
    kind = step.kind
    steer = float(sample.get("steer_deg", 0.0))
    gear = sample.get("gear", "")

    if kind == "ready":
      return is_park(gear) and abs(float(sample.get("v_ego", 0.0))) < READY_VEGO_MS

    if kind == "turn":
      if step.side < 0 and self.left_sign == 0:
        # 第一次向左打：本车符号未知，按幅值判定，完成时再记下符号
        return abs(steer) >= step.param
      d = steer * (self.left_sign or 1)
      return d >= step.param if step.side < 0 else d <= -step.param

    if kind == "center":
      d = steer * (self.left_sign or 1)
      return abs(d) <= step.param

    if kind == "full":
      if not self.left_sign:
        return False
      d = steer * self.left_sign
      return d >= FULL_LOCK_DEG if step.side < 0 else d <= -FULL_LOCK_DEG

    if kind == "gas":
      return is_park(gear) and float(sample.get("gas", 0.0)) >= step.param

    if kind == "brake":
      return is_park(gear) and float(sample.get("brake", 0.0)) >= step.param

    if kind == "button":
      return len(sample.get("buttons") or []) > 0

    if kind == "blinker":
      on = bool(sample.get("left_blinker" if step.side < 0 else "right_blinker"))
      if on:
        self._seen_blinker = True
        if step.side < 0:
          self.meas["blinker_left"] = True
        else:
          self.meas["blinker_right"] = True
        return False
      return self._seen_blinker

    return False

  def _complete_step(self, step: Step, t: float, sample: dict) -> str:
    steer = float(sample.get("steer_deg", 0.0))
    if step.id == "left90":
      self.left_sign = 1 if steer > 0 else -1
      self.meas["left90_driver_torque"] = float(sample.get("driver_torque", 0.0))
      self.meas["left90_eps_torque"] = float(sample.get("eps_torque", 0.0))
    elif step.id == "right90":
      self.meas["right90_driver_torque"] = float(sample.get("driver_torque", 0.0))
      self.meas["right90_eps_torque"] = float(sample.get("eps_torque", 0.0))
    elif step.id == "button":
      seen = list(self.meas["buttons"])
      for b in (sample.get("buttons") or []):
        if b not in seen:
          seen.append(b)
      self.meas["buttons"] = seen

    self._step_times.append((step.id, self._step_started_t, t))
    self.index += 1
    self._step_started_t = None
    self._cond_since = None
    self._seen_blinker = False
    if self.index >= len(STEPS):
      self.state = "done"
    return self.state

  # ------------------------------------------------------------ 输出

  def measurements(self) -> dict:
    out = dict(self.meas)
    out["buttons"] = list(self.meas["buttons"])
    return out

  def summary(self, samples=None) -> dict:
    """会话摘要：会话状态 + 采样分析（转角 / 摩擦粗估）+ 各步骤测量值。"""
    out = {
      "version": 1,
      "state": self.state,
      "error": self.error,
      "steps_done": self.index,
      "steps_total": len(STEPS),
      "left_sign": self.left_sign,
      "step_times": [list(x) for x in self._step_times],
    }
    out.update(analyze_samples(samples or [], left_sign=self.left_sign))
    out.update(self.measurements())
    out["duration_s"] = round(max(0.0, (self.last_t or 0.0) - (self.first_t or 0.0)), 2)
    return out


# --------------------------------------------------------------------------- 采样分析（设备端摘要 / PC 工具共用）

def _friction_est(samples: list, left_sign: int, target: float = 90.0):
  """力矩-转角滞回粗估摩擦扭矩：同一角度「往外打」与「往回回」的驾驶员扭矩差的一半。

  只是粗估（受 EPS 助力曲线、打方向速度影响），给标定一个量级参考；样本不足返回 None。
  """
  out_vals = []
  in_vals = []
  prev_d = None
  for s in samples:
    d = float(s.get("steer_deg", 0.0)) * left_sign
    if prev_d is not None:
      a, b = abs(prev_d), abs(d)
      if a < target <= b:
        out_vals.append(abs(float(s.get("driver_torque", 0.0))))
      elif a >= target > b:
        in_vals.append(abs(float(s.get("driver_torque", 0.0))))
    prev_d = d
  if not out_vals or not in_vals:
    return None
  est = (sum(out_vals) / len(out_vals) - sum(in_vals) / len(in_vals)) / 2.0
  return round(est, 2) if est > 0 else None


def analyze_samples(samples, left_sign: int = 0) -> dict:
  """从采样序列算转角量程与摩擦粗估。left_sign=0 时按第一次 |转角|>=90 自动推断。"""
  samples = list(samples)
  if not samples:
    return {"samples": 0, "duration_s": 0.0, "left_sign": left_sign,
            "steer_left_deg": 0.0, "steer_right_deg": 0.0, "steer_range_deg": 0.0,
            "friction_est": None}
  if not left_sign:
    left_sign = 1
    for s in samples:
      v = float(s.get("steer_deg", 0.0))
      if abs(v) >= 90.0:
        left_sign = 1 if v > 0 else -1
        break
  max_left = 0.0
  max_right = 0.0
  for s in samples:
    d = float(s.get("steer_deg", 0.0)) * left_sign
    if d > max_left:
      max_left = d
    if -d > max_right:
      max_right = -d
  t0 = float(samples[0].get("t", 0.0))
  t1 = float(samples[-1].get("t", t0))
  return {
    "samples": len(samples),
    "duration_s": round(max(0.0, t1 - t0), 2),
    "left_sign": left_sign,
    "steer_left_deg": round(max_left, 1),
    "steer_right_deg": round(max_right, 1),
    "steer_range_deg": round(max_left + max_right, 1),
    "friction_est": _friction_est(samples, left_sign),
  }


def human_summary(summary: dict) -> str:
  """摘要 → 一行中文（设置页 / 日志用）。没有可展示内容返回空串。"""
  def num(key, default=0.0):
    v = summary.get(key, default)
    return float(v) if isinstance(v, (int, float)) else default

  parts = []
  if num("steer_left_deg") or num("steer_right_deg"):
    parts.append(f"左 {num('steer_left_deg'):.0f}° / 右 {num('steer_right_deg'):.0f}°")
  td_l, td_r = num("left_full_driver_torque"), num("right_full_driver_torque")
  if td_l or td_r:
    parts.append(f"满舵扭矩 左 {td_l:.1f} / 右 {td_r:.1f}")
  if num("gas_max"):
    parts.append(f"油门 {num('gas_max') * 100:.0f}%")
  btns = summary.get("buttons") or []
  if btns:
    parts.append("按键 " + "/".join(str(b) for b in btns[:3]))
  if summary.get("friction_est") is not None:
    parts.append(f"摩擦≈{float(summary['friction_est']):.2f}")
  return " · ".join(parts)
