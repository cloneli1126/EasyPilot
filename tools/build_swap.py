#!/usr/bin/env python3
"""Assemble the drop-in that replaces the car's encrypted BYD package with our plaintext one.

The device build (sunnypilot_chn 2025.002.000) ships `opendbc/car/byd/*.py` as pyarmor
binaries and makes the car itself encrypted-only. Everything else in that tree is plaintext
and already wired for BYD:

  opendbc/car/values.py:21        from opendbc.car.byd.values import CAR as BYD   (try/except)
  cereal/car.capnp:781            byd @35
  opendbc/car/torque_data/override.toml   ~45 BYD platform rows
  sunnypilot/selfdrive/.../nnlc   from opendbc.car.byd.values import lateral_weights

So the swap is file-for-file: 8 python files + 1 DBC. This script stages exactly that,
plus install/rollback for the car.

    python tools/build_swap.py            # -> dist/byd-swap/
"""
from __future__ import annotations

import hashlib
import pathlib
import shutil

REPO = pathlib.Path(__file__).resolve().parents[1]
SRC = REPO / "src/byd-port/files/opendbc"
OUT = REPO / "dist/byd-swap"
DBC = "byd_han_dmev_2020.dbc"

INSTALL_SH = """#!/bin/sh
# Drop the plaintext BYD package over the encrypted one. Reversible: rollback.sh
set -e
ROOT="${1:-/data/openpilot}"
DEST="$ROOT/opendbc_repo/opendbc"
HERE=$(cd "$(dirname "$0")" && pwd)
STAMP=$(date +%Y%m%d-%H%M%S)
BAK="$DEST/car/byd/.enc-backup-$STAMP"

mkdir -p "$BAK"
cp -a "$DEST"/car/byd/*.py "$BAK"/
[ -f "$DEST/dbc/__DBC__" ] && cp -a "$DEST/dbc/__DBC__" "$BAK"/

cp -a "$HERE"/opendbc/car/byd/*.py "$DEST"/car/byd/
mkdir -p "$DEST/dbc"
cp -a "$HERE"/opendbc/dbc/__DBC__ "$DEST"/dbc/

# stale bytecode would keep the old package alive
find "$DEST/car/byd" -name '__pycache__' -type d -prune -exec rm -rf '{}' + || true

echo "BYD package replaced. Encrypted originals: $BAK"
echo "restart openpilot to pick it up (reboot, or: sudo systemctl restart comma)"
"""

ROLLBACK_SH = """#!/bin/sh
# Put the encrypted BYD package back. Uses the newest .enc-backup-* directory.
set -e
ROOT="${1:-/data/openpilot}"
DEST="$ROOT/opendbc_repo/opendbc"
BAK=$(ls -1d "$DEST"/car/byd/.enc-backup-* 2>/dev/null | tail -1)
if [ -z "$BAK" ]; then echo "no backup found under $DEST/car/byd"; exit 1; fi

cp -a "$BAK"/*.py "$DEST"/car/byd/
[ -f "$BAK/__DBC__" ] && cp -a "$BAK/__DBC__" "$DEST"/dbc/
find "$DEST/car/byd" -name '__pycache__' -type d -prune -exec rm -rf '{}' + || true
echo "restored from $BAK"
"""


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "opendbc/car/byd").mkdir(parents=True)
    (OUT / "opendbc/dbc").mkdir(parents=True)

    files = sorted((SRC / "car/byd").glob("*.py"))
    if len(files) != 8:
        raise SystemExit(f"expected 8 byd python files, found {len(files)}")
    for f in files:
        shutil.copy2(f, OUT / "opendbc/car/byd" / f.name)

    dbc = SRC / "dbc" / DBC
    if not dbc.is_file():
        raise SystemExit(f"missing {dbc}")
    shutil.copy2(dbc, OUT / "opendbc/dbc" / DBC)

    (OUT / "install.sh").write_text(INSTALL_SH.replace("__DBC__", DBC), encoding="utf-8", newline="\n")
    (OUT / "rollback.sh").write_text(ROLLBACK_SH.replace("__DBC__", DBC), encoding="utf-8", newline="\n")

    manifest = []
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            manifest.append(f"{digest}  {p.relative_to(OUT).as_posix()}")
    (OUT / "MANIFEST.sha256").write_text("\n".join(manifest) + "\n", encoding="utf-8", newline="\n")

    print(f"staged {len(files) + 1} files -> {OUT.relative_to(REPO)}")
    for line in manifest:
        print("  ", line.split("  ", 1)[1])


if __name__ == "__main__":
    main()