#!/bin/sh
# Put the encrypted BYD package back. Uses the newest .enc-backup-* directory.
set -e
ROOT="${1:-/data/openpilot}"
DEST="$ROOT/opendbc_repo/opendbc"
BAK=$(ls -1d "$DEST"/car/byd/.enc-backup-* 2>/dev/null | tail -1)
if [ -z "$BAK" ]; then echo "no backup found under $DEST/car/byd"; exit 1; fi

cp -a "$BAK"/*.py "$DEST"/car/byd/
[ -f "$BAK/byd_tang_dmi_21.dbc" ] && cp -a "$BAK/byd_tang_dmi_21.dbc" "$DEST"/dbc/
find "$DEST/car/byd" -name '__pycache__' -type d -prune -exec rm -rf '{}' + || true
echo "restored from $BAK"
