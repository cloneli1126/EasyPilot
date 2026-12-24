#!/usr/bin/env python3
"""把 EasyPilot 的 BYD 明文实现打进一个 opendbc 检出目录。

用法：
  python apply.py --opendbc <path/to/opendbc_repo/opendbc>          # 实际写入
  python apply.py --opendbc <path> --dry-run                        # 只看会改什么
  python apply.py --opendbc <path> --force                          # 已打过也覆盖文件

特性：
  * 幂等：接线补丁已存在时不会重复插入；
  * 只改 6 个上游文件，且每处都校验锚点存在，锚点缺失直接报错（不会写坏）；
  * 不动 git，不改 submodule，不碰 panda 固件。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "files" / "opendbc"

EDITS: list[tuple[str, str, str, str]] = [
  # (相对路径, 锚点, 要插入的文本, 幂等判定子串)
  ("safety/safety_declarations.h",
   "#define SAFETY_VOLKSWAGEN_MEB 34U",
   "\n#define SAFETY_BYD 35U",
   "SAFETY_BYD"),

  ("safety/safety.h",
   '#include "opendbc/safety/modes/hyundai_canfd.h"',
   '\n#include "opendbc/safety/modes/byd.h"',
   "modes/byd.h"),

  ("safety/safety.h",
   "{SAFETY_TESLA, &tesla_hooks},",
   "\n    {SAFETY_BYD, &byd_hooks},",
   "SAFETY_BYD, &byd_hooks"),

  ("car/car.capnp",
   "volkswagenMeb @34;",
   "\n    byd @35;",
   "byd @35"),

  ("car/values.py",
   "from opendbc.car.body.values import CAR as BODY",
   "\nfrom opendbc.car.byd.values import CAR as BYD",
   "from opendbc.car.byd.values import CAR as BYD"),
]

PLATFORM_OLD = ("Platform = BODY | CHRYSLER | FORD | GM | HONDA | HYUNDAI | MAZDA | MOCK | NISSAN | PSA | RIVIAN | "
                "SUBARU | TESLA | TOYOTA | VOLKSWAGEN")
PLATFORM_NEW = ("Platform = BODY | BYD | CHRYSLER | FORD | GM | HONDA | HYUNDAI | MAZDA | MOCK | NISSAN | PSA | "
                "RIVIAN | SUBARU | TESLA | TOYOTA | VOLKSWAGEN")

TORQUE_LINE = '"BYD_TANG_DMI_21" = [2.2, 2.5, 0.145]'


def copy_files(root: Path, force: bool, dry: bool) -> list[str]:
  log = []
  jobs = [
    (SRC / "car" / "byd", root / "car" / "byd"),
    (SRC / "dbc" / "byd_han_dmev_2020.dbc", root / "dbc" / "byd_han_dmev_2020.dbc"),
    (SRC / "safety" / "modes" / "byd.h", root / "safety" / "modes" / "byd.h"),
  ]
  for src, dst in jobs:
    exists = dst.exists()
    if exists and not force:
      log.append(f"skip (exists)  {dst.relative_to(root)}")
      continue
    log.append(f"copy           {dst.relative_to(root)}")
    if dry:
      continue
    if src.is_dir():
      dst.parent.mkdir(parents=True, exist_ok=True)
      if exists:
        shutil.rmtree(dst)
      shutil.copytree(src, dst)
    else:
      dst.parent.mkdir(parents=True, exist_ok=True)
      shutil.copy2(src, dst)
  return log


def apply_text_edits(root: Path, dry: bool) -> list[str]:
  log = []
  for rel, anchor, insert, marker in EDITS:
    p = root / rel
    t = p.read_text(encoding="utf-8")
    if marker in t:
      log.append(f"skip (done)    {rel}: {marker}")
      continue
    if anchor not in t:
      raise SystemExit(f"ERROR 锚点不存在于 {rel}: {anchor!r}")
    log.append(f"patch          {rel}: + {marker}")
    if dry:
      continue
    p.write_text(t.replace(anchor, anchor + insert, 1), encoding="utf-8")

  # values.py 的 Platform 联合
  p = root / "car" / "values.py"
  t = p.read_text(encoding="utf-8")
  if PLATFORM_OLD in t:
    log.append("patch          car/values.py: Platform |= BYD")
    if not dry:
      p.write_text(t.replace(PLATFORM_OLD, PLATFORM_NEW, 1), encoding="utf-8")
  elif PLATFORM_NEW in t:
    log.append("skip (done)    car/values.py: Platform |= BYD")
  else:
    raise SystemExit("ERROR car/values.py 的 Platform 行既不是已知旧版也不是已打版，请手工确认")

  # 扭矩参数
  p = root / "car" / "torque_data" / "override.toml"
  t = p.read_text(encoding="utf-8")
  if TORQUE_LINE in t:
    log.append("skip (done)    car/torque_data/override.toml")
  else:
    log.append("patch          car/torque_data/override.toml: + BYD_TANG_DMI_21")
    if not dry:
      if not t.endswith("\n"):
        t += "\n"
      p.write_text(t + "\n" + TORQUE_LINE + "\n", encoding="utf-8")
  return log


def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--opendbc", required=True, help="opendbc 检出根目录（含 safety/ 与 car/）")
  ap.add_argument("--dry-run", action="store_true")
  ap.add_argument("--force", action="store_true", help="覆盖已存在的 byd 文件")
  args = ap.parse_args()

  root = Path(args.opendbc)
  if not (root / "safety" / "safety.h").exists():
    raise SystemExit(f"ERROR 看起来不是 opendbc 根目录: {root}")

  lines = copy_files(root, args.force, args.dry_run) + apply_text_edits(root, args.dry_run)
  print("\n".join(lines))
  print("\n完成" + ("（dry-run，未写盘）" if args.dry_run else "") +
        "。下一步：python verify_port.py --opendbc " + str(root))
  return 0


if __name__ == "__main__":
  sys.exit(main())