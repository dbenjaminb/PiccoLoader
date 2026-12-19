#!/usr/bin/env bash
# Build test-apps/testapp as app_a.bin, app_b.bin, app_b_crash.bin into out/.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${IDF_PATH:=$HOME/esp/esp-idf-v5.5.5}"
. "$IDF_PATH/export.sh" >/dev/null
mkdir -p "$ROOT/out"
cd "$ROOT/test-apps/testapp"
build() { # name letter crash
  idf.py -B "build_$1" -DAPP_NAME="$2" -DCRASH_BEFORE_CONFIRM="$3" build >"build_$1.log" 2>&1 \
    || { tail -40 "build_$1.log"; exit 1; }
  cp "build_$1/testapp.bin" "$ROOT/out/app_$1.bin"
  echo "out/app_$1.bin $(stat -c %s "$ROOT/out/app_$1.bin") bytes"
}
build a A 0
build b B 0
build b_crash B 1
cp build_a/bootloader/bootloader.bin "$ROOT/out/idf-bootloader.bin"
cp build_a/partition_table/partition-table.bin "$ROOT/out/idf-partition-table.bin"
