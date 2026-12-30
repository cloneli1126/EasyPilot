#!/usr/bin/env python3
"""桩环境渲染「行程」设置页：空态 + 有数据态（含活动行程）。"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_smoke  # noqa: E402

TREE = ui_smoke.TREE


def load_trip(tree):
  path = os.path.join(tree, "selfdrive", "ui", "layouts", "settings", "trip.py")
  spec = importlib.util.spec_from_file_location("trip_under_test", path)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def make_report():
  src = os.path.join(TREE, "epl", "src", "features", "trip")
  sys.path.insert(0, src)
  import epl_trip as T  # noqa: PLC0415
  now = int(os.environ.get("EPL_TRIP_TEST_NOW", "1798600000"))
  p = T.empty_trip_payload()
  p.update({
    "device_id": "dev1234567890", "trip_id": "dev1234567890_1798600000",
    "trip_start_time": now - 17 * 60, "trip_end_time": now,
    "total_distance": 12.46, "op_distance": 11.1,
    "total_duration": 17, "op_duration": 14, "continuous_op_duration": 4,
    "max_speed": 121.5, "avg_speed": 44.2, "max_single_distance": 5.0,
    "driver_takeover_count": 11, "forward_collision_warning_count": 0,
    "tailgating_handled_count": 6, "front_vehicle_static_warning_count": 6,
    "front_vehicle_brake_warning_count": 0, "front_vehicle_slow_warning_count": 0,
    "front_vehicle_start_reminder_count": 0, "lane_change_assist_count": 23,
    "max_temperature": 72.2, "min_temperature": 36.4, "avg_temperature": 63.4,
    "max_cpu_temperature": 73.5, "min_cpu_temperature": 42.0, "avg_cpu_temperature": 65.4,
    "max_cpu_usage": 114.5, "min_cpu_usage": 62.5, "avg_cpu_usage": 64.3,
    "max_memory_usage": 65.2, "min_memory_usage": 54.2, "avg_memory_usage": 62.0,
  })
  hist = []
  for i, km in enumerate([12.5, 52.3, 184.9, 30.1, 48.0, 65.2]):
    q = dict(p)
    q["trip_id"] = "h%d" % i
    q["trip_end_time"] = now - (6 - i) * 86400
    q["total_distance"] = km
    q["op_distance"] = round(km * 0.89, 2)
    hist.append(T.compact_trip(q))
  life = T.new_lifetime("dev1234567890")
  life["trip_count"] = 128
  life["total_distance"] = 1880.5
  life["op_distance"] = 1500.0
  up = {
    "heartbeat_ok": True, "last_heartbeat": now - 12, "heartbeat_message": "",
    "last_upload_ok": True, "last_upload_time": now - 30, "pending_count": 0,
    "last_upload_error": "",
  }
  return T.build_report("dev1234567890", hist, life, up, None, now=now)


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--tree", default=TREE)
  args = ap.parse_args()
  sys.path.insert(0, args.tree)
  ui_smoke.install_stubs(args.tree)

  mod = load_trip(args.tree)
  # 空态（不存在的文件）
  empty = mod.TripLayout(os.path.join(tempfile.gettempdir(), "epl_trip_no_such_report.json"))
  empty.render(ui_smoke.Rect(0, 0, 1560, 1030))
  empty.show_event()

  # 有数据态
  with tempfile.TemporaryDirectory() as td:
    path = os.path.join(td, "report.json")
    rep = make_report()
    import json
    with open(path, "w", encoding="utf-8") as f:
      json.dump(rep, f, ensure_ascii=False)
    lay = mod.TripLayout(path)
    lay.render(ui_smoke.Rect(0, 0, 1560, 1030))
    lay.show_event()
    lay.render(ui_smoke.Rect(0, 0, 1560, 1030))
    # 活动行程态
    rep2 = dict(rep)
    rep2["trip_active"] = True
    rep2["trip"] = dict(rep["trip"], active=True, total_distance=2.0, op_distance=1.5)
    with open(path, "w", encoding="utf-8") as f:
      json.dump(rep2, f, ensure_ascii=False)
    lay._load(force=True)
    lay.render(ui_smoke.Rect(0, 0, 1560, 1030))

  print("TRIP-UI-SMOKE-OK")


if __name__ == "__main__":
  main()
