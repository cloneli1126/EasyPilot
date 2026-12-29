"""角标逻辑（纯函数，零 raylib / 零 openpilot 依赖）。

拆出来的原因和 mads.py 一样：能单测的东西不要绑在渲染里。这里只吃一份普通 dict，
吐出"该显示什么"，颜色和像素交给 onroad_chip.py。
"""

from __future__ import annotations

# 与 cereal 的 LaneChangeState 枚举同名
CHANGING = "laneChangeStarting"
FINISHING = "laneChangeFinishing"
PRE = "preLaneChange"

# 显示顺序即优先级：先事件，后常态
EVENT_KEYS = ("changing", "waiting", "blindspot", "latched")
STATUS_KEYS = ("lat_only",)


def update_latch(prev_state, state, direction, left_blinker, right_blinker, latched, latch_dir):
  """跟踪"已变道一次、灯还开着"的 latch 提示（纯状态机，每帧调一次）。

  ALC 一次打灯只变一条道：变道结束（changing/finishing 落下）后灯还没关，
  就说明要松杆才能再变；灯一关 latch 就清掉。返回 (latched, latch_dir)。
  """
  if not (left_blinker or right_blinker):
    return False, None
  if prev_state in (CHANGING, FINISHING) and state not in (CHANGING, FINISHING, PRE):
    side = direction if direction in ("left", "right") else ("left" if left_blinker else "right")
    return True, side
  return latched, latch_dir


def compute_chips(s: dict) -> list[dict]:
  """给一份状态快照，返回要画的角标（最多两个，常量的在前）。

  优先级：横向独立 > 正在变道 > 等变道 > 盲区挡路。
  横向独立排第一是因为它解释的是"整体没激活但方向盘还在动"这件反直觉的事；
  事件类角标只是补充说明此刻在做什么。

  盲区只拦不误放：只有「打了那侧转向灯」且「那侧盲区有车」才算，对侧占用不显示。
  """
  chips: list[dict] = []

  state = s.get("lane_change_state")
  direction = s.get("lane_change_direction")

  if bool(s.get("lat_active")) and not bool(s.get("op_active")):
    chips.append({"key": "lat_only", "dir": None})

  if state in (CHANGING, FINISHING):
    chips.append({"key": "changing", "dir": direction})
  elif state == PRE:
    chips.append({"key": "waiting", "dir": direction})
  else:
    if bool(s.get("left_blinker")) and bool(s.get("left_blindspot")):
      chips.append({"key": "blindspot", "dir": "left"})
    elif bool(s.get("right_blinker")) and bool(s.get("right_blindspot")):
      chips.append({"key": "blindspot", "dir": "right"})
    elif bool(s.get("latched")) and (bool(s.get("left_blinker")) or bool(s.get("right_blinker"))):
      chips.append({"key": "latched", "dir": s.get("latch_dir")})

  return chips
