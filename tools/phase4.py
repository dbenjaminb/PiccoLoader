#!/usr/bin/env python3
"""Phase 4 (plan §9): updates written by the running copy, on the dev board.

The test app's 'u' command receives an image over the UART (921600 baud) into
the slot it is NOT running from, reads it back, checks the SHA-256 and the
image's own appended hash, and only then writes a TRIAL record and restarts.
This script is the host side of that protocol plus the phase-4 scenarios.

usage: tools/phase4.py [scenario ...]        (default: all, in the order below)
       (run with the IDF python, which has pyserial)
Each scenario first flashes: dev loader, a VALID record for A, app_a (v1) at A,
app_b (v1) at B. Logs: docs/logs/phase4/<scenario>.log, every line prefixed with
host time in ms.
Needs out/loader.bin and out/app_*.bin (loader/build.sh dev, tools/build-testapps.sh).
"""
import hashlib
import os
import re
import struct
import subprocess
import sys
import time
import zlib

import serial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
LOGS = os.path.join(ROOT, "docs", "logs", "phase4")
PORT = os.environ.get("PORT", "/dev/ttyACM0")
ESPTOOL = os.path.expanduser("~/.venvs/esptool/bin/esptool")
SLOT_SIZE = 0x720000
CONSOLE_BAUD, UP_BAUD, CHUNK = 115200, 921600, 4096
BAD = re.compile(r"Guru Meditation|abort\(\) was called|ALLOWED|REFUSED|guard FAIL|Brownout")


class Fail(Exception):
    pass


class Dev:
    def __init__(self, name):
        props = subprocess.run(["udevadm", "info", "-q", "property", "-n", PORT],
                               capture_output=True, text=True).stdout
        if "ID_VENDOR_ID=1a86" not in props:
            sys.exit(f"{PORT} is not the dev board's CH343 (1a86); refusing to flash")
        os.makedirs(LOGS, exist_ok=True)
        self.log = open(os.path.join(LOGS, name + ".log"), "w")
        self.lines = []            # every line seen
        self.pos = 0               # expect() searches from here
        self.raw = b""
        self.s = None
        self.t0 = time.monotonic()
        self.quiet_until = 0.0

    def ms(self):
        return (time.monotonic() - self.t0) * 1000

    def note(self, text):
        self.log.write(f"{self.ms():10.1f} ## {text}\n"); self.log.flush()

    def flash(self, a="app_a", b="app_b"):
        subprocess.run(f"python3 tools/mkstate.py --active A --img-a out/{a}.bin --img-b out/{b}.bin "
                       f"-o out/state4.bin", shell=True, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
        subprocess.run(f"{ESPTOOL} -p {PORT} -b 921600 --after no-reset write-flash --flash-mode keep "
                       f"--flash-freq keep --flash-size keep 0xE0000 out/loader.bin 0xF0000 out/state4.bin "
                       f"0x100000 out/{a}.bin 0x820000 out/{b}.bin", shell=True, check=True, cwd=ROOT,
                       stdout=subprocess.DEVNULL)
        self.note(f"flashed loader, VALID A, A={a}, B={b}")

    def open(self):
        self.s = serial.Serial(PORT, CONSOLE_BAUD, timeout=0.05)
        self.s.dtr = False; self.s.rts = True; time.sleep(0.1); self.s.rts = False

    def close(self):
        if self.s:
            self.s.close()
        self.log.close()

    def baud(self, b):
        self.s.baudrate = b

    # -- reading ------------------------------------------------------------
    def _fill(self):
        d = self.s.read(8192)
        self.raw += d
        return bool(d)

    def _take_lines(self):
        while b"\n" in self.raw:
            ln, self.raw = self.raw.split(b"\n", 1)
            text = ln.decode(errors="replace").rstrip("\r")
            self.lines.append(text)
            self.log.write(f"{self.ms():10.1f} {text}\n")
            if BAD.search(text):
                self.log.flush()
                raise Fail(f"bad line: {text}")
        self.log.flush()

    def expect(self, pattern, timeout=30):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while True:
            self._take_lines()
            for i in range(self.pos, len(self.lines)):
                m = rx.search(self.lines[i])
                if m:
                    self.pos = i + 1
                    return m
            if time.monotonic() > end:
                raise Fail(f"timeout waiting for /{pattern}/")
            self._fill()

    def reply_byte(self, timeout):
        end = time.monotonic() + timeout
        while not self.raw:
            if time.monotonic() > end:
                raise Fail("timeout waiting for chunk reply")
            self._fill()
        b, self.raw = self.raw[:1], self.raw[1:]
        if b in (b"K", b"R", b"E"):
            return b
        self.raw = b + self.raw      # a text line (e.g. a guard refusal)
        return b"E"

    def send(self, keys):
        wait = self.quiet_until - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.note(f"send {keys!r}")
        self.s.write(keys.encode())

    # -- the upload protocol (see cmd_upload in test-apps/testapp/main/main.c) --
    def upload(self, image, trial=True, bad_sha=False, flip=None, truncate=None, length=None,
               corrupt_chunks=()):
        data = bytearray(open(os.path.join(OUT, image + ".bin"), "rb").read())
        if flip is not None:
            data[flip] ^= 0x01             # transfer stays consistent; only the image hash breaks
        sha = bytearray(hashlib.sha256(data).digest())
        if bad_sha:
            sha[0] ^= 0x01                 # header names a different image
        n = len(data) if length is None else length
        self.note(f"upload {image} len={len(data)} hdr_len={n} trial={trial} bad_sha={bad_sha} "
                  f"flip={flip} truncate={truncate} corrupt={list(corrupt_chunks)}")
        self.send("u")
        m = self.expect(r"TESTAPP upload ready target=(\w+) baud=(\d+)")
        target = m.group(1)
        time.sleep(0.05)
        self.baud(UP_BAUD)
        t0 = time.monotonic()
        self.s.write(b"PUP1" + struct.pack("<II", n, 1 if trial else 0) + bytes(sha))
        try:
            m = self.expect(r"TESTAPP upload (go|fail)", timeout=120)
            if m.group(1) == "fail":
                return self._finish(m, target, t0)
            sent, idx = 0, 0
            limit = len(data) if truncate is None else truncate
            while sent < len(data) and sent < limit:
                chunk = bytes(data[sent:sent + CHUNK])
                crc = zlib.crc32(chunk)
                body = chunk
                if idx in corrupt_chunks:
                    body = bytes([chunk[0] ^ 0xFF]) + chunk[1:]   # wrong data, right crc: app asks again
                    corrupt_chunks = tuple(c for c in corrupt_chunks if c != idx)
                self.s.write(struct.pack("<II", sent, len(chunk)) + body + struct.pack("<I", crc))
                r = self.reply_byte(10)
                if r == b"R":
                    continue
                if r == b"E":
                    break
                sent += len(chunk)
                idx += 1
            m = self.expect(r"TESTAPP upload (ok|fail)", timeout=120)
            return self._finish(m, target, t0)
        finally:
            if self.s.baudrate != CONSOLE_BAUD:
                self.baud(CONSOLE_BAUD)

    def _finish(self, m, target, t0):
        self.baud(CONSOLE_BAUD)
        # The app switches back to 115200 only 100 ms after its last byte:
        # anything sent before then arrives garbled. Reading is fine meanwhile.
        self.quiet_until = time.monotonic() + 0.3
        line = self.lines[self.pos - 1]
        self.note(f"upload result after {time.monotonic() - t0:.1f} s: {line}")
        return line, target


# ---- scenarios ----------------------------------------------------------------
def ready(d, app, ver, state=r"VALID", extra=""):
    d.expect(rf"TESTAPP app={app} ver={ver} .*slot={app} .*state={state}{extra}", timeout=40)
    d.expect(r"TESTAPP ready")


def update(d, image, to, ver, seq_trial):
    """Upload image into the other slot, follow the trial boot and the confirm."""
    line, target = d.upload(image)
    if " ok " not in line or target != to:
        raise Fail(f"upload failed: {line}")
    d.expect(rf"pldr: record seq={seq_trial} .*active={to} state=TRIAL", timeout=40)
    d.expect(rf"pldr: slot {to}: SHA-256 ok")
    d.expect(rf"TESTAPP app={to} ver={ver} .*slot={to} .*state=TRIAL seq={seq_trial}")
    d.expect(rf"TESTAPP confirmed slot={to}")
    d.expect(r"TESTAPP ready")
    d.send("r")
    ready(d, to, ver, extra=rf" seq={seq_trial + 1} active={to}")
    return line


def unchanged(d, slot_b_ok=True):
    """After a refused upload: still A v1, still the original record, B as before."""
    d.send("i")
    d.expect(r"TESTAPP app=A ver=1 .*state=VALID seq=1 active=A")
    d.send("v")
    d.expect(r"TESTAPP verify slot=A ESP_OK")
    if slot_b_ok:
        d.expect(r"TESTAPP verify slot=B ESP_OK")
    d.send("r")
    d.expect(r"pldr: record seq=1 .*active=A state=VALID", timeout=40)
    ready(d, "A", 1, extra=" seq=1")


def sc_guard(d):
    ready(d, "A", 1)
    d.send("z")
    d.expect(r"TESTAPP guard other_slot first=allowed last=allowed")
    d.expect(r"TESTAPP guard ok")


def sc_round_trip(d):
    ready(d, "A", 1)
    update(d, "app_b_v2", "B", 2, seq_trial=2)
    update(d, "app_a_v3", "A", 3, seq_trial=4)


def sc_bad_sha(d):
    ready(d, "A", 1)
    line, _ = d.upload("app_b_v2", bad_sha=True)
    if "fail reason=sha" not in line:
        raise Fail(line)
    unchanged(d, slot_b_ok=False)     # B was erased and rewritten; whatever it holds is not trusted


def sc_bad_image(d):
    ready(d, "A", 1)
    line, _ = d.upload("app_b_v2", flip=100_000)
    if "fail reason=image" not in line:
        raise Fail(line)
    unchanged(d, slot_b_ok=False)


def sc_truncated(d):
    ready(d, "A", 1)
    line, _ = d.upload("app_b_v2", truncate=100 * 1024)
    if "fail reason=timeout stage=data" not in line:
        raise Fail(line)
    unchanged(d, slot_b_ok=False)


def sc_oversize(d):
    ready(d, "A", 1)
    line, _ = d.upload("app_b_v2", length=SLOT_SIZE + 1)
    if "fail reason=size" not in line:
        raise Fail(line)
    unchanged(d, slot_b_ok=True)      # refused before any erase: B still holds app_b


def sc_chunk_retry(d):
    ready(d, "A", 1)
    line, _ = d.upload("app_b_v2", trial=False, corrupt_chunks=(3, 10, 40))
    if " ok " not in line or "retries=3" not in line or "trial=no" not in line:
        raise Fail(line)
    unchanged(d, slot_b_ok=True)      # B now holds a good v2, but no trial was started


def sc_big(d):
    """CrossPoint-sized image: erase/transfer/verify times, trial-boot SHA time,
    then back down to small images, leaving the big image's tail in slot B."""
    ready(d, "A", 1)
    line = update(d, "app_b_big", "B", 4, seq_trial=2)
    if not any(re.search(r"TESTAPP app=B ver=4 big=5000000 .*state=VALID", ln) for ln in d.lines):
        raise Fail("big image did not report big=5000000")
    print(f"      big upload: {line}")
    update(d, "app_a_v3", "A", 3, seq_trial=4)
    update(d, "app_b_v2", "B", 2, seq_trial=6)
    d.send("v")
    d.expect(r"TESTAPP verify slot=A ESP_OK")
    d.expect(r"TESTAPP verify slot=B ESP_OK")


def sc_repeat_20(d):
    ready(d, "A", 1)
    plan = [("app_b_v2", "B", 2), ("app_a_v3", "A", 3), ("app_b", "B", 1), ("app_a", "A", 1)]
    seq = 2
    for i in range(20):
        image, to, ver = plan[i % 4]
        update(d, image, to, ver, seq_trial=seq)
        seq += 2
        print(f"      update {i + 1}/20 -> {to} v{ver} ok", flush=True)


SCENARIOS = {
    "guard": sc_guard,
    "round_trip": sc_round_trip,
    "bad_sha": sc_bad_sha,
    "bad_image": sc_bad_image,
    "truncated": sc_truncated,
    "oversize": sc_oversize,
    "chunk_retry": sc_chunk_retry,
    "big": sc_big,
    "repeat_20": sc_repeat_20,
}


def run(name):
    d = Dev(name)
    t = time.monotonic()
    try:
        d.flash()
        d.open()
        SCENARIOS[name](d)
        ok, why = True, ""
    except Fail as e:
        ok, why = False, str(e)
    finally:
        d.close()
    print(f"{'PASS' if ok else 'FAIL'}  {name}  ({time.monotonic() - t:.0f} s){'  ' + why if why else ''}",
          flush=True)
    return ok


if __name__ == "__main__":
    names = sys.argv[1:] or list(SCENARIOS)
    bad = [n for n in names if n not in SCENARIOS]
    if bad:
        sys.exit(f"unknown scenario(s) {bad}; have {list(SCENARIOS)}")
    results = [run(n) for n in names]
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
