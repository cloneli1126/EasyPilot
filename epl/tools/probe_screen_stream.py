#!/usr/bin/env python3
"""车机侧投屏可行性自检 —— 只读，不改任何配置、不装任何东西。

用法（在车机上跑，任意目录）：

    python3 probe_screen_stream.py
    python3 probe_screen_stream.py --json > /tmp/probe.json

它回答四个问题：

  1. 屏幕与显示栈    分辨率、QT_QPA_PLATFORM、是否有 Weston、wayland socket 在哪
  2. 硬件编码器      有没有 V4L2 M2M（Venus）节点，能不能编 H.264/HEVC
  3. GStreamer 栈    gst-inspect 是否可用、v4l2h264enc / openh264enc 插件在不在
  4. 当前负载        核数、loadavg、UI/模型进程占用（判断还剩多少算力给编码）

输出是 JSON，方便原样贴回。所有探测都是读 /proc、/sys 或调 `--help` 级别的子命令，
不会打开编码器做真实编码，也不会写 /data。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys


def sh(cmd: list[str], timeout: float = 5.0) -> str:
  try:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    return (p.stdout or "") + (p.stderr or "")
  except Exception as e:            # noqa: BLE001 - 探测工具，缺了就记为不可用
    return f"<{type(e).__name__}: {e}>"


def proc_comm() -> dict[int, str]:
  out = {}
  for name in os.listdir("/proc"):
    if not name.isdigit():
      continue
    try:
      with open(f"/proc/{name}/comm", encoding="utf-8", errors="replace") as f:
        out[int(name)] = f.read().strip()
    except OSError:
      pass
  return out


def display_stack() -> dict:
  procs = proc_comm()
  weston_pids = [pid for pid, c in procs.items() if c.startswith("weston")]
  qt_pids = [pid for pid, c in procs.items() if c in ("ui", "openpilot")]
  runtime = os.environ.get("XDG_RUNTIME_DIR", "")
  sockets = []
  if runtime and os.path.isdir(runtime):
    sockets = sorted(f for f in os.listdir(runtime) if "wayland" in f.lower())

  # 分辨率：优先 DRM 当前模式，其次 weston 日志
  modes = {}
  drm = "/sys/class/drm"
  if os.path.isdir(drm):
    for card in sorted(os.listdir(drm)):
      p = os.path.join(drm, card, "modes")
      if os.path.isfile(p):
        try:
          with open(p, encoding="utf-8") as f:
            first = f.readline().strip()
          if first:
            modes[card] = first
        except OSError:
          pass

  return {
    "qt_qpa_platform": os.environ.get("QT_QPA_PLATFORM", ""),
    "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
    "xdg_runtime_dir": runtime,
    "wayland_sockets": sockets,
    "weston_pids": weston_pids,
    "qt_ui_pids": qt_pids,
    "drm_modes": modes,
    "weston_version": sh([shutil.which("weston") or "weston", "--version"]).strip()[:200],
  }


def video_nodes() -> list[dict]:
  out = []
  root = "/sys/class/video4linux"
  if not os.path.isdir(root):
    return out
  for name in sorted(os.listdir(root)):
    base = os.path.join(root, name)
    info = {"node": f"/dev/{name}"}
    for key in ("name", "index"):
      try:
        with open(os.path.join(base, key), encoding="utf-8", errors="replace") as f:
          info[key] = f.read().strip()
      except OSError:
        pass
    out.append(info)
  return out


def v4l2_m2m() -> dict:
  """`v4l2-ctl --all` 太长，这里只抓 M2M 与 H.264 关键字。"""
  exe = shutil.which("v4l2-ctl")
  if not exe:
    return {"available": False, "hint": "v4l2-ctl 不存在，改用 /sys 节点名判断（venus 一般叫 venus-enc）"}
  text = sh([exe, "--list-devices"], timeout=8)
  return {
    "available": True,
    "mentions_m2m": bool(re.search(r"m2m|mem2mem", text, re.I)),
    "mentions_h264": "h264" in text.lower() or "hevc" in text.lower(),
    "devices": text.strip()[:1500],
  }


def gstreamer() -> dict:
  exe = shutil.which("gst-inspect-1.0")
  if not exe:
    return {"available": False}
  res = {"available": True, "version": sh([exe, "--version"]).strip()[:120], "encoders": {}}
  for plugin in ("v4l2h264enc", "v4l2h265enc", "openh264enc", "x264enc", "v4l2src", "fpsdisplaysink"):
    text = sh([exe, plugin], timeout=6)
    res["encoders"][plugin] = "No such element" not in text and "Factory Details" in text
  return res


def load() -> dict:
  out = {"cpu_count": os.cpu_count()}
  try:
    out["loadavg"] = os.getloadavg()
  except OSError:
    pass
  try:
    with open("/proc/meminfo", encoding="utf-8") as f:
      for line in f:
        if line.startswith("MemTotal") or line.startswith("MemAvailable"):
          out[line.split(":")[0]] = line.split(":", 1)[1].strip()
  except OSError:
    pass
  # 谁在吃 CPU：只取前 5 个 comm
  top = {}
  procs = proc_comm()
  for pid, comm in procs.items():
    try:
      with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
        parts = f.read().split()
      top[comm] = top.get(comm, 0) + int(parts[13]) + int(parts[14])
    except (OSError, IndexError, ValueError):
      pass
  out["top_cpu_jiffies"] = dict(sorted(top.items(), key=lambda kv: -kv[1])[:6])
  return out


def main() -> int:
  report = {
    "host": os.uname().nodename if hasattr(os, "uname") else "",
    "machine": os.uname().machine if hasattr(os, "uname") else "",
    "display": display_stack(),
    "video_nodes": video_nodes(),
    "v4l2": v4l2_m2m(),
    "gstreamer": gstreamer(),
    "load": load(),
  }
  if "--json" in sys.argv:
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0

  d = report["display"]
  print("== 显示栈 ==")
  print(f"  QT_QPA_PLATFORM={d['qt_qpa_platform'] or '(unset)'}  WAYLAND_DISPLAY={d['wayland_display'] or '(unset)'}")
  print(f"  weston={d['weston_pids'] or 'not running'}  qt_ui={d['qt_ui_pids'] or 'not found'}")
  print(f"  drm modes={d['drm_modes'] or '(none)'}")
  print("== 编码器 ==")
  for n in report["video_nodes"]:
    print(f"  {n['node']}  {n.get('name', '')}")
  v = report["v4l2"]
  print(f"  v4l2-ctl={v['available']}  m2m={v.get('mentions_m2m')}  h264/h265={v.get('mentions_h264')}")
  g = report["gstreamer"]
  print(f"  gstreamer={g['available']}  " + (" ".join(f"{k}={v}" for k, v in g.get("encoders", {}).items())))
  print("== 负载 ==")
  print(f"  cpu={report['load']['cpu_count']}  loadavg={report['load'].get('loadavg')}  "
        f"{report['load'].get('MemAvailable', '')}")
  print("\n完整 JSON 用 --json 输出后贴回即可。")
  return 0


if __name__ == "__main__":
  sys.exit(main())
