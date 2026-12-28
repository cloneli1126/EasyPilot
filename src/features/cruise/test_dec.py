"""dynamic_experimental_control (DEC) 纯逻辑测试（无 openpilot 依赖）。

运行：python src/features/cruise/test_dec.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import dynamic_experimental_control as DEC  # noqa: E402


class _Params:
  def __init__(self, values=None):
    self.values = dict(values or {})

  def get(self, key):
    return self.values.get(key)


class _Controller:
  pass


def _drive(dec, frames, **kw):
  args = dict(enabled=True, master_experimental=True, v_ego=12.0, pred_end_x=120.0,
              horizon_s=10.0, lead_conf=0.0, standstill=False, dt=0.05)
  args.update(kw)
  out = None
  for _ in range(frames):
    out = dec.update(**args)
  return out


def test_disabled_and_master_off():
  dec = DEC.DynamicExperimentalControl()
  # DEC 关闭：完全跟随母开关 ExperimentalMode
  assert dec.update(False, False, 5.0, 0.0, 10.0, 0.0, False, 0.05) is False
  assert dec.update(False, True, 25.0, 250.0, 10.0, 1.0, False, 0.05) is True
  # DEC 开但母开关关：永远 acc
  assert _drive(dec, 100, master_experimental=False, v_ego=3.0, pred_end_x=5.0) is False


def test_read_enabled_and_helpers():
  assert DEC.read_enabled(_Params()) is False
  for truthy in ("1", "true", b"1", "yes", True, 1):
    assert DEC.read_enabled(_Params({DEC.PARAM_DEC_ENABLED: truthy})) is True
  for falsy in ("0", b"false", False, None, "abc"):
    assert DEC.read_enabled(_Params({DEC.PARAM_DEC_ENABLED: falsy})) is False

  # 匀速预测：末端 = v*10 -> 无紧迫度
  assert DEC.slowdown_urgency(15.0, 150.0) == 0.0
  # 预测 10s 只走 60m（应走 150m）-> 0.6
  u = DEC.slowdown_urgency(15.0, 60.0)
  assert abs(u - 0.6) < 1e-9
  assert DEC.slowdown_urgency(0.2, 0.0) == 0.0
  assert DEC.slowdown_urgency(15.0, 0.0) == 0.0
  assert DEC.slowdown_urgency("bad", "bad") == 0.0

  assert DEC.lead_confidence(False, 0.9, 0.0) == 0.0
  assert DEC.lead_confidence(True, 0.0, 0.0) == 0.5
  assert DEC.lead_confidence(True, 0.8, 0.2) == 0.8
  assert DEC.lead_confidence(False, 0.0, 0.7) == 0.7
  assert DEC.lead_confidence(False, 0.0, 2.0) == 1.0


def test_city_no_lead_switches_to_blended_then_highway_back():
  dec = DEC.DynamicExperimentalControl()
  # 初始先按 acc（不会瞬间切）
  assert dec.update(True, True, 5.0, 50.0, 10.0, 0.0, False, 0.05) is False
  # 低速城市无前车：10 帧保持后切 blended
  assert _drive(dec, 12, v_ego=5.0, pred_end_x=50.0) is True
  assert dec.last_urgency == 0.0
  # 上高速（25 m/s，无减速需求）：保持期后切回 acc
  assert _drive(dec, 12, v_ego=25.0, pred_end_x=250.0) is False
  # 高速但预测要停车（末端 150m vs 250m -> urgency 0.4）：滤波后切 blended
  assert _drive(dec, 30, v_ego=25.0, pred_end_x=150.0) is True


def test_lead_favors_acc_but_urgency_overrides():
  dec = DEC.DynamicExperimentalControl()
  # 低速城市但有稳定前车、无减速需求 -> acc（前车限制 p<=0.25）
  assert _drive(dec, 30, v_ego=5.0, pred_end_x=50.0, lead_conf=0.8) is False
  p, u = dec.target_probability(5.0, 50.0, 0.8)
  assert p <= DEC.LEAD_CAP_P and u == 0.0
  # 同样有前车，但预测前方要减速（urgency>=0.3）-> blended
  p2, u2 = dec.target_probability(5.0, 20.0, 0.8)
  assert u2 >= DEC.URGENCY_THRESHOLD and p2 >= DEC.URGENCY_FLOOR_P
  assert _drive(dec, 20, v_ego=5.0, pred_end_x=20.0, lead_conf=0.8) is True


def test_min_hold_prevents_rapid_flapping():
  dec = DEC.DynamicExperimentalControl()
  # 第一帧即使满足条件也不能立即切（hold_frames < 10）
  out = dec.update(True, True, 5.0, 50.0, 10.0, 0.0, False, 0.05)
  assert out is False
  # 第 10 帧切换为 blended
  out = _drive(dec, 9, v_ego=5.0, pred_end_x=50.0)
  assert out is True
  # 切换后立刻给高速信号，9 帧内仍保持 blended
  out = _drive(dec, 9, v_ego=25.0, pred_end_x=250.0)
  assert out is True
  # 再 1 帧（保持期满 + 滤波降下来）才切回 acc（滤波 tau 0.6s 需多帧）
  out = _drive(dec, 40, v_ego=25.0, pred_end_x=250.0)
  assert out is False


def test_standstill_holds_mode():
  dec = DEC.DynamicExperimentalControl()
  assert _drive(dec, 15, v_ego=5.0, pred_end_x=50.0) is True
  # 停车时即使车速为 0 / 预测距离短，也保持 blended
  assert _drive(dec, 50, v_ego=0.0, pred_end_x=0.0, standstill=True) is True


def test_cached_wrapper_and_fallback():
  c = _Controller()
  calls = {"n": 0}

  def factory_on():
    calls["n"] += 1
    return _Params({DEC.PARAM_DEC_ENABLED: "1"})

  # 关闭 DEC 的母开关：返回母开关
  assert DEC.epl_dec_experimental(c, False, 5.0, 50.0, 10.0, 0.0, False, 0.05,
                                  params_factory=factory_on) is False
  assert calls["n"] == 1
  # 开母开关 + DEC：先 acc，跑够帧数后 blended
  res = None
  for _ in range(15):
    res = DEC.epl_dec_experimental(c, True, 5.0, 50.0, 10.0, 0.0, False, 0.05,
                                   params_factory=factory_on)
  assert res is True
  assert calls["n"] == 1  # 20 帧内只读一次 Params

  c2 = _Controller()

  def boom():
    raise RuntimeError("no params")

  # 读 Params 失败回落关闭：始终等于母开关
  for _ in range(15):
    assert DEC.epl_dec_experimental(c2, True, 5.0, 50.0, 10.0, 0.0, False, 0.05,
                                    params_factory=boom) is True


def main():
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
  for t in tests:
    t()
    print(f"PASS {t.__name__}")
  print(f"{len(tests)}/{len(tests)} passed")


if __name__ == "__main__":
  main()
