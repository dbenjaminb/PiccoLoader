#!/usr/bin/env bash
# Merge a full 16 MB flash image (plan §6) for QEMU, or for the dev board.
#
#   tools/mkflash.sh [-o out/flash.bin] [--idf-bootloader] [--no-loader]
#                    [--state out/state.bin] [--a out/app_a.bin] [--b out/app_b.bin]
#
# Default parts: Boox bootloader, partition table and otadata from boox/,
# out/loader.bin at 0xE0000, out/state.bin at 0xF0000, app_a at 0x100000,
# app_b at 0x820000. --no-loader puts app A at 0xE0000 instead (no loader, no
# state, no B): the plain "does the bootloader start it" image.
# Never write the result to the Picco: it replaces the boot area below 0xE0000.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/out/flash.bin"; BL="$ROOT/boox/bootloader.bin"; LOADER=1
STATE="$ROOT/out/state.bin"; A="$ROOT/out/app_a.bin"; B="$ROOT/out/app_b.bin"
while [ $# -gt 0 ]; do
  case "$1" in
    -o) OUT="$2"; shift ;;
    --idf-bootloader) BL="$ROOT/out/idf-bootloader.bin" ;;
    --no-loader) LOADER=0 ;;
    --state) STATE="$2"; shift ;;
    --a) A="$2"; shift ;;
    --b) B="$2"; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac; shift
done
ESPTOOL="${ESPTOOL:-$HOME/.venvs/esptool/bin/esptool}"
parts=(0x0 "$BL" 0x8000 "$ROOT/boox/partition-table.bin" 0x15000 "$ROOT/boox/otadata.bin")
if [ $LOADER = 1 ]; then
  parts+=(0xE0000 "$ROOT/out/loader.bin" 0xF0000 "$STATE" 0x100000 "$A" 0x820000 "$B")
else
  parts+=(0xE0000 "$A")
fi
for ((i = 1; i < ${#parts[@]}; i += 2)); do
  [ -f "${parts[i]}" ] || { echo "missing ${parts[i]}" >&2; exit 1; }
done
if [ $LOADER = 1 ]; then
  # Each app must fit its slot (0x720000); the plan's build limit is 7 MiB.
  for f in "$A" "$B"; do
    [ "$(stat -c %s "$f")" -le $((0x700000)) ] || { echo "$f is over 7 MiB" >&2; exit 1; }
  done
  [ "$(stat -c %s "$ROOT/out/loader.bin")" -le $((0x10000)) ] || { echo "loader.bin is over 64 KB" >&2; exit 1; }
fi
"$ESPTOOL" --chip esp32s3 merge-bin --pad-to-size 16MB -o "$OUT" "${parts[@]}" | tail -1
