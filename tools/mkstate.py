#!/usr/bin/env python3
"""Build the boot-state area (0xF0000, two 4 KB sectors) for the Picco A/B loader.

Layout must match common/boot_state/include/boot_state.h (96-byte record, pinned
there by static_asserts). crc32 is zlib's CRC-32 over the bytes before the crc32
field, which equals esp_rom_crc32_le(0, ...) on the chip.

Examples:
  mkstate.py --active A --img-a out/app_a.bin --img-b out/app_b.bin -o out/state.bin
  mkstate.py --active B --state trial --img-a out/app_a.bin --img-b out/app_b.bin -o out/state.bin
  mkstate.py --empty -o out/state.bin          # erased: loader sees "no record"
"""
import argparse
import hashlib
import struct
import sys
import zlib

BS_MAGIC = 0x52444C50
BS_FORMAT = 1
SECTOR = 0x1000
SLOT_SIZE = 0x720000
STATES = {"valid": 1, "trial": 2}
SLOTS = {"A": 0, "B": 1}
REC_FMT = "<III4B2I32s32s"          # up to and including sha256[1]
assert struct.calcsize(REC_FMT) == 88


def image_len_sha(path):
    """Length of an esptool app image file and its appended SHA-256."""
    data = open(path, "rb").read()
    if len(data) < 24 + 32 or data[0] != 0xE9:
        sys.exit(f"{path}: not an ESP app image")
    if data[23] != 1:
        sys.exit(f"{path}: image has no appended SHA-256 (hash_appended = 0)")
    if len(data) > SLOT_SIZE:
        sys.exit(f"{path}: {len(data)} bytes is larger than a slot ({SLOT_SIZE})")
    body, sha = data[:-32], data[-32:]
    if hashlib.sha256(body).digest() != sha:
        sys.exit(f"{path}: appended SHA-256 does not match (file padded or truncated?)")
    return len(data), sha


def record(active, state, fallback, max_tries, seq, imgs, tries_used):
    lens, shas = [0, 0], [b"\0" * 32, b"\0" * 32]
    for i, path in enumerate(imgs):
        if path:
            lens[i], shas[i] = image_len_sha(path)
    body = struct.pack(REC_FMT, BS_MAGIC, BS_FORMAT, seq, active, state, fallback,
                       max_tries, lens[0], lens[1], shas[0], shas[1])
    tries = 0xFFFFFFFF & ~((1 << tries_used) - 1)
    return body + struct.pack("<II", zlib.crc32(body), tries)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--active", choices=SLOTS, help="slot to boot")
    p.add_argument("--state", choices=STATES, default="valid")
    p.add_argument("--fallback", choices=SLOTS, help="default: the other slot")
    p.add_argument("--max-tries", type=int, default=3)
    p.add_argument("--seq", type=int, default=1)
    p.add_argument("--tries-used", type=int, default=0, help="pre-clear this many bits of tries")
    p.add_argument("--sector", type=int, choices=(0, 1), default=0, help="sector to put the record in")
    p.add_argument("--img-a"), p.add_argument("--img-b")
    p.add_argument("--empty", action="store_true", help="both sectors erased")
    p.add_argument("-o", "--out", required=True)
    a = p.parse_args()

    area = bytearray(b"\xff" * 2 * SECTOR)
    if not a.empty:
        if a.active is None:
            p.error("--active is required unless --empty")
        act = SLOTS[a.active]
        fb = SLOTS[a.fallback] if a.fallback else 1 - act
        rec = record(act, STATES[a.state], fb, a.max_tries, a.seq, (a.img_a, a.img_b), a.tries_used)
        assert len(rec) == 96
        area[a.sector * SECTOR:a.sector * SECTOR + 96] = rec
    open(a.out, "wb").write(area)
    print(f"{a.out}: " + ("empty" if a.empty else
          f"active={a.active} state={a.state} seq={a.seq} sector={a.sector} tries_used={a.tries_used}"))


if __name__ == "__main__":
    main()
