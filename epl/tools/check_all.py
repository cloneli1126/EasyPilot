"""一条命令跑完所有本地可验证的东西。

这个仓库的测试是"脚本式"的（各自带 `__main__`、从 argv 或默认值取树路径），
不是 pytest 收集式的——直接 `pytest src` 会有一堆 NameError。所以统一入口放在这里。

检查项：
  1. gen_theme.py --check        主题常量是否与 tokens 同步
  2. wire_features.py --check    官方树里的补丁是否都还在（幂等）
  3. ui_smoke.py                 桩环境下构造+渲染设置页与角标
  4. 各功能模块自带测试           纯逻辑 / 集成 / 遥测

不包含：
  * src/byd-port/tests/test_byd_safety.py —— 需要先 gcc 编出 libsafety.so 再传 --so
  * 真机上的任何验证

用法：
  python tools/check_all.py
  python tools/check_all.py --tree "D:\\Openpilot\\openpilot-0.10.3"
  python tools/check_all.py --quick      # 跳过 ui_smoke（它需要能 import 整棵树）
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEV_TREE = os.path.dirname(REPO)
DEFAULT_TREE = os.environ.get("EP_TREE", DEV_TREE)


def run(cmd: list[str], label: str) -> tuple[str, bool, str]:
    # 子进程默认按系统代码页（Windows 上是 GBK）输出，这里强制 UTF-8，
    # 否则中文标签和测试名会在父子进程之间变成乱码。
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    ok = p.returncode == 0
    tail = "\n".join((p.stdout or "").strip().splitlines()[-3:])
    if not ok:
      tail += "\n" + "\n".join((p.stderr or "").strip().splitlines()[-6:])
    return label, ok, tail


def detect_tree_kind(tree: str) -> str | None:
    """识别官方树代际。0.10.x 是 selfdrive/ 平铺，1.0 收进了 openpilot/ 包。

    返回 "0.10" / "1.0" / None（路径不存在或结构不认识）。
    """
    if os.path.isfile(os.path.join(tree, "selfdrive", "controls", "lib", "desire_helper.py")):
        return "0.10"
    if os.path.isfile(os.path.join(tree, "openpilot", "selfdrive", "controls", "lib", "desire_helper.py")):
        return "1.0"
    return None


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

    ap = argparse.ArgumentParser(description="跑完 EasyPilot 所有本地可验证项")
    ap.add_argument("--tree", default=DEFAULT_TREE,
                    help="官方 openpilot 树路径（0.10.x / 1.0 自动识别），默认 %(default)s")
    ap.add_argument("--quick", action="store_true", help="跳过 ui_smoke（不依赖官方树）")
    args = ap.parse_args()

    py = sys.executable
    kind = detect_tree_kind(args.tree)
    if kind is None:
        print(f"[SKIP] 官方树不在 {args.tree}（或结构不认识）—— 跳过依赖树的项")
        print("       传 --tree 指向本机实际的 openpilot 树可恢复这部分检查")
        print()

    checks: list[tuple[list[str], str]] = [
        ([py, os.path.join("tools", "gen_theme.py"), "--check"], "theme tokens 同步"),
        ([py, os.path.join("src", "features", "ui", "test_chip_logic.py")], "角标逻辑"),
        ([py, os.path.join("src", "features", "ui", "test_ui_components.py")], "UI 组件"),
        ([py, os.path.join("src", "features", "ui", "test_visual_settings.py")], "视觉设置逻辑"),
        ([py, os.path.join("src", "features", "ui", "test_tuning_curve.py")], "调参曲线逻辑"),
        ([py, os.path.join("src", "features", "ui", "test_steer_limit_test.py")], "转向极限测试逻辑"),
        ([py, os.path.join("src", "features", "ui", "test_crash_logs.py")], "错误日志读取"),
        ([py, os.path.join("src", "features", "ui", "test_force_offroad.py")], "强制下线/上线接线"),
        ([py, os.path.join("src", "byd-port", "tests", "test_speed_limit.py")], "限速解析"),
        ([py, os.path.join("src", "byd-port", "tests", "test_vehicle_settings.py")], "BYD 车辆设定逻辑"),
        ([py, os.path.join("src", "byd-port", "tests", "test_torque_lateral.py")], "强制扭矩横向逻辑"),
        ([py, os.path.join("src", "features", "torque_tuning", "test_torque_tuning.py")], "扭矩自定义参数逻辑"),
        ([py, os.path.join("src", "features", "external_storage", "test_external_storage.py")], "外部存储逻辑"),
        ([py, os.path.join("src", "features", "nnlc", "test_nnlc.py")], "NNLC 模型/路径逻辑"),
        ([py, os.path.join("src", "features", "nnlc", "test_nnlc_control.py")], "NNLC 横向控制冒烟"),
        ([py, os.path.join("src", "features", "nnlc", "test_nnlc_marketd.py")], "NNLC 市场守护"),
        ([py, os.path.join("src", "features", "mads", "test_mads.py")], "MADS 状态机"),
        ([py, os.path.join("src", "features", "mads", "test_bridge.py")], "MADS 映射层"),
        ([py, os.path.join("src", "features", "auto_lane_change", "test_auto_lane_change.py")], "打灯变道"),
        ([py, os.path.join("src", "features", "cruise", "test_acc_speed_step.py")], "ACC 速度步进"),
        ([py, os.path.join("src", "features", "cruise", "test_speed_limit_cruise.py")], "限速巡航"),
        ([py, os.path.join("src", "features", "cruise", "test_accel_profile.py")], "起步/停车档位"),
        ([py, os.path.join("src", "features", "cruise", "test_curve_control.py")], "弯道增强/减速"),
        ([py, os.path.join("src", "features", "cruise", "test_dec.py")], "DEC 动态实验模式"),
        ([py, os.path.join("src", "features", "lane_offset", "test_lane_offset.py")], "车道偏移"),
        ([py, os.path.join("src", "features", "telemetry", "test_telemetry.py")], "遥测/日志"),
        ([py, os.path.join("src", "features", "collector", "test_collector.py")], "数据采集器内核"),
        ([py, os.path.join("src", "features", "collector", "test_fileserver.py")], "采集器导出服务"),
        ([py, os.path.join("src", "features", "collector", "test_collectord.py")], "采集器守护进程"),
        ([py, os.path.join("src", "features", "calibration", "test_calib.py")], "原地标定逻辑"),
        ([py, os.path.join("src", "features", "calibration", "test_calibd.py")], "原地标定守护"),
        ([py, os.path.join("tools", "test_calib_analyze.py")], "标定离线分析"),
        ([py, os.path.join("src", "features", "models", "test_models.py")], "模型列表解析"),
        ([py, os.path.join("src", "features", "models", "test_model_manager.py")], "模型管理器"),
        ([py, os.path.join("src", "features", "models", "test_model_managerd.py")], "模型管理守护"),
        ([py, os.path.join("src", "features", "trip", "test_trip.py")], "行程统计与开去哪上报"),
        ([py, os.path.join("src", "features", "trip", "test_tripd.py")], "行程守护进程"),
        ([py, os.path.join("src", "features", "update", "test_updater.py")], "在线更新核心/守护"),
        ([py, os.path.join("server", "test_updates.py")], "更新补丁发布/路由"),
        ([py, os.path.join("server", "test_nnlc_market.py")], "NNLC 市场后端"),
        ([py, os.path.join("server", "test_e2e.py")], "日志上传端到端"),
        ([py, os.path.join("src", "features", "ui", "test_dongle_restore.py"), args.tree], "DongleId 恢复"),
    ]

    if kind in ("0.10", "1.0"):
        # wire_features 打的是两棵树各自的 desire_helper / controlsd / 设置页补丁
        checks.insert(1, ([py, os.path.join("tools", "wire_features.py"), args.tree, "--check"], "官方树补丁在位"))
    if kind is not None:
        # 这条对 0.10.x 与 1.0 都成立：它加载树里被补丁过的 desire_helper
        checks.append(([py, os.path.join("src", "features", "auto_lane_change",
                                        "test_desire_helper_integration.py"), args.tree], "变道接线"))
        if not args.quick:
            # ui_smoke 针对 0.10.x 的面板路径；1.0 的 raylib UI 用 hud_smoke
            if kind == "0.10":
                checks.append(([py, os.path.join("tools", "ui_smoke.py"), "--tree", args.tree], "UI 桩渲染"))
                checks.append(([py, os.path.join("tools", "hud_smoke.py"), "--tree", args.tree], "HUD 冒烟"))
                checks.append(([py, os.path.join("tools", "visuals_ui_smoke.py"), "--tree", args.tree], "视觉面板冒烟"))
                checks.append(([py, os.path.join("tools", "assist_ui_smoke.py"), "--tree", args.tree], "辅助面板冒烟"))
                checks.append(([py, os.path.join("tools", "trip_ui_smoke.py"), "--tree", args.tree], "行程面板冒烟"))
                checks.append(([py, os.path.join("tools", "models_ui_smoke.py"), "--tree", args.tree], "模型面板冒烟"))
                checks.append(([py, os.path.join("tools", "software_ui_smoke.py"), "--tree", args.tree], "在线更新面板冒烟"))
                checks.append(([py, os.path.join("tools", "developer_ui_smoke.py"), "--tree", args.tree], "开发面板冒烟"))
                checks.append(([py, os.path.join("tools", "device_ui_smoke.py"), "--tree", args.tree], "设备面板冒烟"))
                checks.append(([py, os.path.join("tools", "vehicle_ui_smoke.py"), "--tree", args.tree], "车辆设定面板冒烟"))
                checks.append(([py, os.path.join("tools", "torque_tuning_ui_smoke.py"), "--tree", args.tree], "自定义参数面板冒烟"))
            elif kind == "1.0":
                checks.append(([py, os.path.join("tools", "hud_smoke.py"), "--tree", args.tree], "HUD 冒烟"))
                checks.append(([py, os.path.join("tools", "visuals_ui_smoke.py"), "--tree", args.tree], "视觉面板冒烟"))
                checks.append(([py, os.path.join("tools", "assist_ui_smoke.py"), "--tree", args.tree], "辅助面板冒烟"))
                checks.append(([py, os.path.join("tools", "trip_ui_smoke.py"), "--tree", args.tree], "行程面板冒烟"))
                checks.append(([py, os.path.join("tools", "scroller_group_test.py"), "--tree", args.tree], "分组布局"))
                checks.append(([py, os.path.join("tools", "models_ui_smoke.py"), "--tree", args.tree], "模型面板冒烟"))

    failed = []
    for cmd, label in checks:
        name, ok, tail = run(cmd, label)
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
        if tail:
            for line in tail.splitlines():
                print(f"       {line}")
        if not ok:
            failed.append(name)

    print()
    if failed:
        print(f"{len(failed)} 项失败: " + ", ".join(failed))
        return 1
    print(f"全部 {len(checks)} 项通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
