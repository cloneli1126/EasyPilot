#!/bin/sh
# Drop the plaintext BYD package over the encrypted one. Reversible: rollback.sh
set -e
ROOT="${1:-/data/openpilot}"
DEST="$ROOT/opendbc_repo/opendbc"
HERE=$(cd "$(dirname "$0")" && pwd)
STAMP=$(date +%Y%m%d-%H%M%S)
BAK="$DEST/car/byd/.enc-backup-$STAMP"

mkdir -p "$BAK"
cp -a "$DEST"/car/byd/*.py "$BAK"/
[ -f "$DEST/dbc/byd_tang_dmi_21.dbc" ] && cp -a "$DEST/dbc/byd_tang_dmi_21.dbc" "$BAK"/

cp -a "$HERE"/opendbc/car/byd/*.py "$DEST"/car/byd/
mkdir -p "$DEST/dbc"
cp -a "$HERE"/opendbc/dbc/byd_tang_dmi_21.dbc "$DEST"/dbc/

# stale bytecode would keep the old package alive
find "$DEST/car/byd" -name '__pycache__' -type d -prune -exec rm -rf '{}' + || true

echo "BYD package replaced. Encrypted originals: $BAK"
echo "restart openpilot to pick it up (reboot, or: sudo systemctl restart comma)"
