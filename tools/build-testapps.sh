#!/usr/bin/env bash
# Build the test-app variants into out/:
#   app_a, app_b          v1  (phases 0-3)
#   app_b_crash           v1, aborts before confirming a trial
#   app_b_v2, app_a_v3    distinguishable update images (phase 4)
#   app_b_big             v4, ~5.3 MB like CrossPoint (5 MB random blob embedded)
# usage: build-testapps.sh [name ...]   (default: all)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${IDF_PATH:=$HOME/esp/esp-idf-v5.5.5}"
. "$IDF_PATH/export.sh" >/dev/null
mkdir -p "$ROOT/out"
cd "$ROOT/test-apps/testapp"

BLOB="$ROOT/out/blob/bigblob.bin"
if [ ! -f "$BLOB" ]; then   # deterministic, incompressible 5,000,000 bytes
  mkdir -p "$(dirname "$BLOB")"
  python3 -c "
import hashlib,sys
out=bytearray(); i=0
while len(out)<5000000: out+=hashlib.sha256(b'picco-bigblob-%d'%i).digest(); i+=1
open(sys.argv[1],'wb').write(out[:5000000])" "$BLOB"
fi

build() { # name letter crash version big
  local big=""; [ "$5" = 1 ] && big="$BLOB"
  idf.py -B "build_$1" -DAPP_NAME="$2" -DCRASH_BEFORE_CONFIRM="$3" -DAPP_VERSION="$4" -DBIG_BLOB="$big" \
      build >"build_$1.log" 2>&1 || { tail -40 "build_$1.log"; exit 1; }
  cp "build_$1/testapp.bin" "$ROOT/out/app_$1.bin"
  echo "out/app_$1.bin $(stat -c %s "$ROOT/out/app_$1.bin") bytes"
}
ALL="a b b_crash b_v2 a_v3 b_big"
SEL="${*:-$ALL}"
for n in $SEL; do
  case $n in
    a)       build a A 0 1 0 ;;
    b)       build b B 0 1 0 ;;
    b_crash) build b_crash B 1 1 0 ;;
    b_v2)    build b_v2 B 0 2 0 ;;
    a_v3)    build a_v3 A 0 3 0 ;;
    b_big)   build b_big B 0 4 1 ;;
    *) echo "unknown variant $n (have: $ALL)"; exit 2 ;;
  esac
done
if [ -d build_a ]; then
  cp build_a/bootloader/bootloader.bin "$ROOT/out/idf-bootloader.bin"
  cp build_a/partition_table/partition-table.bin "$ROOT/out/idf-partition-table.bin"
fi
