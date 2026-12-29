"""EasyPilot 在线补丁更新守护进程（manager 里 always_run：epl_updaterd）。

轮询三个 Params 序号，变了才动作（空闲时每秒只读几个共享内存键）：

  EplUpdateRefresh   -> 拉取清单检查更新
  EplUpdateRequest   -> 下载并应用最新补丁；成功后自动重启（含重编改动时自动重编）
  EplUpdateRollback  -> 回滚最近一次更新；成功后自动重启

命令行（排查/测试）：
  python3 -m openpilot.selfdrive.controls.lib.epl_updaterd              # 常驻
  python3 -m openpilot.selfdrive.controls.lib.epl_updaterd --once       # 只跑一拍
  python3 -m openpilot.selfdrive.controls.lib.epl_updaterd --once --root D:/tmp/tree --state-root D:/tmp/state
  python3 -m openpilot.selfdrive.controls.lib.epl_updaterd --check      # 直接检查一次并打印 JSON
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

try:
  from .epl_updater import (
    MemoryParams, REFRESH_KEY, REQUEST_KEY, ROLLBACK_KEY, STATUS_KEY,
    UpdateManager, read_int, read_str,
  )
except ImportError:  # 平铺到 selfdrive/controls/lib 之后的导入方式
  from epl_updater import (
    MemoryParams, REFRESH_KEY, REQUEST_KEY, ROLLBACK_KEY, STATUS_KEY,
    UpdateManager, read_int, read_str,
  )

TICK_INTERVAL_S = 1.0


def open_params():
  try:
    from openpilot.common.params import Params
    return Params()
  except Exception:
    return MemoryParams()


def system_reboot() -> bool:
  """真机重启；非 AGNOS 环境直接返回 False，避免测试机误重启。"""
  if not os.path.exists("/AGNOS"):
    return False
  try:
    from openpilot.system.hardware import HARDWARE
    HARDWARE.reboot()
    return True
  except Exception:
    try:
      subprocess.check_call(["sudo", "reboot"])
      return True
    except Exception:
      return False


class UpdateDaemon:
  def __init__(self, params, root: str = "", state_root: str = "",
               manifest_url_override: str = "", timeout: float = 20.0,
               reboot_fn=None):
    self.params = params
    self.manager = UpdateManager(
      params, root=root, state_root=state_root,
      manifest_url_override=manifest_url_override, timeout=timeout,
    )
    self._reboot_fn = reboot_fn
    self._pending_reboot = False
    self._initialized = False
    self._last_refresh = 0
    self._last_request = 0
    self._last_rollback = 0

  def _try_reboot(self) -> bool:
    if not self._pending_reboot:
      return False
    if self.manager.is_onroad():
      return False
    self._pending_reboot = False
    if self._reboot_fn is None:
      return False
    try:
      ok = bool(self._reboot_fn())
    except Exception:
      ok = False
    if not ok:
      self.manager.set_message("更新已完成，但自动重启失败，请手动重启设备生效")
    return ok

  def _handle_reboot(self, result: dict) -> dict:
    if not (result.get("ok") and result.get("needs_reboot")):
      return {}
    self._pending_reboot = True
    if self._try_reboot():
      return {"reboot": True}
    if self._pending_reboot and self.manager.is_onroad():
      self.manager.set_message("更新完成，检测到车辆已启动，停车后自动重启生效")
      return {"reboot_pending": True}
    return {}

  def tick(self) -> dict:
    refresh = read_int(self.params, REFRESH_KEY, 0)
    request = read_int(self.params, REQUEST_KEY, 0)
    rollback = read_int(self.params, ROLLBACK_KEY, 0)

    if not self._initialized:
      self._initialized = True
      self._last_refresh = refresh
      self._last_request = request
      self._last_rollback = rollback
      self.manager.ensure_status()
      return {"action": "idle"}

    if self._pending_reboot:
      if self._try_reboot():
        return {"action": "reboot"}
      if self._pending_reboot:
        return {"action": "wait_reboot"}

    if refresh != self._last_refresh:
      self._last_refresh = refresh
      result = self.manager.check()
      return {"action": "check", "result": result}
    if request != self._last_request:
      self._last_request = request
      result = self.manager.install()
      out = {"action": "install", "result": result}
      out.update(self._handle_reboot(result))
      return out
    if rollback != self._last_rollback:
      self._last_rollback = rollback
      result = self.manager.rollback()
      out = {"action": "rollback", "result": result}
      out.update(self._handle_reboot(result))
      return out
    return {"action": "idle"}


def loop(daemon: UpdateDaemon, ticks: int = 0, interval: float = TICK_INTERVAL_S,
         sleep_fn=time.sleep, log_fn=print) -> int:
  done = 0
  while ticks <= 0 or done < ticks:
    try:
      out = daemon.tick()
      if out.get("action") != "idle":
        log_fn(f"epl_updaterd: {json.dumps(out, ensure_ascii=False)}")
    except KeyboardInterrupt:
      break
    except Exception as exc:  # noqa: BLE001 - 守护进程不能因单拍异常退出
      try:
        log_fn(f"epl_updaterd: {exc!r}")
      except Exception:
        pass
    done += 1
    if ticks > 0 and done >= ticks:
      break
    try:
      sleep_fn(max(0.05, float(interval)))
    except KeyboardInterrupt:
      break
  return done


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description="EasyPilot 在线补丁更新守护进程")
  ap.add_argument("--once", action="store_true", help="只跑一拍并打印状态后退出")
  ap.add_argument("--check", action="store_true", help="立即检查更新并打印结果")
  ap.add_argument("--install", action="store_true", help="立即安装更新并打印结果")
  ap.add_argument("--rollback", action="store_true", help="立即回滚并打印结果")
  ap.add_argument("--root", default="", help="openpilot 树根（默认按模块位置推导）")
  ap.add_argument("--state-root", default="", help="更新状态/备份目录")
  ap.add_argument("--url", default="", help="覆盖清单地址（排查/测试）")
  ap.add_argument("--interval", type=float, default=TICK_INTERVAL_S, help="轮询间隔秒")
  ap.add_argument("--ticks", type=int, default=0, help="最多跑 N 拍（0=常驻）")
  args = ap.parse_args(argv)

  params = open_params()
  daemon = UpdateDaemon(params, root=args.root, state_root=args.state_root,
                        manifest_url_override=args.url, reboot_fn=system_reboot)

  if args.check or args.install or args.rollback:
    if args.check:
      result = daemon.manager.check()
    elif args.install:
      result = daemon.manager.install()
    else:
      result = daemon.manager.rollback()
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("ok") else 1

  if args.once:
    out = daemon.tick()
    status = read_str(params, STATUS_KEY)
    print(json.dumps({"tick": out, "status": json.loads(status) if status else {}},
                     ensure_ascii=False))
    return 0

  loop(daemon, ticks=args.ticks, interval=args.interval)
  return 0


if __name__ == "__main__":
  sys.exit(main())
