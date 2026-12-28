"""起步提速 / 拟人停车档位（docs/28 P2-2，纯逻辑，不依赖 openpilot / cereal）。

对应 c3 的「起步提速」「拟人停车」（关 / 标准 / 强）：

  * 起步提速 `EplStartAccelMode`：在 longcontrol 的 starting 状态里，
    把 `CP.startAccel`（唐 DM-i 起点 0.8 m/s²）乘以档位系数；
    关 = 1.0（官方原值），标准 = 1.25，强 = 1.5。
  * 拟人停车 `EplStopAccelMode`：在 stopping 状态里，把 `CP.stopAccel`
    （唐 DM-i 起点 -0.5 m/s²）乘以档位系数；系数 < 1 让最终减速更柔和：
    关 = 1.0，标准 = 0.8（-0.4），强 = 0.6（-0.3）。

默认关闭：两个档位都是 0 时返回的数值与 `CP.startAccel` / `CP.stopAccel` 逐位相同，
longcontrol 行为等价官方。所有档位都是**起始标定值**，以实车舒适性对比为准（docs/31 §5
同类口径），修改只影响 openpilot 的加速度输出，不写 CAN。
"""

from __future__ import annotations

PARAM_START_MODE = "EplStartAccelMode"
PARAM_STOP_MODE = "EplStopAccelMode"

MODE_OFF = 0
MODE_STANDARD = 1
MODE_STRONG = 2
MODE_MAX = MODE_STRONG
MODE_LABELS = ("关", "标准", "强")

# 档位系数：下标 = 档位值（0 关 / 1 标准 / 2 强）
START_SCALES = (1.0, 1.25, 1.5)
STOP_SCALES = (1.0, 0.8, 0.6)

READ_EVERY = 100  # longcontrol 100 Hz -> 约 1 s 重读一次 Params


def _as_int(value, default: int = 0) -> int:
  if value is None:
    return default
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("ascii", "ignore")
  try:
    return int(float(str(value).strip() or default))
  except (TypeError, ValueError):
    return default


def clamp_mode(value) -> int:
  v = _as_int(value, MODE_OFF)
  return MODE_OFF if v < MODE_OFF else (MODE_MAX if v > MODE_MAX else v)


def read_config(params) -> tuple[int, int]:
  """读 Params -> (start_mode, stop_mode)；缺失 / 异常回落 (0, 0)。"""
  def get(key):
    try:
      return params.get(key)
    except Exception:
      return None

  return (clamp_mode(get(PARAM_START_MODE)), clamp_mode(get(PARAM_STOP_MODE)))


def scale_start(accel, mode) -> float:
  """起步加速度按档位缩放；非法输入原样返回。"""
  try:
    value = float(accel)
  except (TypeError, ValueError):
    return 0.0
  m = clamp_mode(mode)
  if m == MODE_OFF:
    return value
  return value * START_SCALES[m]


def scale_stop(accel, mode) -> float:
  """停车减速度按档位缩放（负值乘 <1 系数 = 更柔和）；非法输入原样返回。"""
  try:
    value = float(accel)
  except (TypeError, ValueError):
    return 0.0
  m = clamp_mode(mode)
  if m == MODE_OFF:
    return value
  return value * STOP_SCALES[m]


def apply_levels(start_accel, stop_accel, start_mode, stop_mode) -> tuple[float, float]:
  """(CP.startAccel, CP.stopAccel, 起步档位, 停车档位) -> 实际使用的 (start, stop)。"""
  return scale_start(start_accel, start_mode), scale_stop(stop_accel, stop_mode)


def epl_accel_profile(controller, start_accel, stop_accel, params_factory=None) -> tuple[float, float]:
  """给 longcontrol.update 每拍调用：带缓存的档位系数。

  controller 上缓存 `_epl_acc_tick` / `_epl_acc_cfg`，不改其它状态。
  任何读取异常都回落 (0, 0)（官方原值），绝不影响纵向控制。
  """
  tick = int(getattr(controller, "_epl_acc_tick", 0) or 0) + 1
  controller._epl_acc_tick = tick
  if tick == 1 or tick % READ_EVERY == 0 or not hasattr(controller, "_epl_acc_cfg"):
    try:
      if params_factory is None:
        from openpilot.common.params import Params
        params = Params()
      else:
        params = params_factory()
      cfg = read_config(params)
    except Exception:
      cfg = (MODE_OFF, MODE_OFF)
    controller._epl_acc_cfg = cfg
  start_mode, stop_mode = controller._epl_acc_cfg
  return apply_levels(start_accel, stop_accel, start_mode, stop_mode)
