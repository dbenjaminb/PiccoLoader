#!/usr/bin/env python3
"""Loader scenarios in QEMU (phase 0) or on the N16R8 dev board (phase 1).

Each scenario builds a 16 MB image (tools/mkstate.py + tools/mkflash.sh), boots
it in QEMU, optionally sends serial keys, and checks the serial output for
regexes in order. Logs go to docs/logs/phase0/<name>.log.

usage: tools/phase0.py [scenario ...]        (default: all)
       BL=idf tools/phase0.py ...            (stock IDF bootloader instead of Boox's)
       TARGET=board tools/phase0.py ...      (dev board's CH343, found by USB id or given
                                              as PORT=...; Linux or macOS. Flashes only
                                              loader, state, A and B; the board must
                                              already have Boox's boot area. Run with
                                              the IDF python, which has pyserial.)
Logs: docs/logs/phase0/ (QEMU) or docs/logs/phase1/ (board).
Needs out/loader.bin and out/app_*.bin (loader/build.sh, tools/build-testapps.sh).
"""
import os
import re
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
TARGET = os.environ.get("TARGET", "qemu")
LOGS = os.path.join(ROOT, "docs", "logs", "phase0" if TARGET == "qemu" else "phase1")
PORT = os.environ.get("PORT")                # default: the one CH343 that is plugged in
CH343 = (0x1A86, 0x55D3)                     # the dev board's USB-UART; the Picco is 303a:1001
ESPTOOL = os.environ.get("ESPTOOL", os.path.expanduser("~/.venvs/esptool/bin/esptool"))
if not os.path.exists(ESPTOOL):
    ESPTOOL = "esptool"                      # esptool v5 on PATH (e.g. on macOS)
BOARD_ONLY = {"deep_sleep", "reboots_50"}   # QEMU: no deep-sleep wake; 50 reboots too slow
IDF = os.environ.get("IDF_PATH", os.path.expanduser("~/esp/esp-idf-v5.5.5"))


def sh(cmd):
    subprocess.run(cmd, shell=True, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)


def corrupt(src, dst, offset):
    d = bytearray(open(src, "rb").read())
    d[offset] ^= 0xFF
    open(dst, "wb").write(d)


def make_images():
    a, b = f"{OUT}/app_a.bin", f"{OUT}/app_b.bin"
    corrupt(b, f"{OUT}/app_b_badhdr.bin", 0)                        # magic byte: quick check fails
    corrupt(b, f"{OUT}/app_b_badsha.bin", os.path.getsize(b) // 2)  # body: only SHA-256 notices
    corrupt(a, f"{OUT}/app_a_badsha.bin", os.path.getsize(a) // 2)
    return a, b


# name: (mkstate args, mkflash args, steps)
# steps: ("expect", regex) waits for it; ("send", keys) types keys.
A, B = "--img-a out/app_a.bin", "--img-b out/app_b.bin"
SCENARIOS = {
    "valid_a": (f"--active A {A} {B}", "", [
        ("expect", r"pldr: record seq=1 .*active=A state=VALID"),
        ("expect", r"TESTAPP app=A .*slot=A .*state=VALID"),
    ]),
    "valid_b": (f"--active B {A} {B}", "", [
        ("expect", r"pldr: booting copy B at 0x820000"),
        ("expect", r"TESTAPP app=B .*slot=B .*state=VALID .*active=B"),
    ]),
    "valid_b_bad_header": (f"--active B {A} {B}", "--b out/app_b_badhdr.bin", [
        ("expect", r"slot B: quick check failed"),
        ("expect", r"falling back to copy A"),
        ("expect", r"slot A: SHA-256 ok"),
        ("expect", r"wrote record seq=2 active=A state=VALID to sector 1: ok"),
        ("expect", r"TESTAPP app=A .*slot=A .*state=VALID seq=2 active=A"),
        # Next boot: the fallback stuck, no second SHA run.
        ("send", "r"),
        ("expect", r"pldr: record seq=2 sector=1 active=A state=VALID"),
        ("expect", r"TESTAPP app=A .*seq=2"),
    ]),
    "trial_b_ok": (f"--active B --state trial {A} {B}", "", [
        ("expect", r"active=B state=TRIAL fallback=A tries=0/3"),
        ("expect", r"slot B: SHA-256 ok"),
        ("expect", r"TESTAPP app=B .*state=TRIAL .*tries_used=1/3"),
        ("expect", r"TESTAPP confirmed slot=B"),
        ("send", "r"),
        ("expect", r"pldr: record seq=2 sector=1 active=B state=VALID"),
        ("expect", r"TESTAPP app=B .*state=VALID seq=2"),
    ]),
    "trial_b_bad_sha": (f"--active B --state trial {A} {B}", "--b out/app_b_badsha.bin", [
        ("expect", r"active=B state=TRIAL"),
        ("expect", r"slot B: image does not verify"),
        ("expect", r"falling back to copy A"),
        ("expect", r"TESTAPP app=A .*state=VALID seq=2 active=A"),
    ]),
    "trial_b_crash_rollback": (f"--active B --state trial {A} --img-b out/app_b_crash.bin",
                               "--b out/app_b_crash.bin", [
        ("expect", r"tries=0/3"), ("expect", r"crashing before confirm"),
        ("expect", r"tries=1/3"), ("expect", r"crashing before confirm"),
        ("expect", r"tries=2/3"), ("expect", r"crashing before confirm"),
        ("expect", r"tries=3/3"),
        ("expect", r"trial of B used all 3 tries, rolling back to A"),
        ("expect", r"TESTAPP app=A .*state=VALID seq=2 active=A"),
    ]),
    "trial_b_rollback_bad_a": (f"--active B --state trial {A} --img-b out/app_b_crash.bin",
                               "--a out/app_a_badsha.bin --b out/app_b_crash.bin", [
        # Rollback checks the fallback in full: a damaged A is not booted or made VALID.
        ("expect", r"tries=2/3"), ("expect", r"crashing before confirm"),
        ("expect", r"trial of B used all 3 tries, rolling back to A"),
        ("expect", r"falling back to copy A"),
        ("expect", r"slot A: image does not verify"),
        ("expect", r"nothing to boot: fallback copy does not verify either"),
    ]),
    "trial_b_wrong_image": (f"--active B --state trial {A} --img-b out/app_b_crash.bin", "", [
        # Record names app_b_crash's hash, slot holds app_b: not the image that was meant.
        ("expect", r"slot B: image is not the one the record names"),
        ("expect", r"TESTAPP app=A .*active=A"),
    ]),
    # max_tries outside 1..32 (CRC still good): the record is rejected, as if there were none.
    "max_tries_0": (f"--active B --state trial --max-tries 0 {A} {B}", "", [
        ("expect", r"no valid boot-state record"),
        ("expect", r"booting copy A"),
        ("expect", r"TESTAPP app=A .*state=none"),
    ]),
    "max_tries_40": (f"--active B --state trial --max-tries 40 {A} {B}", "", [
        ("expect", r"no valid boot-state record"),
        ("expect", r"booting copy A"),
        ("expect", r"TESTAPP app=A .*state=none"),
    ]),
    "no_record": ("--empty", "", [
        ("expect", r"no valid boot-state record"),
        ("expect", r"booting copy A"),
        ("expect", r"TESTAPP app=A .*state=none"),
    ]),
    "no_record_no_a": ("--empty", "--a out/app_b_badhdr.bin", [
        ("expect", r"slot A: quick check failed"),
        ("expect", r"booting copy B"),
        ("expect", r"TESTAPP app=B .*state=none"),
    ]),
    # Phase 1 pass criterion: 50 reboots in a row (esp_restart via the 'r' command).
    "reboots_50": (f"--active A {A} {B}", "",
                   [("expect", r"TESTAPP ready")] + [("send", "r"), ("expect", r"TESTAPP app=A .*slot=A .*state=VALID")] * 50),
    "deep_sleep": (f"--active A {A} {B}", "", [
        ("expect", r"TESTAPP ready"),
        ("send", "s"),
        ("expect", r"rst:0x5 \(DSLEEP\)"),
        ("expect", r"TESTAPP app=A .*rtc=2 reset=DEEPSLEEP"),
    ]),
}


def board_port():
    """The dev board's port: PORT if it is the CH343, else the only CH343 plugged in.
    Checked by USB vendor/product id through pyserial (udev on Linux, IOKit on macOS),
    so the Picco (303a:1001), which can get the same name, is never flashed."""
    from serial.tools import list_ports
    ch343 = [p for p in list_ports.comports() if (p.vid, p.pid) == CH343]
    if PORT:
        want = os.path.realpath(PORT)
        for p in ch343:
            # macOS lists /dev/cu.*; accept the matching /dev/tty.* name too.
            if want in (os.path.realpath(p.device), os.path.realpath(p.device.replace("/dev/cu.", "/dev/tty.", 1))):
                return PORT
        sys.exit(f"{PORT} is not the dev board's CH343 (1a86:55d3); refusing to flash")
    if len(ch343) != 1:
        sys.exit(f"found {len(ch343)} CH343 ports ({', '.join(p.device for p in ch343) or 'none'}); set PORT=...")
    return ch343[0].device


class Board:
    """Dev board over the CH343 USB-UART: flash parts, reset, read/write serial."""

    def __init__(self, flash_args):
        import serial
        port = board_port()
        parts = {"a": "out/app_a.bin", "b": "out/app_b.bin"}
        args = flash_args.split()
        for i in range(0, len(args), 2):
            parts[args[i].lstrip("-")] = args[i + 1]
        sh(f"{ESPTOOL} -p {port} -b 921600 --after no-reset write-flash --flash-mode keep "
           f"--flash-freq keep --flash-size keep 0xE0000 out/loader.bin 0xF0000 out/state.bin "
           f"0x100000 {parts['a']} 0x820000 {parts['b']}")
        self.s = serial.Serial(port, 115200, timeout=0.1)
        self.s.dtr = False; self.s.rts = True; time.sleep(0.1); self.s.rts = False

    def read(self):
        return self.s.read(4096)

    def write(self, b):
        self.s.write(b)

    def close(self):
        self.s.close()


class Qemu:
    def __init__(self, flash_args):
        bl = "--idf-bootloader" if os.environ.get("BL") == "idf" else ""
        sh(f"tools/mkflash.sh {bl} {flash_args} -o out/phase0.bin")
        work = f"{OUT}/qemu"
        os.makedirs(work, exist_ok=True)
        sh(f"cp out/phase0.bin {work}/phase0-run.bin")
        if not os.path.exists(f"{work}/efuse.bin"):
            sh("tools/qemu-run.sh out/phase0.bin 1 >/dev/null 2>&1 || true")
        self.p = subprocess.Popen(
            ["bash", "-c", f". {IDF}/export.sh >/dev/null 2>&1; exec qemu-system-xtensa -M esp32s3 -m 32M "
             f"-nographic -serial mon:stdio -drive file={work}/phase0-run.bin,if=mtd,format=raw "
             f"-drive file={work}/efuse.bin,if=none,format=raw,id=efuse "
             f"-global driver=nvram.esp32s3.efuse,property=drive,value=efuse"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def read(self):
        return self.p.stdout.read1(4096)

    def write(self, b):
        self.p.stdin.write(b); self.p.stdin.flush()

    def close(self):
        self.p.kill(); self.p.wait()


def run(name, timeout=240):
    state_args, flash_args, steps = SCENARIOS[name]
    if TARGET == "qemu" and name in BOARD_ONLY:
        print(f"SKIP  {name}  (board only)")
        return True
    sh(f"python3 tools/mkstate.py {state_args} -o out/state.bin")
    dev = Board(flash_args) if TARGET == "board" else Qemu(flash_args)
    buf = []
    lock = threading.Lock()
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                chunk = dev.read()
            except Exception:
                break
            if chunk:
                with lock:
                    buf.append(chunk.decode(errors="replace"))
            elif TARGET == "qemu":
                break
    threading.Thread(target=reader, daemon=True).start()

    pos, ok, failed_step = 0, True, None
    deadline = time.time() + timeout
    for kind, arg in steps:
        if kind == "send":
            # Send only once the current boot takes commands: after a power-on
            # the app drops input received in its first 1.5 s (phase 5's junk
            # bytes), and QEMU starts count as power-ons.
            while True:
                with lock:
                    text = "".join(buf)
                if text.rfind("TESTAPP ready") > text.rfind("TESTAPP app="):
                    break
                if time.time() > deadline:
                    ok, failed_step = False, "TESTAPP ready (before sending %r)" % arg
                    break
                time.sleep(0.1)
            if not ok:
                break
            time.sleep(0.3)
            dev.write(arg.encode())
            continue
        rx = re.compile(arg)
        while True:
            with lock:
                text = "".join(buf)
            m = rx.search(text, pos)
            if m:
                pos = m.end()
                break
            if time.time() > deadline:
                ok, failed_step = False, arg
                break
            time.sleep(0.1)
        if not ok:
            break
    stop.set(); time.sleep(0.2); dev.close()
    os.makedirs(LOGS, exist_ok=True)
    with lock:
        log = "".join(buf)
    open(f"{LOGS}/{name}.log", "w").write(log)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  (waiting for: {failed_step})"))
    return ok


def main():
    make_images()
    names = sys.argv[1:] or list(SCENARIOS)
    results = [run(n) for n in names]
    print(f"{sum(results)}/{len(results)} passed; logs in {os.path.relpath(LOGS, ROOT)}/")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
