#!/usr/bin/env python3
"""Package stage1.elf as an ESP32-S3 app image that fits in 64 KB.

esptool elf2image always moves each flash segment into a later 64 KB page, so
an image with both a DROM and an IROM segment is at least ~128 KB. The loader
area is 64 KB, so this packer puts both in flash page 0 of the image:

  header (24) | DROM: app desc + stage 2 | IRAM: stage 1 code | padding segment
  | IROM placeholder at file offset == vaddr % 64 KB | checksum | SHA-256

Format as esptool writes it (ESP32-S3, extended header, hash appended).
Check the result with `esptool image-info` (checksum and hash).

usage: mkimage.py stage1.elf out.bin
"""
import hashlib
import struct
import sys

PAGE = 0x10000
DROM = (0x3C000000, 0x3E000000)
IROM = (0x42000000, 0x44000000)
IRAM = (0x40370000, 0x403E0000)


def load_segments(path):
    d = open(path, "rb").read()
    if d[:4] != b"\x7fELF" or d[4] != 1 or d[5] != 1:
        sys.exit("not a 32-bit little-endian ELF")
    entry, phoff = struct.unpack_from("<II", d, 0x18)
    phentsize, phnum = struct.unpack_from("<HH", d, 0x2A)
    segs = []
    for i in range(phnum):
        p_type, p_off, p_vaddr, _, p_filesz, p_memsz, _, _ = struct.unpack_from("<8I", d, phoff + i * phentsize)
        if p_type != 1 or p_memsz == 0:
            continue
        if p_memsz != p_filesz:
            sys.exit(f"segment at {p_vaddr:#x} has bss; stage 1 must not")
        data = d[p_off:p_off + p_filesz]
        data += b"\0" * (-len(data) % 4)
        segs.append((p_vaddr, data))
    return entry, segs


def kind(addr):
    for name, (lo, hi) in (("DROM", DROM), ("IROM", IROM), ("IRAM", IRAM)):
        if lo <= addr < hi:
            return name
    sys.exit(f"segment at {addr:#x} is not DROM, IROM or IRAM")


def main():
    elf, out = sys.argv[1:3]
    entry, segs = load_segments(elf)
    by = {"DROM": [], "IROM": [], "IRAM": []}
    for addr, data in segs:
        by[kind(addr)].append((addr, data))
    if len(by["DROM"]) != 1 or len(by["IROM"]) != 1:
        sys.exit("need exactly one DROM and one IROM segment")
    drom, irom = by["DROM"][0], by["IROM"][0]

    # Header: magic, segment count, DIO, 16MB|80MHz, entry; then the extended
    # header: WP pin 0xEE, drive strengths, chip id 9 (ESP32-S3), min rev 0,
    # min_rev_full 0, max_rev_full 99, reserved, hash_appended 1.
    order = [drom] + by["IRAM"]
    body = bytearray()
    checksum = 0xEF

    def put(addr, data):
        nonlocal checksum
        body.extend(struct.pack("<II", addr, len(data)))
        body.extend(data)
        for b in data:
            checksum ^= b

    HDR = 24
    if drom[0] % PAGE != HDR + 8:
        sys.exit(f"DROM must start at vaddr % 64K == 0x20 (is {drom[0]:#x})")
    for addr, data in order:
        put(addr, data)
    # Padding segment (load address 0: neither loaded nor mapped) so that the
    # IROM data starts at file offset == its vaddr % 64 KB, still in page 0.
    want = irom[0] % PAGE
    pos = HDR + len(body)                      # where the padding header goes
    pad = want - 8 - (pos + 8)                 # padding data length
    if pad < 0 or pad % 4:
        sys.exit(f"IROM vaddr {irom[0]:#x} is too low or misaligned for this image (at {pos:#x})")
    put(0, b"\0" * pad)
    put(irom[0], irom[1])
    assert HDR + len(body) - len(irom[1]) == want

    hdr = struct.pack("<BBBBI", 0xE9, len(order) + 2, 2, 0x4F, entry)
    ext = struct.pack("<BBBBHBHH4sB", 0xEE, 0, 0, 0, 9, 0, 0, 99, b"\0" * 4, 1)
    img = bytearray(hdr + ext + body)
    img.extend(b"\0" * ((15 - len(img) % 16) % 16))
    img.append(checksum)
    img.extend(hashlib.sha256(img).digest())
    if len(img) > PAGE:
        sys.exit(f"image is {len(img)} bytes, over 64 KB")
    open(out, "wb").write(img)


if __name__ == "__main__":
    main()
