"""本树没有 sunnypilot 的 Lagd 参数；保留同签名入口，默认直接沿用 liveDelay。"""


def get_lat_delay(params, stock_lat_delay: float) -> float:
  try:
    if params.get_bool("LagdToggle"):
      return float(params.get("LagdValueCache", return_default=True))
  except Exception:
    pass
  return stock_lat_delay
