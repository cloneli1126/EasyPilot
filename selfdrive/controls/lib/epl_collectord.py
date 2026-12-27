"""EasyPilot 数据采集器守护进程（manager 进程名 epl_collectord，always_run）。

每 2 s 看一次 `EplCollectorEnabled`：

  开 → 读 `EplCollectorPort`（默认 27190），起只读 HTTP 导出服务
       （epl_fileserver.ExportServer，同一局域网内直连、不设 token），并每 10 s 做一次
       `Collector.sync_once()`；
  关 → 停掉 HTTP 服务、停止采集（已经采到的数据保留，再打开接着用）。

命令行（排查/测试）：
  python3 -m openpilot.selfdrive.controls.lib.epl_collectord          # 守护循环
  python3 ... --once                                                  # 只同步一遍并打印 JSON 统计
  python3 ... --once --root D:/tmp/c --realdata D:/tmp/r              # 指定目录
"""

import argparse
import json
import os
import sys
import time

try:
    from .epl_collector import Collector, DEFAULT_PORT, dir_stats
    from .epl_fileserver import ExportServer
except ImportError:                      # 平铺进 selfdrive/controls/lib 之后的导入方式
    from epl_collector import Collector, DEFAULT_PORT, dir_stats
    from epl_fileserver import ExportServer

SYNC_PERIOD_S = 10.0
TICK_INTERVAL_S = 2.0


# --------------------------------------------------------------------------- 参数读写

def read_bool(params, key: str) -> bool:
    try:
        return bool(params.get_bool(key))
    except Exception:
        return False


def read_str(params, key: str) -> str:
    try:
        v = params.get(key)
    except Exception:
        return ""
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace").strip()
    return str(v).strip()


def read_int(params, key: str, default: int) -> int:
    try:
        return int(read_str(params, key) or default)
    except ValueError:
        return default


# --------------------------------------------------------------------------- 路径

def default_paths() -> dict:
    """设备上的默认目录；可用环境变量覆盖（排查/测试）。

    realdata  = HARDWARE.log_root()            → /data/media/0/realdata
    easypilot = dirname(realdata)/easypilot    → /data/media/0/easypilot
    root      = easypilot/collector
    swaglog   = /data/log
    epl_root  = easypilot（epl_telemetry 的 jsonl 就在这里）
    crash     = /var/crash（tombstoned / apport 的崩溃日志）
    params    = /data/params/d（CarParams 等参数文件）
    """
    realdata = os.environ.get("EPL_REALDATA", "").strip()
    if not realdata:
        hard = _load_hardware()
        try:
            realdata = hard.log_root().rstrip("/") if hard is not None else ""
        except Exception:
            realdata = ""
    realdata = realdata or "/data/media/0/realdata"

    easypilot = os.environ.get("EPL_EPL_ROOT", "").strip() \
        or os.path.join(os.path.dirname(realdata), "easypilot")
    root = os.environ.get("EPL_COLLECTOR_ROOT", "").strip() or os.path.join(easypilot, "collector")
    swaglog = os.environ.get("EPL_SWAGLOG_ROOT", "").strip() or "/data/log"
    crash = os.environ.get("EPL_CRASH_ROOT", "").strip() or "/var/crash"
    params = os.environ.get("EPL_PARAMS_DIR", "").strip() or "/data/params/d"
    return {"realdata": realdata, "epl_root": easypilot, "root": root, "swaglog_root": swaglog,
            "crash_root": crash, "params_dir": params}


def _load_hardware():
    try:
        from openpilot.common.hardware import HARDWARE     # openpilot 1.0
        return HARDWARE
    except Exception:
        pass
    try:
        from openpilot.system.hardware import HARDWARE     # openpilot 0.10.x
        return HARDWARE
    except Exception:
        return None


def make_params():
    try:
        from openpilot.common.params import Params
        return Params()
    except Exception:
        return None


# --------------------------------------------------------------------------- 守护

class Daemon:
    """一次 tick = 读开关、按需起停服务、按周期同步一次。"""

    def __init__(self, params, paths: dict = None, sync_period: float = SYNC_PERIOD_S,
                 log=None) -> None:
        self.params = params
        self.paths = paths or default_paths()
        self.collector = Collector(self.paths["realdata"], self.paths["root"],
                                   swaglog_root=self.paths.get("swaglog_root", ""),
                                   epl_root=self.paths.get("epl_root", ""),
                                   crash_root=self.paths.get("crash_root", ""),
                                   params_dir=self.paths.get("params_dir", ""))
        self.sync_period = sync_period
        self.server = None
        self._server_key = None
        self._last_sync = 0.0
        self._enabled_prev = None
        self._log = log or (lambda _msg: None)

    # ------------------------------------------------------------ 一个 tick

    def tick(self, now: float = None) -> None:
        now = time.monotonic() if now is None else now
        enabled = read_bool(self.params, "EplCollectorEnabled")
        if enabled != self._enabled_prev:
            self._log("collector enabled" if enabled else "collector disabled")
            self._enabled_prev = enabled

        if not enabled:
            self._stop_server()
            return

        port = read_int(self.params, "EplCollectorPort", DEFAULT_PORT)
        if not (1024 <= port <= 65535):
            port = DEFAULT_PORT

        if self.server is None or self._server_key != port:
            self._stop_server()
            srv = ExportServer(self.paths["root"], port=port)
            try:
                srv.start()
                self.server = srv
                self._server_key = port
                self._log(f"export server listening on :{srv.port}")
            except OSError as e:
                self._log(f"export server failed to start: {e}")

        if now - self._last_sync >= self.sync_period:
            self._last_sync = now
            self.sync_now()

    def sync_now(self) -> dict:
        try:
            stats = self.collector.sync_once()
        except Exception as e:
            self._log(f"sync failed: {e}")
            return {}
        if stats.get("copied") or stats.get("dropped"):
            self._log(f"sync copied={stats.get('copied')} dropped={stats.get('dropped')} "
                      f"files={stats.get('files')} bytes={stats.get('bytes')}")
        return stats

    def _stop_server(self) -> None:
        if self.server is not None:
            try:
                self.server.stop()
            except Exception:
                pass
            self.server = None
            self._server_key = None

    def stop(self) -> None:
        self._stop_server()
        self._enabled_prev = None


def _stderr_log(msg: str) -> None:
    try:
        sys.stderr.write(f"[epl_collectord] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


# --------------------------------------------------------------------------- 入口

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="EasyPilot 数据采集器守护进程")
    ap.add_argument("--once", action="store_true",
                    help="只同步一遍并打印 JSON 统计后退出（不起 HTTP 服务、不读参数）")
    ap.add_argument("--root", default="", help="采集输出目录（默认 <easypilot>/collector）")
    ap.add_argument("--realdata", default="", help="openpilot realdata 目录")
    ap.add_argument("--swaglog-root", default="", help="swaglog 目录（默认 /data/log）")
    ap.add_argument("--epl-root", default="", help="功能日志 jsonl 目录")
    ap.add_argument("--crash-root", default="", help="崩溃日志目录（默认 /var/crash）")
    ap.add_argument("--params-dir", default="", help="参数目录，镜像 CarParams（默认 /data/params/d）")
    ap.add_argument("--interval", type=float, default=TICK_INTERVAL_S, help="守护轮询间隔（秒）")
    args, _unknown = ap.parse_known_args(argv)      # manager 拉起时 argv 可能带别的参数

    paths = default_paths()
    if args.root:
        paths["root"] = args.root
    if args.realdata:
        paths["realdata"] = args.realdata
    if args.swaglog_root:
        paths["swaglog_root"] = args.swaglog_root
    if args.epl_root:
        paths["epl_root"] = args.epl_root
    if args.crash_root:
        paths["crash_root"] = args.crash_root
    if args.params_dir:
        paths["params_dir"] = args.params_dir

    if args.once:
        col = Collector(paths["realdata"], paths["root"], swaglog_root=paths["swaglog_root"],
                        epl_root=paths["epl_root"], crash_root=paths["crash_root"],
                        params_dir=paths["params_dir"])
        stats = col.sync_once()
        stats["stats"] = dir_stats(paths["root"])
        print(json.dumps(stats, ensure_ascii=False, sort_keys=True))
        return 0

    params = make_params()
    if params is None:
        _stderr_log("cannot create Params(); only --once mode is usable here")
        return 1

    daemon = Daemon(params, paths, log=_stderr_log)
    _stderr_log(f"started paths={paths}")
    try:
        while True:
            try:
                daemon.tick()
            except Exception as e:
                _stderr_log(f"tick failed: {e}")
            time.sleep(max(0.2, args.interval))
    except KeyboardInterrupt:
        pass
    finally:
        daemon.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
