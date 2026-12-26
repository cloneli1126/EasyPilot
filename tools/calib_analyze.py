#!/usr/bin/env python3
"""PC 端离线分析原地标定数据（只用标准库，只读，不写任何文件）。

用法：
  python tools/calib_analyze.py <会话目录 | samples.jsonl> [--json]

输入是设备上 `<easypilot>/calib/<session>/` 导出后的目录（或直接给 samples.jsonl）：
  * samples.jsonl  每行一帧采样（t / 转角 / 驾驶员扭矩 / EPS 主扭矩 / 踏板 / 按键 / 转向灯）
  * summary.json   设备端摘要（可选；存在就一起展示，不存在只按采样重算）

输出：转角量程、力矩-转角滞回粗估摩擦扭矩、各步骤扭矩 / 踏板 / 按键 / 转向灯摘要；
`--json` 输出机器可读 JSON（analysis = 从采样重算，summary = 设备端摘要原样）。

示例：
  python tools/calib_analyze.py D:/epl_export/calib/calib-20261226-101500
  python tools/calib_analyze.py samples.jsonl --json > report.json
"""

import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALIB_SRC = os.path.join(REPO, "src", "features", "calibration")
if CALIB_SRC not in sys.path:
  sys.path.insert(0, CALIB_SRC)

import epl_calib as ec  # noqa: E402


def load_samples(path: str) -> list:
  samples = []
  with open(path, "r", encoding="utf-8") as f:
    for line in f:
      line = line.strip()
      if line:
        samples.append(json.loads(line))
  return samples


def load_input(path: str):
  """返回 (samples, device_summary | None)。path 可以是会话目录或 samples.jsonl。"""
  if os.path.isdir(path):
    samples_path = os.path.join(path, "samples.jsonl")
    summary_path = os.path.join(path, "summary.json")
  else:
    samples_path = path
    summary_path = os.path.join(os.path.dirname(os.path.abspath(path)), "summary.json")
  if not os.path.isfile(samples_path):
    raise SystemExit(f"找不到 samples.jsonl: {samples_path}")
  samples = load_samples(samples_path)
  device_summary = None
  if os.path.isfile(summary_path):
    try:
      with open(summary_path, "r", encoding="utf-8") as f:
        device_summary = json.load(f)
    except (OSError, ValueError):
      device_summary = None
  return samples, device_summary


def derive_from_samples(samples: list, left_sign: int = 0) -> dict:
  """只有采样、没有设备端 summary.json 时，从采样里直接补出扭矩/踏板/按键/转向灯。"""
  left_sign = left_sign or 1
  out = {"gas_max": 0.0, "brake_max": 0.0, "buttons": [],
         "blinker_left": False, "blinker_right": False,
         "left_full_driver_torque": 0.0, "right_full_driver_torque": 0.0,
         "left_full_eps_torque": 0.0, "right_full_eps_torque": 0.0}
  for s in samples:
    d = float(s.get("steer_deg", 0.0)) * left_sign
    out["gas_max"] = max(out["gas_max"], float(s.get("gas", 0.0)))
    out["brake_max"] = max(out["brake_max"], float(s.get("brake", 0.0)))
    for b in (s.get("buttons") or []):
      if b not in out["buttons"]:
        out["buttons"].append(b)
    out["blinker_left"] = out["blinker_left"] or bool(s.get("left_blinker"))
    out["blinker_right"] = out["blinker_right"] or bool(s.get("right_blinker"))
    if d >= ec.FULL_LOCK_DEG:
      out["left_full_driver_torque"] = max(out["left_full_driver_torque"], abs(float(s.get("driver_torque", 0.0))))
      out["left_full_eps_torque"] = max(out["left_full_eps_torque"], abs(float(s.get("eps_torque", 0.0))))
    elif d <= -ec.FULL_LOCK_DEG:
      out["right_full_driver_torque"] = max(out["right_full_driver_torque"], abs(float(s.get("driver_torque", 0.0))))
      out["right_full_eps_torque"] = max(out["right_full_eps_torque"], abs(float(s.get("eps_torque", 0.0))))
  return out


def build_report(samples: list, device_summary: dict = None) -> dict:
  analysis = ec.analyze_samples(samples, left_sign=(device_summary or {}).get("left_sign", 0) or 0)
  merged = derive_from_samples(samples, analysis.get("left_sign", 0))
  merged.update(device_summary or {})
  merged.update(analysis)
  return {"analysis": analysis, "device_summary": device_summary, "merged": merged}


def _fmt_num(v, fmt="{:.2f}"):
  return fmt.format(v) if isinstance(v, (int, float)) else "-"


def format_report(report: dict) -> str:
  m = report["merged"]
  lines = []
  lines.append(f"会话: {m.get('session', '-')}    状态: {m.get('state', '-')}"
               + (f"    错误: {m['error']}" if m.get("error") else ""))
  if "steps_total" in m:
    lines.append(f"步骤: {m.get('steps_done', '-')}/{m.get('steps_total', '-')}")
  lines.append(f"采样: {m.get('samples', 0)}    时长: {_fmt_num(m.get('duration_s'), '{:.1f}')} s")
  lines.append("")
  lines.append("== 转角 ==")
  lines.append(f"  左极限: {_fmt_num(m.get('steer_left_deg'), '{:.1f}')}°    "
               f"右极限: {_fmt_num(m.get('steer_right_deg'), '{:.1f}')}°    "
               f"总行程: {_fmt_num(m.get('steer_range_deg'), '{:.1f}')}°")
  if m.get("left_sign"):
    lines.append(f"  「左」的 steeringAngleDeg 符号: {m['left_sign']:+d}")
  lines.append(f"  摩擦扭矩粗估: {_fmt_num(m.get('friction_est'), '{:.2f}')} Nm"
               + ("" if m.get("friction_est") is not None else "（样本不足）"))
  lines.append("")
  lines.append("== 扭矩 ==")
  lines.append(f"  90° 处驾驶员扭矩: 左 {_fmt_num(m.get('left90_driver_torque'))} / "
               f"右 {_fmt_num(m.get('right90_driver_torque'))} Nm")
  lines.append(f"  90° 处 EPS 主扭矩: 左 {_fmt_num(m.get('left90_eps_torque'))} / "
               f"右 {_fmt_num(m.get('right90_eps_torque'))} Nm")
  lines.append(f"  满舵驾驶员扭矩峰值: 左 {_fmt_num(m.get('left_full_driver_torque'))} / "
               f"右 {_fmt_num(m.get('right_full_driver_torque'))} Nm")
  lines.append(f"  满舵 EPS 主扭矩峰值: 左 {_fmt_num(m.get('left_full_eps_torque'))} / "
               f"右 {_fmt_num(m.get('right_full_eps_torque'))} Nm")
  lines.append("")
  lines.append("== 踏板 / 按键 / 转向灯 ==")
  lines.append(f"  油门最大: {_fmt_num(m.get('gas_max'), '{:.2f}')}    "
               f"刹车最大: {_fmt_num(m.get('brake_max'), '{:.2f}')}")
  lines.append(f"  按键事件: {', '.join(m.get('buttons') or []) or '-'}")
  lines.append(f"  转向灯: 左 {'✓' if m.get('blinker_left') else '✗'}    "
               f"右 {'✓' if m.get('blinker_right') else '✗'}")
  step_times = m.get("step_times") or []
  if step_times:
    lines.append("")
    lines.append("== 步骤耗时 ==")
    for item in step_times:
      try:
        sid, t0, t1 = item
        lines.append(f"  {sid:<14} {float(t1) - float(t0):6.2f} s")
      except (TypeError, ValueError):
        continue
  return "\n".join(lines)


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(
    description="PC 端离线分析原地标定数据（只读，只打印报告；--json 输出机器可读结果）")
  ap.add_argument("path", help="标定会话目录（含 samples.jsonl）或直接给 samples.jsonl")
  ap.add_argument("--json", action="store_true", help="输出 JSON 而不是文字报告")
  args = ap.parse_args(argv)

  samples, device_summary = load_input(args.path)
  report = build_report(samples, device_summary)
  if args.json:
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
  else:
    print(format_report(report))
  return 0


if __name__ == "__main__":
  sys.exit(main())
