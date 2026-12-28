"""epl_visual_settings 的纯逻辑测试（无外部依赖）。

运行：python src/features/ui/test_visual_settings.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
  sys.path.insert(0, HERE)

import epl_visual_settings as VS  # noqa: E402


class _Params:
  """最小 Params stub：get/get_bool，支持 bool 键存成 "1"/"0"。"""

  def __init__(self, values=None, raise_keys=()):
    self.values = dict(values or {})
    self.raise_keys = set(raise_keys)

  def get(self, key):
    if key in self.raise_keys:
      raise KeyError(key)
    return self.values.get(key)

  def get_bool(self, key):
    if key in self.raise_keys:
      raise KeyError(key)
    v = self.values.get(key)
    if v is None:
      return False
    if isinstance(v, (bytes, bytearray)):
      v = v.decode("utf-8", "replace")
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def test_defaults_all_off():
  s = VS.read_visual_settings(_Params())
  assert s == VS.DEFAULT_VISUAL_SETTINGS
  assert not any((s.show_turn_signals, s.hide_speed, s.show_true_speed, s.blindspot_warning,
                  s.rainbow_mode, s.standstill_timer, s.lead_start_alert,
                  s.disable_gps_alert, s.high_quality_video))
  assert s.lead_data_mode == 0 and s.dev_ui_pos == 0


def test_read_all_enabled():
  p = _Params({
    VS.PARAM_SHOW_TURN_SIGNALS: "1",
    VS.PARAM_HIDE_SPEED: "1",
    VS.PARAM_SHOW_TRUE_SPEED: "1",
    VS.PARAM_LEAD_DATA_MODE: "4",
    VS.PARAM_DEV_UI_POS: "2",
    VS.PARAM_BLINDSPOT_WARNING: "1",
    VS.PARAM_RAINBOW_MODE: "1",
    VS.PARAM_STANDSTILL_TIMER: "1",
    VS.PARAM_LEAD_START_ALERT: "1",
    VS.PARAM_DISABLE_GPS_ALERT: "1",
    VS.PARAM_HIGH_QUALITY_VIDEO: "1",
    VS.PARAM_SPEED_LIMIT_CRUISE: "1",
  })
  s = VS.read_visual_settings(p)
  assert s.show_turn_signals and s.hide_speed and s.show_true_speed
  assert s.lead_data_mode == 4 and s.dev_ui_pos == 2
  assert s.blindspot_warning and s.rainbow_mode and s.standstill_timer
  assert s.lead_start_alert and s.disable_gps_alert and s.high_quality_video
  assert s.speed_limit_cruise is True


def test_read_clamps_out_of_range_and_tolerates_bad_values():
  p = _Params({
    VS.PARAM_LEAD_DATA_MODE: "99",
    VS.PARAM_DEV_UI_POS: "-3",
    VS.PARAM_RAINBOW_MODE: "true",
  })
  s = VS.read_visual_settings(p)
  assert s.lead_data_mode == VS.LEAD_DATA_MAX
  assert s.dev_ui_pos == VS.DEV_UI_OFF
  assert s.rainbow_mode is True

  p2 = _Params({VS.PARAM_LEAD_DATA_MODE: "abc", VS.PARAM_HIDE_SPEED: b"1"})
  s2 = VS.read_visual_settings(p2)
  assert s2.lead_data_mode == 0
  assert s2.hide_speed is True


def test_read_survives_missing_keys():
  p = _Params({VS.PARAM_SHOW_TRUE_SPEED: "1"}, raise_keys=(VS.PARAM_HIDE_SPEED, VS.PARAM_RAINBOW_MODE))
  s = VS.read_visual_settings(p)
  assert s.show_true_speed is True
  assert s.hide_speed is False and s.rainbow_mode is False


def test_lead_data_off_is_empty():
  assert VS.lead_data_text(0, 12.0, -2.0, 20.0) == ""
  # 越界值夹到合法范围（99 -> ALL），不崩溃
  assert VS.lead_data_text(99, 12.0, 0.0, 10.0) == "12 m · +0 km/h · 1.2 s"


def test_lead_data_modes_metric():
  d, vr, ve = 25.0, -3.0, 20.0
  assert VS.lead_data_text(VS.LEAD_DATA_DISTANCE, d, vr, ve) == "25 m"
  assert VS.lead_data_text(VS.LEAD_DATA_SPEED, d, vr, ve) == "-11 km/h"
  assert VS.lead_data_text(VS.LEAD_DATA_TIME, d, vr, ve) == "1.2 s"
  assert VS.lead_data_text(VS.LEAD_DATA_ALL, d, vr, ve) == "25 m · -11 km/h · 1.2 s"


def test_lead_data_imperial():
  d, vr, ve = 30.48, 4.4704, 20.0  # 100ft, +10mph
  assert VS.lead_data_text(VS.LEAD_DATA_DISTANCE, d, vr, ve, metric=False) == "100 ft"
  assert VS.lead_data_text(VS.LEAD_DATA_SPEED, d, vr, ve, metric=False) == "+10 mph"


def test_lead_data_time_needs_ego_moving():
  # 静止时时间无意义，ALL 里跳过时间项
  assert VS.lead_data_text(VS.LEAD_DATA_TIME, 10.0, 0.0, 0.0) == ""
  assert VS.lead_data_text(VS.LEAD_DATA_ALL, 10.0, 0.0, 0.0) == "10 m · +0 km/h"


def test_lead_data_negative_or_invalid_distance():
  assert VS.lead_data_text(VS.LEAD_DATA_DISTANCE, -5.0) == ""
  assert VS.lead_data_text(VS.LEAD_DATA_DISTANCE, "oops") == ""


def test_rainbow_color_varies_with_time_and_index():
  c0 = VS.rainbow_lane_color(0.0, 0, 0.7)
  assert len(c0) == 4 and c0[3] == 178
  c1 = VS.rainbow_lane_color(1.7, 0, 0.7)
  assert c1[:3] != c0[:3]
  c2 = VS.rainbow_lane_color(0.0, 1, 0.7)
  assert c2[:3] != c0[:3]
  # alpha 夹紧
  assert VS.rainbow_lane_color(0.0, 0, 2.0)[3] == 255
  assert VS.rainbow_lane_color(0.0, 0, -1.0)[3] == 0


def test_blindspot_warning_side():
  assert VS.blindspot_warning_side(False, False) is None
  assert VS.blindspot_warning_side(True, False) == "left"
  assert VS.blindspot_warning_side(False, True) == "right"
  assert VS.blindspot_warning_side(True, True) == "both"


def test_format_mmss_and_standstill_text():
  assert VS.format_mmss(0) == "00:00"
  assert VS.format_mmss(7.9) == "00:07"
  assert VS.format_mmss(83) == "01:23"
  assert VS.format_mmss(-4) == "00:00"
  assert VS.standstill_text(12) == "静止 00:12"


def test_calibration_overlay_text():
  assert VS.calibration_overlay_text(VS.CAL_STATUS_CALIBRATED, 100, 50) == ""
  assert VS.calibration_overlay_text(VS.CAL_STATUS_INVALID, 30, 50) == ""
  assert VS.calibration_overlay_text(VS.CAL_STATUS_UNCALIBRATED, 0, 0) == \
    "校准进行中：0% / 车速需高于 24 km/h"
  assert VS.calibration_overlay_text(VS.CAL_STATUS_RECALIBRATING, 42, 30) == "校准进行中：42%"
  assert VS.calibration_overlay_text(VS.CAL_STATUS_UNCALIBRATED, 150, 30) == "校准进行中：100%"
  assert VS.calibration_overlay_text(VS.CAL_STATUS_UNCALIBRATED, 5, 0, metric=False) == \
    "校准进行中：5% / 车速需高于 15 mph"


def test_lead_start_alert_triggers_when_lead_pulls_away():
  a = VS.LeadStartAlert(hold_s=4.0, move_dist_m=1.5)
  assert a.update(0.1, 0.0, True, 10.0, 0.0) is False
  assert a.update(0.1, 0.0, True, 10.5, 0.1) is False
  assert a.update(0.1, 0.0, True, 12.0, 1.0) is True
  # 保持阶段即使前车停下也保持几秒
  assert a.update(1.0, 0.0, True, 12.0, 0.0) is True
  assert a.update(3.5, 0.0, True, 12.0, 0.0) is False


def test_lead_start_alert_triggers_on_relative_speed():
  a = VS.LeadStartAlert(hold_s=2.0, move_dist_m=5.0, move_speed_ms=0.8)
  assert a.update(0.1, 0.0, True, 10.0, 0.0) is False
  assert a.update(0.1, 0.0, True, 10.2, 0.9) is True


def test_lead_start_alert_clears_when_ego_moves():
  a = VS.LeadStartAlert(hold_s=10.0)
  a.update(0.1, 0.0, True, 10.0, 0.0)
  assert a.update(0.1, 0.0, True, 12.0, 1.0) is True
  assert a.update(0.1, 2.0, True, 14.0, 0.0) is False
  # 起步后重新停车、前车未动，不应误报
  assert a.update(0.1, 0.0, True, 14.0, 0.0) is False


def test_lead_start_alert_ignores_moving_ego_and_missing_lead():
  a = VS.LeadStartAlert()
  # 本车在走：前车车距再大也不触发
  for _ in range(20):
    assert a.update(0.1, 10.0, True, 40.0, 5.0) is False
  # 静止但前车丢失后重现：锚点重置，不应因丢失前的大车距误报
  a.update(0.1, 0.0, True, 5.0, 0.0)
  a.update(0.1, 0.0, False, 0.0, 0.0)
  assert a.update(0.1, 0.0, True, 20.0, 0.0) is False


def test_lead_start_alert_handles_bad_input():
  a = VS.LeadStartAlert()
  assert a.update(0.1, "x", True, 1.0) is False
  assert a.update(0.1, 0.0, True, "bad", "bad") is False


def test_speed_limit_offset_and_overspeed():
  # 默认关闭：原值显示，不报超速
  assert VS.effective_speed_limit_kph(80, 0) == 80
  assert VS.speed_limit_text(80, 0) == "80"
  assert VS.speed_limit_overspeed(100, 80, 0, False) is False
  # 偏移 +10 后限速 90，超速阈值 92
  assert VS.effective_speed_limit_kph(80, 10) == 90
  assert VS.speed_limit_text(80, 10) == "90"
  assert VS.speed_limit_overspeed(91, 80, 10, True) is False
  assert VS.speed_limit_overspeed(93, 80, 10, True) is True
  # 负偏移
  assert VS.speed_limit_text(80, -10) == "70"
  # 未知限速 / 偏移后 <=0 不显示、不报超速
  assert VS.speed_limit_text(0, 10) == ""
  assert VS.speed_limit_text(5, -10) == ""
  assert VS.speed_limit_overspeed(100, 5, -10, True) is False
  # 越界输入夹紧
  assert VS.effective_speed_limit_kph(80, 999) == 100
  assert VS.effective_speed_limit_kph(80, -999) == 60
  assert VS.speed_limit_text(80, 0, metric=False) == "50"


def test_read_speed_limit_settings():
  p = _Params({
    VS.PARAM_SPEED_LIMIT_OFFSET: "15",
    VS.PARAM_SPEED_LIMIT_ALERT: "1",
    VS.PARAM_SPEED_LIMIT_CRUISE: "1",
  })
  s = VS.read_visual_settings(p)
  assert s.speed_limit_offset_kph == 15
  assert s.speed_limit_alert is True
  assert s.speed_limit_cruise is True
  assert VS.read_visual_settings(_Params()).speed_limit_cruise is False
  p2 = _Params({VS.PARAM_SPEED_LIMIT_OFFSET: "99"})
  assert VS.read_visual_settings(p2).speed_limit_offset_kph == VS.SPEED_LIMIT_OFFSET_MAX
  assert VS.speed_limit_offset_index(5) == 3
  assert VS.speed_limit_offset_index(999) == 4
  assert VS.speed_limit_offset_index(-999) == 0


def test_read_p2_debug_settings():
  p = _Params({
    VS.PARAM_TUNING_CURVE_MODE: "2",
    VS.PARAM_STEER_LIMIT_TEST: "1",
    VS.PARAM_STEER_LIMIT_ROUNDS: "15",
  })
  s = VS.read_visual_settings(p)
  assert s.tuning_curve_mode == 2
  assert s.steer_limit_test is True
  assert s.steer_limit_rounds == 15
  d = VS.DEFAULT_VISUAL_SETTINGS
  assert d.tuning_curve_mode == 0 and d.steer_limit_test is False
  assert d.steer_limit_rounds == VS.STEER_LIMIT_ROUNDS_DEFAULT
  p2 = _Params({VS.PARAM_TUNING_CURVE_MODE: "99", VS.PARAM_STEER_LIMIT_ROUNDS: "-5"})
  s2 = VS.read_visual_settings(p2)
  assert s2.tuning_curve_mode == VS.TUNING_CURVE_MAX
  assert s2.steer_limit_rounds == VS.STEER_LIMIT_ROUNDS_MIN


def main():
  tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
  failed = 0
  for name, fn in tests:
    try:
      fn()
      print(f"ok   {name}")
    except AssertionError as e:
      failed += 1
      print(f"FAIL {name}: {e}")
  print(f"\n{len(tests) - failed}/{len(tests)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
