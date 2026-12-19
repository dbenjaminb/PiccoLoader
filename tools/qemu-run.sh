#!/usr/bin/env bash
# Run a merged 16 MB flash image (tools/mkflash.sh) in Espressif's QEMU, as
# `idf.py qemu` would: -M esp32s3 -m 32M, default eFuse image, UART0 on stdio.
#   tools/qemu-run.sh [flash.bin] [seconds]     (0 seconds = run until Ctrl-A X)
# The image is copied first, because QEMU writes flash changes back to the file.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${1:-$ROOT/out/flash.bin}"; SECS="${2:-0}"
: "${IDF_PATH:=$HOME/esp/esp-idf-v5.5.5}"
. "$IDF_PATH/export.sh" >/dev/null 2>&1
WORK="$ROOT/out/qemu"; mkdir -p "$WORK"
cp "$IMG" "$WORK/flash.bin"
[ -f "$WORK/efuse.bin" ] || python - "$IDF_PATH" "$WORK/efuse.bin" <<'PY'
import sys; sys.path.insert(0, sys.argv[1] + '/tools/idf_py_actions'); sys.path.insert(0, sys.argv[1] + '/tools')
import qemu_ext
open(sys.argv[2], 'wb').write(qemu_ext.QEMU_TARGETS['esp32s3'].default_efuse)
PY
args=(qemu-system-xtensa -M esp32s3 -m 32M -nographic -serial mon:stdio
      -drive "file=$WORK/flash.bin,if=mtd,format=raw"
      -drive "file=$WORK/efuse.bin,if=none,format=raw,id=efuse"
      -global driver=nvram.esp32s3.efuse,property=drive,value=efuse)
if [ "$SECS" != 0 ]; then timeout "$SECS" "${args[@]}" </dev/null || true; else "${args[@]}"; fi
