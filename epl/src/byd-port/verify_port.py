#!/usr/bin/env python3
"""EasyPilot 离线自检。

用法：
  python verify_port.py                     # 只检查包内文件
  python verify_port.py --opendbc <path>    # 额外检查接线是否已落到 opendbc 检出目录

退出码 0 = 全绿，1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAR_DIR = HERE / "files" / "opendbc" / "car" / "byd"
DBC_PATH = HERE / "files" / "opendbc" / "dbc" / "byd_han_dmev_2020.dbc"
SAFETY_H = HERE / "files" / "opendbc" / "safety" / "modes" / "byd.h"

RESULTS: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
  RESULTS.append((ok, f"{label}{(': ' + detail) if detail else ''}"))


# --------------------------------------------------------------------------- #
# DBC 解析
# --------------------------------------------------------------------------- #
def parse_dbc(path: Path) -> tuple[dict[str, int], dict[str, set[str]]]:
  msgs: dict[str, int] = {}
  sigs: dict[str, set[str]] = {}
  cur = None
  for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
    line = raw.strip()
    m = re.match(r"BO_\s+(\d+)\s+(\w+)\s*:", line)
    if m:
      cur = m.group(2)
      msgs[cur] = int(m.group(1))
      sigs[cur] = set()
      continue
    m = re.match(r"SG_\s+(\w+)\s*:", line)
    if m and cur:
      sigs[cur].add(m.group(1))
  return msgs, sigs


# --------------------------------------------------------------------------- #
# 1. 语法
# --------------------------------------------------------------------------- #
def check_syntax() -> None:
  import py_compile
  bad = []
  for py in sorted(CAR_DIR.glob("*.py")):
    try:
      py_compile.compile(str(py), doraise=True, cfile=str(py) + ".tmpc")
    except py_compile.PyCompileError as e:
      bad.append(f"{py.name}: {e.msg.splitlines()[-1] if e.msg else e}")
    finally:
      Path(str(py) + ".tmpc").unlink(missing_ok=True)
  check(not bad, "car/*.py 语法编译", "; ".join(bad))


# --------------------------------------------------------------------------- #
# 2. 无二进制残留
# --------------------------------------------------------------------------- #
def check_no_binaries() -> None:
  # __pycache__ 是跑测试留下的缓存，不是"别人编译好的黑盒产物"；
  # 真正要拦的是随包发布的 .so / .bin / .signed（那是反编译/逆向的来源不明物）。
  forbidden = [p for p in HERE.rglob("*")
               if p.suffix in {".so", ".pyc", ".bin", ".signed"} and "__pycache__" not in p.parts]
  check(not forbidden, "包内无黑盒二进制", ", ".join(str(p.relative_to(HERE)) for p in forbidden[:5]))


# --------------------------------------------------------------------------- #
# 3. DBC 覆盖
# --------------------------------------------------------------------------- #
def _strip_comments(src: str) -> str:
  out = []
  for line in src.splitlines():
    line = re.sub(r"#.*$", "", line)
    out.append(line)
  return "\n".join(out)


def check_dbc(msgs: dict[str, int], sigs: dict[str, set[str]]) -> None:
  cs = _strip_comments((CAR_DIR / "carstate.py").read_text(encoding="utf-8"))
  used_msgs = set(re.findall(r'(?:cp|cp_cam)\.vl\["([A-Z0-9_]+)"\]', cs))
  missing = sorted(m for m in used_msgs if m not in msgs)
  check(not missing, "carstate 引用的报文都在 DBC 里", ", ".join(missing))

  used_sigs = set()
  for msg, sig in re.findall(r'(?:cp|cp_cam)\.vl\["([A-Z0-9_]+)"\]\["([A-Za-z0-9_]+)"\]', cs):
    if msg in sigs and sig not in sigs[msg]:
      used_sigs.add(f"{msg}.{sig}")
  check(not used_sigs, "carstate 引用的信号都在对应报文里", ", ".join(sorted(used_sigs)))

  # bydcan 里 pack 的信号名
  bc = _strip_comments((CAR_DIR / "bydcan.py").read_text(encoding="utf-8"))
  # 打包用到的报文
  for msg in sorted(set(re.findall(r'make_can_msg\("([A-Z0-9_]+)"', bc))):
    check(msg in msgs, f"bydcan 打包报文 {msg} 存在")

  # 反查：bydcan 里以字符串列出、但 DBC 里既不是报文也不是信号的
  all_sigs = {s for v in sigs.values() for s in v}
  quoted = set(re.findall(r'"([A-Za-z][A-Za-z0-9_]*)"', bc))
  unknown = sorted(q for q in quoted if q not in all_sigs and q not in msgs)
  check(not unknown, "bydcan 引用的信号都在 DBC 里", ", ".join(unknown[:10]))


# --------------------------------------------------------------------------- #
# 4. safety 头文件与 0.11 结构体一致
# --------------------------------------------------------------------------- #
def check_safety_fields(opendbc: Path | None) -> None:
  hdr = SAFETY_H.read_text(encoding="utf-8")
  used = set(re.findall(r"\.(\w+)\s*=", hdr))
  # 只取 BYD_STEERING_LIMITS 块里的字段
  block = re.search(r"TorqueSteeringLimits\s+\w+\s*=\s*\{(.*?)\};", hdr, re.S)
  used = set(re.findall(r"\.(\w+)\s*=", block.group(1))) if block else set()

  if opendbc:
    decl = opendbc / "safety" / "safety_declarations.h"
    if decl.exists():
      txt = decl.read_text(encoding="utf-8", errors="replace")
      m = re.search(r"typedef struct \{(.*?)\}\s*TorqueSteeringLimits;", txt, re.S)
      fields = set(re.findall(r"const\s+[\w\s\*]+?\s(\w+);", m.group(1))) if m else set()
      unknown = sorted(used - fields)
      check(m is not None and not unknown, "TorqueSteeringLimits 字段名与 0.11 一致",
            f"未知字段 {unknown}" if unknown else "")
    else:
      check(False, "找到 safety_declarations.h", str(decl))
  else:
    required = {"max_torque", "dynamic_max_torque", "max_rate_up", "max_rate_down",
                "max_rt_delta", "type", "driver_torque_allowance",
                "driver_torque_multiplier", "max_torque_error"}
    check(not (used - required - {"max_torque_lookup"}),
          "限幅字段命名符合 0.11", ", ".join(sorted(used - required)))
    check("max_steer" not in used, "未使用 0.10 的 max_steer 字段")


# --------------------------------------------------------------------------- #
# 5. 接线检查（需要 opendbc 检出）
# --------------------------------------------------------------------------- #
def check_wiring(opendbc: Path) -> None:
  decl = (opendbc / "safety" / "safety_declarations.h")
  sh = (opendbc / "safety" / "safety.h")
  capnp = (opendbc / "car" / "car.capnp")
  vals = (opendbc / "car" / "values.py")
  ovr = (opendbc / "car" / "torque_data" / "override.toml")

  if decl.exists():
    t = decl.read_text(encoding="utf-8", errors="replace")
    check(re.search(r"#define\s+SAFETY_BYD\s+35U", t) is not None, "safety_declarations.h 有 SAFETY_BYD 35U")
  if sh.exists():
    t = sh.read_text(encoding="utf-8", errors="replace")
    check("modes/byd.h" in t, "safety.h 已 include byd.h")
    check("{SAFETY_BYD, &byd_hooks}" in t, "safety.h 已注册 byd_hooks")
  if capnp.exists():
    t = capnp.read_text(encoding="utf-8", errors="replace")
    check(re.search(r"\bbyd\s+@35\s*;", t) is not None, "car.capnp 有 byd @35")
  if vals.exists():
    t = vals.read_text(encoding="utf-8", errors="replace")
    check("from opendbc.car.byd.values import CAR as BYD" in t, "car/values.py 导入 BYD")
    check(re.search(r"Platform\s*=\s*[^\n]*\bBYD\b", t) is not None, "Platform 联合包含 BYD")
  if ovr.exists():
    t = ovr.read_text(encoding="utf-8", errors="replace")
    check('"BYD_TANG_DMI_21"' in t, "override.toml 有唐 DM-i 扭矩参数")

  check((opendbc / "car" / "byd" / "values.py").exists(), "byd 包已放入 opendbc/car/byd")
  check((opendbc / "dbc" / "byd_han_dmev_2020.dbc").exists(), "DBC 已放入 opendbc/dbc")
  check((opendbc / "safety" / "modes" / "byd.h").exists(), "byd.h 已放入 opendbc/safety/modes")


# --------------------------------------------------------------------------- #
# 6. 语义一致性（无 opendbc 依赖的粗查）
# --------------------------------------------------------------------------- #
def check_api_symbols(ref: Path) -> None:
  """检查 byd.h 依赖的宏/函数/全局量在参考 opendbc 里确实存在（C 侧无法本地编译时的兜底）。"""
  sources = []
  for p in ref.rglob("*.h"):
    sources.append(p.read_text(encoding="utf-8", errors="replace"))
  blob = "\n".join(sources)

  required = [
    "steer_torque_cmd_checks", "pcm_cruise_check", "update_sample", "to_signed",
    "GET_BYTE", "GET_BIT", "UNUSED", "BUILD_SAFETY_CFG",
    "torque_meas", "vehicle_moving", "gas_pressed", "brake_pressed",
    "TorqueSteeringLimits", "TorqueMotorLimited", "CanMsg", "RxCheck", "safety_config",
  ]
  missing = [s for s in required if s not in blob]
  check(not missing, "byd.h 依赖的 safety 符号都存在", ", ".join(missing))

  # safety_hooks 的字段名
  m = re.search(r"typedef struct \{(.*?)\}\s*safety_hooks;", blob, re.S)
  hook_fields = set(re.findall(r"^\s*\w+\s+(\w+)\s*;", m.group(1), re.M)) if m else set()
  used = set(re.findall(r"\.(\w+)\s*=\s*(?:byd|no)?\w*_?(?:init|rx_hook|tx_hook|fwd_hook|cheat)",
                        SAFETY_H.read_text(encoding="utf-8")))
  unknown = sorted(used - hook_fields) if hook_fields else []
  check(m is not None and not unknown, "safety_hooks 字段名一致",
        f"未知字段 {unknown}" if unknown else "")


def check_semantics() -> None:
  vals = (CAR_DIR / "values.py").read_text(encoding="utf-8")
  itf = (CAR_DIR / "interface.py").read_text(encoding="utf-8")

  check('dbc_dict: DbcDict = field(default_factory=lambda: {Bus.pt: "byd_han_dmev_2020"})' in vals,
        "values.py 指向 byd_han_dmev_2020.dbc")
  check("OWN_CAR" in vals and "OWN_CAR" in itf, "OWN_CAR 已定义并被 interface 使用")
  check("candidate not in OWN_CAR" in itf, "dashcamOnly 只对自己的车放开")
  check("CAR.BYD_TANG_DMI_21" in vals.split("TORQUE_LAT_CAR")[1].splitlines()[0],
        "唐 DM-i 在 TORQUE_LAT_CAR 中（需配 override.toml）")
  check("BTN_AccUpDown_Cmd" in (CAR_DIR / "carstate.py").read_text(encoding="utf-8"),
        "SET/RES 按键读的是 BTN_AccUpDown_Cmd")
  check("max_steer" not in SAFETY_H.read_text(encoding="utf-8"), "safety 未用旧字段 max_steer")


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--opendbc", help="已打完补丁的 opendbc 检出根目录（含 safety/ 与 car/）")
  ap.add_argument("--ref", help="未打补丁的上游 opendbc 参考目录，只做 API 符号核对")
  args = ap.parse_args()

  check_syntax()
  check_no_binaries()

  msgs, sigs = parse_dbc(DBC_PATH)
  check(len(msgs) >= 16, "DBC 报文数 >= 16", str(len(msgs)))
  check_dbc(msgs, sigs)
  check_safety_fields(Path(args.opendbc) if args.opendbc else None)
  check_semantics()

  if args.opendbc:
    check_wiring(Path(args.opendbc))

  if args.ref:
    check_api_symbols(Path(args.ref))

  width = max(len(lbl) for _, lbl in RESULTS)
  fails = 0
  for ok, label in RESULTS:
    print(f"[{'PASS' if ok else 'FAIL'}] {label}")
    fails += 0 if ok else 1
  print(f"\n{len(RESULTS) - fails}/{len(RESULTS)} passed")
  return 0 if fails == 0 else 1


if __name__ == "__main__":
  sys.exit(main())