#!/usr/bin/env bash
# Build the Picco A/B loader image (plan §4.4).
#
#   loader/build.sh [dev|picco]
#
# dev   (default): stage 2 logs on UART0 (re-attaches GPIO43/44)  -> out/loader.bin
# picco          : no console, never touches GPIOs                -> out/loader-picco.bin
#
# Steps: build stage 2 as an IDF bootloader (loader/stage2), embed its
# bootloader.bin in stage 1, link stage 1, package with esptool elf2image.
set -euo pipefail
VARIANT="${1:-dev}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${IDF_PATH:=$HOME/esp/esp-idf-v5.5.5}"
. "$IDF_PATH/export.sh" >/dev/null 2>&1
ESPTOOL="${ESPTOOL:-$HOME/.venvs/esptool/bin/esptool}"   # esptool v5 (IDF bundles v4)

case "$VARIANT" in
  dev)   DEFAULTS="sdkconfig.defaults"; OUTBIN="$ROOT/out/loader.bin" ;;
  picco) DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.picco"; OUTBIN="$ROOT/out/loader-picco.bin" ;;
  *) echo "usage: $0 [dev|picco]" >&2; exit 2 ;;
esac

S2="$ROOT/loader/stage2"; B="$S2/build_$VARIANT"
mkdir -p "$ROOT/out" "$B"
( cd "$S2" && idf.py -B "$B" -DSDKCONFIG="$B/sdkconfig" -DSDKCONFIG_DEFAULTS="$DEFAULTS" bootloader >"$B.log" 2>&1 ) \
  || { grep -E "error|Error" "$B.log" | head -20; echo "stage 2 build failed, see $B.log" >&2; exit 1; }
STAGE2="$B/bootloader/bootloader.bin"

S1="$ROOT/loader/stage1"; O="$B/stage1"; mkdir -p "$O"
# The release tag (v0.1.0-alpha) when built from one, else tag-commits-hash or a
# bare hash; LOADER_VERSION overrides. safe.directory: CI builds as root in Docker.
# The app descriptor field holds 31 chars.
VERSION="${LOADER_VERSION:-$(git -c safe.directory="$ROOT" -C "$ROOT" describe --tags --always --dirty 2>/dev/null || date -u +%Y%m%d)}-$VARIANT"
if [ "${#VERSION}" -gt 31 ]; then
  echo "version '$VERSION' is over 31 characters" >&2; exit 1
fi
xtensa-esp32s3-elf-gcc -Os -mlongcalls -ffreestanding -fno-builtin -nostdlib -Wall -Wextra -Werror \
  -DSTAGE2_BIN="\"$STAGE2\"" -DLOADER_VERSION="\"$VERSION\"" \
  -T "$S1/stage1.ld" -Wl,--gc-sections -Wl,-Map="$O/stage1.map" \
  -o "$O/stage1.elf" "$S1/stage1.c"

# Not esptool elf2image: it would put DROM and IROM in separate 64 KB pages (see mkimage.py).
python3 "$S1/mkimage.py" "$O/stage1.elf" "$OUTBIN"

SIZE=$(stat -c %s "$OUTBIN")
if [ "$SIZE" -gt $((0x10000)) ]; then
  echo "$OUTBIN is $SIZE bytes, over the 64 KB loader area" >&2; exit 1
fi
echo "$OUTBIN: $SIZE bytes (stage 2: $(stat -c %s "$STAGE2") bytes), version $VERSION"
"$ESPTOOL" image-info "$OUTBIN" >"$O/image-info.txt" 2>&1 || { cat "$O/image-info.txt"; exit 1; }
grep -E "^ +[0-9]+ +0x|Entry point|Checksum|Validation hash" "$O/image-info.txt"
