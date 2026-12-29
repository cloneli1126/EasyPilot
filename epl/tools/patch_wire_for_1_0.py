"""给 EasyPilot 的 wire_features.py 加上 openpilot 1.0 布局支持。

改动三处：
1. 新增 SUB 全局 + detect_sub() + tpath()，1.0 的源码在 <tree>/openpilot/ 下
2. main() 里探测布局、加 --skip-ui（1.0 的 UI 锚点尚未适配）
3. 显示用的相对路径带上 SUB 前缀

幂等：已经改过的会跳过。
用法：python tools/patch_wire_for_1_0.py [--check]
"""
import sys

TARGET = r"H:\Openpilot\EasyPilot\tools\wire_features.py"

SUB_BLOCK = '''FEATURE_DIR = os.path.join(REPO, "src", "features", "auto_lane_change")

# openpilot 1.0 把源码收进 <tree>/openpilot/ 子包，0.10.x 是平铺在 <tree>/ 下的。
# 目标布局在 main() 里探测后写进 SUB，所有拷贝/补丁路径都经 tpath() 拼接。
SUB = ""


def detect_sub(tree: str) -> str:
    return "openpilot" if os.path.isdir(os.path.join(tree, "openpilot", "selfdrive")) else ""


def tpath(tree: str, *parts: str) -> str:
    return os.path.join(tree, SUB, *parts)

'''

OLD_MAIN_HEAD = '''def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tree", help="path to an openpilot source tree")
    ap.add_argument("--check", action="store_true", help="only verify, never write")
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    targets = {
        "desire_helper.py": os.path.join(tree, SUB, "selfdrive", "controls", "lib", "desire_helper.py"),
        "controlsd.py": os.path.join(tree, SUB, "selfdrive", "controls", "controlsd.py"),
        "params_keys.h": os.path.join(tree, SUB, "common", "params_keys.h"),
        "card.py": os.path.join(tree, SUB, "selfdrive", "car", "card.py"),
        "settings.py": os.path.join(tree, SUB, "selfdrive", "ui", "layouts", "settings", "settings.py"),
        "hud_renderer.py": os.path.join(tree, SUB, "selfdrive", "ui", "onroad", "hud_renderer.py"),
    }
'''

NEW_MAIN_HEAD = '''def main() -> int:
    global SUB

    ap = argparse.ArgumentParser()
    ap.add_argument("tree", help="path to an openpilot source tree")
    ap.add_argument("--check", action="store_true", help="only verify, never write")
    ap.add_argument("--skip-ui", action="store_true",
                    help="skip UI patches (1.0's onroad/hud_renderer.py no longer has the "
                         "exp_button anchor; UI is being rewritten against 1.0 separately)")
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    SUB = detect_sub(tree)
    targets = {
        "desire_helper.py": tpath(tree, "selfdrive", "controls", "lib", "desire_helper.py"),
        "controlsd.py": tpath(tree, "selfdrive", "controls", "controlsd.py"),
        "params_keys.h": tpath(tree, "common", "params_keys.h"),
        "card.py": tpath(tree, "selfdrive", "car", "card.py"),
    }
    if not args.skip_ui:
        targets["settings.py"] = tpath(tree, "selfdrive", "ui", "layouts", "settings", "settings.py")
        targets["hud_renderer.py"] = tpath(tree, "selfdrive", "ui", "onroad", "hud_renderer.py")
'''

OLD_RESULTS = '''    print(f"tree: {tree}")
    results = [
        ("selfdrive/controls/lib/auto_lane_change.py", copy_module(tree, args.check)),
        ("selfdrive/controls/lib/desire_helper.py", patch_desire_helper(targets["desire_helper.py"], args.check)),
        ("common/params_keys.h", patch_params_keys(targets["params_keys.h"], args.check)),
        ("common/params_keys.h (mads)", patch_params_keys_mads(targets["params_keys.h"], args.check)),
        ("selfdrive/controls/controlsd.py", patch_controlsd(targets["controlsd.py"], args.check)),
        ("common/params_keys.h (telemetry)", patch_params_keys_telemetry(targets["params_keys.h"], args.check)),
        ("selfdrive/controls/controlsd.py (telemetry)", patch_controlsd_telemetry(targets["controlsd.py"], args.check)),
        ("selfdrive/car/card.py", patch_card(targets["card.py"], args.check)),
        ("selfdrive/ui/layouts/settings/settings.py", patch_settings_panel(targets["settings.py"], args.check)),
        ("selfdrive/ui/layouts/settings/settings.py", patch_settings_theme(targets["settings.py"], args.check)),
        ("selfdrive/ui/layouts/settings/settings.py", patch_sidebar_glass(targets["settings.py"], args.check)),
        ("selfdrive/ui/onroad/hud_renderer.py", patch_hud(targets["hud_renderer.py"], args.check)),
        ("selfdrive/ui/onroad/hud_renderer.py", patch_hud_theme(targets["hud_renderer.py"], args.check)),
    ]
    for line in copy_mads(tree, args.check) + copy_telemetry(tree, args.check) + copy_ui(tree, args.check):
'''

NEW_RESULTS = '''    print(f"tree: {tree}")
    if SUB:
        print(f"layout: openpilot 1.0 ({SUB}/ prefix)")

    ui_results = []
    if not args.skip_ui:
        ui_results = [
            ("selfdrive/ui/layouts/settings/settings.py", patch_settings_panel(targets["settings.py"], args.check)),
            ("selfdrive/ui/layouts/settings/settings.py", patch_settings_theme(targets["settings.py"], args.check)),
            ("selfdrive/ui/layouts/settings/settings.py", patch_sidebar_glass(targets["settings.py"], args.check)),
            ("selfdrive/ui/onroad/hud_renderer.py", patch_hud(targets["hud_renderer.py"], args.check)),
            ("selfdrive/ui/onroad/hud_renderer.py", patch_hud_theme(targets["hud_renderer.py"], args.check)),
        ]

    results = [
        ("selfdrive/controls/lib/auto_lane_change.py", copy_module(tree, args.check)),
        ("selfdrive/controls/lib/desire_helper.py", patch_desire_helper(targets["desire_helper.py"], args.check)),
        ("common/params_keys.h", patch_params_keys(targets["params_keys.h"], args.check)),
        ("common/params_keys.h (mads)", patch_params_keys_mads(targets["params_keys.h"], args.check)),
        ("selfdrive/controls/controlsd.py", patch_controlsd(targets["controlsd.py"], args.check)),
        ("common/params_keys.h (telemetry)", patch_params_keys_telemetry(targets["params_keys.h"], args.check)),
        ("selfdrive/controls/controlsd.py (telemetry)", patch_controlsd_telemetry(targets["controlsd.py"], args.check)),
        ("selfdrive/car/card.py", patch_card(targets["card.py"], args.check)),
    ] + ui_results
    copies = copy_mads(tree, args.check) + copy_telemetry(tree, args.check)
    if not args.skip_ui:
        copies += copy_ui(tree, args.check)
    for line in copies:
'''


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    with open(TARGET, encoding="utf-8") as f:
        src = f.read()

    if "def detect_sub(" in src:
        print("already patched")
        return 0

    out = src

    # 第一步：所有 os.path.join(tree, ...) 先加上 SUB 前缀
    for old, new in (
        ('os.path.join(tree, "selfdrive"', 'os.path.join(tree, SUB, "selfdrive"'),
        ('os.path.join(tree, "common"', 'os.path.join(tree, SUB, "common"'),
        ('os.path.join(tree, rel)', 'os.path.join(tree, SUB, rel)'),
    ):
        if old in out:
            out = out.replace(old, new)

    if "FEATURE_DIR = os.path.join(REPO, \"src\", \"features\", \"auto_lane_change\")" not in out:
        print("FAIL: FEATURE_DIR anchor not found")
        return 1
    out = out.replace(
        'FEATURE_DIR = os.path.join(REPO, "src", "features", "auto_lane_change")\n',
        SUB_BLOCK, 1)

    for old, new, label in (
        (OLD_MAIN_HEAD, NEW_MAIN_HEAD, "main head"),
        (OLD_RESULTS, NEW_RESULTS, "results block"),
    ):
        if old not in out:
            print(f"FAIL: {label} anchor not found")
            return 1
        out = out.replace(old, new, 1)

    # 显示用路径带上 SUB 前缀，方便一眼看出往哪个布局写
    out = out.replace('("selfdrive/controls', '((SUB + "/" if SUB else "") + "selfdrive/controls')
    out = out.replace('("common/params_keys', '((SUB + "/" if SUB else "") + "common/params_keys')
    out = out.replace('("selfdrive/car/card.py"', '((SUB + "/" if SUB else "") + "selfdrive/car/card.py"')

    if check_only:
        print("would patch")
        return 0

    with open(TARGET, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    print("patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
