"""自定义 ACC 速度步进（纯逻辑，不依赖 openpilot / cereal）。

对应 docs/28 P1-3 的「自定义 ACC 速度步进」：
  * 默认关闭，关闭时步进与原版 `cruise.py` 完全一致（短按 1，长按 5）；
  * 开启后短按 / 长按分别使用 `EplAccShortStep` / `EplAccLongStep`；
  * 参数每 100 次调用（约 1 s）重读一次，改设置不需要重启 card。

0.10.x 的 BYD 走 `VCruiseHelper._update_v_cruise_non_pcm()`（pcmCruise 默认 False），
步进值同时影响 openpilot 自己的 vCruise 与纵向控制；原车 ACC 自己的设定值仍由
车机按键决定。这里只负责算出「一次按键应该加减多少 km/h」。
"""

from __future__ import annotations

PARAM_ENABLED = "EplAccSpeedStepEnabled"
PARAM_SHORT_STEP = "EplAccShortStep"
PARAM_LONG_STEP = "EplAccLongStep"

SHORT_STEP_MIN = 1
SHORT_STEP_MAX = 10
LONG_STEP_MIN = 1
LONG_STEP_MAX = 30
DEFAULT_SHORT_STEP = 1
DEFAULT_LONG_STEP = 5

# 与 0.10.x `common/constants.py` 的 round(CV.MPH_TO_KPH, 1) 一致。
IMPERIAL_STEP_KPH = 1.6
METRIC_STEP_KPH = 1.0

READ_EVERY = 100


def _as_bool(value) -> bool:
  if value is None:
    return False
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("utf-8", "replace")
  if isinstance(value, str):
    return value.strip().lower() in ("1", "true", "yes", "on")
  return bool(value)


def _as_int(value, default: int) -> int:
  if value is None:
    return default
  if isinstance(value, (bytes, bytearray)):
    value = value.decode("ascii", "ignore")
  try:
    return int(float(str(value).strip() or default))
  except (TypeError, ValueError):
    return default


def clamp_step(value, lo: int, hi: int, default: int) -> int:
  v = _as_int(value, default)
  return lo if v < lo else (hi if v > hi else v)


def read_config(params) -> tuple[bool, int, int]:
  """读 Params -> (enabled, short_step, long_step)；异常/缺失回落默认。"""
  def get(key):
    try:
      return params.get(key)
    except Exception:
      return None

  enabled = False
  try:
    enabled = bool(params.get_bool(PARAM_ENABLED))
  except Exception:
    enabled = _as_bool(get(PARAM_ENABLED))

  short = clamp_step(get(PARAM_SHORT_STEP), SHORT_STEP_MIN, SHORT_STEP_MAX, DEFAULT_SHORT_STEP)
  long = clamp_step(get(PARAM_LONG_STEP), LONG_STEP_MIN, LONG_STEP_MAX, DEFAULT_LONG_STEP)
  return enabled, short, long


def step_delta(is_metric: bool, long_press: bool, enabled: bool,
               short_step: int, long_step: int,
               metric_step: float = METRIC_STEP_KPH,
               imperial_step: float = IMPERIAL_STEP_KPH) -> float:
  """一次按键的 vCruise 增量（km/h，正数；方向由调用方决定）。"""
  base = metric_step if is_metric else imperial_step
  if not enabled:
    return base * (5 if long_press else 1)
  short = max(SHORT_STEP_MIN, min(SHORT_STEP_MAX, int(short_step)))
  long = max(LONG_STEP_MIN, min(LONG_STEP_MAX, int(long_step)))
  return base * (long if long_press else short)


def epl_acc_step(helper, is_metric: bool, long_press: bool,
                 imperial_step: float = IMPERIAL_STEP_KPH,
                 params_factory=None) -> float:
  """给 `VCruiseHelper._update_v_cruise_non_pcm` 调用：带缓存的步进值。

  helper 上缓存 `_epl_step_tick` / `_epl_step_cfg`，不修改 helper 的其它状态。
  任何读取异常都退化为关闭（等价官方行为），绝不影响巡航控制。
  """
  tick = int(getattr(helper, "_epl_step_tick", 0) or 0) + 1
  helper._epl_step_tick = tick
  if tick == 1 or tick % READ_EVERY == 0 or not hasattr(helper, "_epl_step_cfg"):
    try:
      if params_factory is None:
        from openpilot.common.params import Params
        params = Params()
      else:
        params = params_factory()
      cfg = read_config(params)
    except Exception:
      cfg = (False, DEFAULT_SHORT_STEP, DEFAULT_LONG_STEP)
    helper._epl_step_cfg = cfg
  enabled, short, long = helper._epl_step_cfg
  return step_delta(is_metric, long_press, enabled, short, long,
                    imperial_step=imperial_step)
