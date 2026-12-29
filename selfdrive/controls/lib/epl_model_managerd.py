"""EasyPilot 模型管理器守护进程（manager 进程名 epl_model_managerd，always_run）。

每 1 s 调一次 ModelManager.tick()：
  - EplModelRefresh 变化（或缓存缺失/过期/地址变化）→ 拉模型列表，原子写 <root>/catalog.json
  - EplModelRequest 变化 → 按 EplModelWant 下载校验并切换 EplModelActive
  - 长下载过程中如果用户又点了别的模型，当前下载会中止（.part 留着，下次续传）

命令行（排查/测试）：
  python3 -m openpilot.selfdrive.controls.lib.epl_model_managerd          # 守护循环
  python3 -m openpilot.selfdrive.controls.lib.epl_model_managerd --once   # 跑一拍并打印 JSON
  python3 -m openpilot.selfdrive.controls.lib.epl_model_managerd --once --root D:/tmp/models
"""

from __future__ import annotations

import argparse
import json
import sys
import time

try:
    from .epl_models import default_root, load_cached_catalog
    from .epl_model_manager import ModelManager, read_int, read_str
except ImportError:  # 平铺进 selfdrive/controls/lib 之后的导入方式
    from epl_models import default_root, load_cached_catalog
    from epl_model_manager import ModelManager, read_int, read_str

TICK_INTERVAL_S = 1.0


def open_params():
    from openpilot.common.params import Params
    return Params()


def make_manager(params, root: str = "") -> ModelManager:
    return ModelManager(params, root=root or default_root())


def summary(params, root: str) -> dict:
    """当前状态摘要（--once 和排查用；不含大字段）。"""
    try:
        entries = load_cached_catalog(root)
    except Exception:
        entries = []
    return {
        "active": read_str(params, "EplModelActive") or "stock",
        "want": read_str(params, "EplModelWant") or "stock",
        "downloading": read_str(params, "EplModelDownloading"),
        "progress": read_int(params, "EplModelProgress", 0),
        "error": read_str(params, "EplModelError"),
        "models": [e.id for e in entries],
        "root": root,
    }


def loop(manager, ticks: int = 0, interval: float = TICK_INTERVAL_S,
         sleep_fn=time.sleep, log_fn=print) -> int:
    """守护循环；ticks>0 时跑够就停（测试用）。返回实际跑的拍数。"""
    done = 0
    while ticks <= 0 or done < ticks:
        try:
            manager.tick()
        except KeyboardInterrupt:
            break
        except Exception as exc:  # noqa: BLE001 - 守护进程不能因单拍异常退出
            try:
                log_fn(f"epl_model_managerd: {exc!r}")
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
    ap = argparse.ArgumentParser(
        description="EasyPilot 模型管理器守护进程（manager 进程内 always_run）",
    )
    ap.add_argument("--once", action="store_true", help="只跑一拍，打印 JSON 状态后退出")
    ap.add_argument("--root", default="", help="模型根目录（默认 EPL_MODELS_ROOT 或 /data/media/0/easypilot/models）")
    ap.add_argument("--interval", type=float, default=TICK_INTERVAL_S, help="循环间隔秒（默认 1.0）")
    ap.add_argument("--ticks", type=int, default=0, help="最多跑 N 拍后退出（0 = 一直跑）")
    args = ap.parse_args(argv)

    params = open_params()
    root = args.root or default_root()
    manager = make_manager(params, root)

    if args.once:
        out = manager.tick()
        print(json.dumps({"tick": out, "state": summary(params, root)}, ensure_ascii=False))
        return 0

    loop(manager, ticks=args.ticks, interval=args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
