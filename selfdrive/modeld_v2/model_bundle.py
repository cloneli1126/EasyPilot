"""把 EasyPilot 模型选择器的安装结果桥接成 modeld_v2 期望的 bundle 对象。

原 sunnypilot 从 Params `ModelManager_ActiveBundle` 反序列化 bundle；本树保留
自己的 `EplModelActive` + 本地 manifest，这里只做最小适配，不复制整套模型管理器。
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Override:
  key: str
  value: str


@dataclass(frozen=True)
class Artifact:
  fileName: str


@dataclass(frozen=True)
class Model:
  artifact: Artifact


@dataclass(frozen=True)
class ActiveBundle:
  model_id: str
  name: str
  generation: int
  is20hz: bool
  overrides: tuple[Override, ...]
  models: tuple[Model, ...]
  model_path: str


def _decode(value) -> str:
  if value is None:
    return ""
  if isinstance(value, (bytes, bytearray)):
    return value.decode("utf-8", "replace").strip()
  return str(value).strip()


def get_active_bundle(params=None) -> ActiveBundle | None:
  """读取 EplModelActive 对应的公共 chunked 模型；stock/损坏都返回 None。"""
  try:
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    active_id = _decode(params.get("EplModelActive"))
    if not active_id or active_id == "stock":
      return None
    from openpilot.selfdrive.controls.lib import epl_models
    info = epl_models.active_bundle_info(active_id)
    if not info:
      return None
    overrides = tuple(Override(k, v) for k, v in info.get("overrides", {}).items())
    return ActiveBundle(
      model_id=info["id"],
      name=info["name"],
      generation=int(info.get("generation", 0) or 0),
      is20hz=bool(info.get("is_20hz", False)),
      overrides=overrides,
      models=(Model(Artifact(info["artifact"])),),
      model_path=info["path"],
    )
  except Exception:
    return None


def plan_x_idxs_helper(constants, plan, model_output) -> list[float]:
  # times at X_IDXS according to plan.
  LINE_T_IDXS = [np.nan] * constants.IDX_N
  LINE_T_IDXS[0] = 0.0
  plan_x = model_output['plan'][0, :, plan.POSITION][:, 0].tolist()
  for xidx in range(1, constants.IDX_N):
    tidx = 0
    # increment tidx until we find an element that's further away than the current xidx
    while tidx < constants.IDX_N - 1 and plan_x[tidx + 1] < constants.X_IDXS[xidx]:
      tidx += 1
    if tidx == constants.IDX_N - 1:
      # if the plan doesn't extend far enough, set plan_t to the max value (10s), then break
      LINE_T_IDXS[xidx] = constants.T_IDXS[constants.IDX_N - 1]
      break
    # interpolate to find `t` for the current xidx
    current_x_val = plan_x[tidx]
    next_x_val = plan_x[tidx + 1]
    p = (constants.X_IDXS[xidx] - current_x_val) / (next_x_val - current_x_val) if abs(
      next_x_val - current_x_val) > 1e-9 else float('nan')
    LINE_T_IDXS[xidx] = p * constants.T_IDXS[tidx + 1] + (1 - p) * constants.T_IDXS[tidx]
  return LINE_T_IDXS
