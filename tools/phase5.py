#!/usr/bin/env python3
"""Phase 5 (plan §9): power cuts during erase, write, verify, record write and
trial boot, on the dev board.

The Pi cuts the board's power itself (tools/usbpower.py: the Pi 4's ganged USB
port power, switched in ~1 ms). Each cut point is timed from a line the test app
prints just before the risky step ("TESTAPP mark ..."), plus a random delay, or,
for the "_erased"/"_half" points, lands where the app has stopped on request in
the middle of a record write (sector erased; record half written).

After every cut the power comes back after OFF_S seconds and the script checks:
  1. the board came back by itself on a power-on reset (reset=POWERON),
  2. it runs a copy the record names, and the record is VALID and one of the
     outcomes allowed for that point (below),
  3. a restart gives the same record and copy (the loader's own log),
  4. the running copy verifies (esp_image_verify),
  5. an update still works afterwards: a full upload (erase/write points) or a
     trial of the other copy (the rest), which must boot and confirm.
The first boot after the cut is not logged: the USB-UART is unpowered too, and
the board has already booted by the time it is back on USB.

Allowed outcomes (active copy, record seq) after the cut:
  erase, write                        A seq 1   (the old record; B is not trusted)
  write_late                          A seq 1 while still transferring; past the end
                                      as for verify/record below
  verify, record, trial_boot...       A seq 1 if the TRIAL record was not complete,
                                      else B seq 3 (the trial booted and confirmed)
  record_erased, record_half          A seq 1   exactly
  trial_boot, confirm, confirm_*      B seq 3   (the trial is retried and confirmed)
  record_tight, confirm_tight         as record / confirm, with cuts aimed at 0-20 ms

Setups (flashed once per point, then only the boot state before each cut):
  erase, write: dev loader, A = app_a, B = app_b; record VALID A seq 1
  the rest:     dev loader, A = app_a, B = app_b_big (5.25 MB, so verify and the
                loader's trial SHA-256 take long enough to cut into)

usage: tools/phase5.py [-n N] [point ...]   (default: all points; N cuts each,
       default 20, 10 for write_late, 5 for the _erased/_half points). Run with the IDF python.
Logs: docs/logs/phase5/<point>.log, one summary line per cut in summary.txt.
"""
import argparse
import glob
import hashlib
import os
import random
import re
import struct
import subprocess
import sys
import threading
import time
import zlib

import serial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4 as p4                      # noqa: E402
from phase4 import Fail                  # noqa: E402
from usbpower import Power               # noqa: E402

ROOT = p4.ROOT
LOGS = p4.LOGS = os.path.join(ROOT, "docs", "logs", "phase5")
BOARD_SERIAL = "5D62316264"              # the dev board's CH343
OFF_S = 1.0                              # power-off time per cut
POWER = None
SETUP_DONE = set()                       # setups flashed in this run (B image is the slow part)

POINTS = {
    #  name            setup  default n
    "erase":          ("small", 20),
    "write":          ("small", 20),
    "write_late":     ("small", 10),
    "verify":         ("big", 20),
    "record":         ("big", 20),
    "record_erased":  ("big", 5),
    "record_half":    ("big", 5),
    "trial_boot":     ("big", 20),
    "confirm":        ("big", 20),
    "confirm_erased": ("big", 5),
    "confirm_half":   ("big", 5),
    "record_tight":   ("big", 20),
    "confirm_tight":  ("big", 20),
}
B_IMAGE = {"small": "app_b", "big": "app_b_big"}


def board_usb():
    """(sysfs dir, devnum) of the dev board's CH343, or (None, None)."""
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        try:
            with open(dev + "/idVendor") as f:
                if f.read().strip() != "1a86":
                    continue
            with open(dev + "/serial") as f:
                if f.read().strip() != BOARD_SERIAL:
                    continue
            with open(dev + "/devnum") as f:
                return dev, f.read().strip()
        except OSError:
            continue
    return None, None


def board_tty(dev):
    ttys = glob.glob(dev + "/*/tty/tty*")
    return "/dev/" + os.path.basename(ttys[0]) if ttys else None


class Dev(p4.Dev):
    def __init__(self, name):
        super().__init__(name)
        self.cut = threading.Event()
        self.cut_t = None
        self.mark_t = None
        self.mark_pos = 0

    # Faster reads than phase 4's: return as soon as a byte is there, so the
    # cut is timed from when a marker line really arrived.
    def _fill(self):
        if self.s is None:
            time.sleep(0.01)
            return False
        try:
            d = self.s.read(max(1, self.s.in_waiting))
        except (serial.SerialException, OSError):
            time.sleep(0.01)
            return False
        self.raw += d
        return bool(d)

    def open(self, reset=True):
        s = serial.Serial()
        s.port, s.baudrate, s.timeout, s.write_timeout = p4.PORT, p4.CONSOLE_BAUD, 0.05, 2
        s.open()                              # DTR and RTS both asserted: no reset
        if reset:
            s.dtr = False; s.rts = True; time.sleep(0.1); s.rts = False
        self.s = s
        self.raw = b""
        self.pos = len(self.lines)

    def drop_serial(self):
        """Close the port without waiting on a dead device."""
        s, self.s = self.s, None
        if s is not None:
            threading.Thread(target=s.close, daemon=True).start()

    def esptool(self, args):
        self.drop_serial()
        subprocess.run(f"{p4.ESPTOOL} -p {p4.PORT} -b 921600 --after no-reset write-flash --flash-mode keep "
                       f"--flash-freq keep --flash-size keep {args}", shell=True, check=True, cwd=ROOT,
                       stdout=subprocess.DEVNULL)

    def flash_setup(self, b):
        self.mkstate(b)
        self.esptool(f"0xE0000 out/loader.bin 0xF0000 out/state5.bin 0x100000 out/app_a.bin 0x820000 out/{b}.bin")
        self.note(f"flashed dev loader, VALID A seq 1, A=app_a, B={b}")

    def flash_state(self, b):
        self.mkstate(b)
        self.esptool("0xF0000 out/state5.bin")
        self.note("flashed state: VALID A seq 1")

    def mkstate(self, b):
        subprocess.run(f"python3 tools/mkstate.py --active A --img-a out/app_a.bin --img-b out/{b}.bin "
                       f"-o out/state5.bin", shell=True, check=True, cwd=ROOT, stdout=subprocess.DEVNULL)

    # -- cuts -------------------------------------------------------------------
    def at_mark(self, pattern, timeout=30):
        m = self.expect(r"TESTAPP mark " + pattern if not pattern.startswith("TESTAPP") else pattern, timeout)
        self.mark_t = time.monotonic()
        self.mark_pos = self.pos
        return m

    def cut_after(self, delay):
        self.cut.clear()

        def fire():
            POWER.off()
            self.cut_t = time.monotonic()
            self.cut.set()
        threading.Timer(delay, fire).start()

    def wait_cut(self, timeout=30):
        """Keep reading (to see how far the board got) until the cut fires."""
        end = time.monotonic() + timeout
        while not self.cut.is_set():
            if time.monotonic() > end:
                raise Fail("cut timer did not fire")
            self._fill()
            try:
                self._take_lines()            # log lines as they arrive
            except Fail:
                pass
        time.sleep(0.05)
        try:
            self._take_lines()
        except Fail:
            pass

    def seen(self, pattern):
        rx = re.compile(pattern)
        return any(rx.search(ln) for ln in self.lines[self.mark_pos - 1:])

    def restore(self):
        """Power back on after OFF_S; wait for the board to come back on USB."""
        _, old = board_usb()
        time.sleep(max(0.0, OFF_S - (time.monotonic() - self.cut_t)))
        POWER.on()
        self.drop_serial()
        t_on = time.monotonic()
        while True:
            dev, num = board_usb()
            tty = board_tty(dev) if dev else None
            if dev and num != old and tty and os.access(tty, os.R_OK | os.W_OK):
                break
            if time.monotonic() - t_on > 15:
                raise Fail("board did not come back on USB after the power cut")
            time.sleep(0.05)
        p4.PORT = tty
        self.note(f"power back on; board on USB as {tty} (devnum {old} -> {num}) "
                  f"after {(time.monotonic() - t_on) * 1000:.0f} ms")
        time.sleep(0.2)
        self.open(reset=False)

    def status(self, timeout=15):
        """Ask for the status line until it comes (the board may still be booting)."""
        rx = re.compile(r"TESTAPP app=(\w) ver=(\d+) .*slot=(\w+) .*reset=(\w+) .*state=(\w+)"
                        r"(?: seq=(\d+) active=(\w+))?(?:.* tries_used=(\d+))?")
        # Let the board finish booting first, sending nothing: a new copy on its
        # trial boot prints its status line *before* it confirms, and a key sent
        # then would land in its 300 ms confirm window. The app prints "ready"
        # once it takes commands (>= 1.5 s after a power-on); if that came before
        # the port was open, the wait just runs out.
        try:
            self.expect(r"TESTAPP ready", timeout=3)
        except Fail as e:
            if "timeout" not in str(e):
                raise
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.send("i")
            try:
                m = self.expect(rx.pattern, timeout=1.5)
            except Fail as e:
                if "timeout" not in str(e):
                    raise
                continue
            app, ver, slot, reset, state, seq, active, tries = m.groups()
            return dict(app=app, ver=int(ver), slot=slot, reset=reset, state=state,
                        seq=int(seq) if seq else None, active=active, tries=tries)
        raise Fail("no status line after the power cut")


# ---- the actions that get cut ---------------------------------------------------
def start_upload(d, image, length=None):
    data = open(os.path.join(p4.OUT, image + ".bin"), "rb").read()
    n = len(data) if length is None else length
    d.send("u")
    d.expect(r"TESTAPP upload ready target=B")
    time.sleep(0.05)
    d.baud(p4.UP_BAUD)
    d.s.write(b"PUP1" + struct.pack("<II", n, 1) + hashlib.sha256(data).digest())
    return data


def cut_erase(d):
    start_upload(d, "app_b_big")              # header only: 81 blocks to erase, ~1.7 s
    d.at_mark("erase")
    delay = random.uniform(0.0, 1.6)
    d.cut_after(delay)
    d.wait_cut()
    return delay, "after erase" if d.seen(r"TESTAPP upload go") else "erase"


def cut_write(d, lo=0.05, hi=2.3):
    """The transfer of app_b_v2 takes ~4.6 s: 'write' cuts in its first half,
    'write_late' in its second half and just past its end (read-back, verify,
    TRIAL record)."""
    data = start_upload(d, "app_b_v2")
    d.expect(r"TESTAPP upload go", timeout=30)
    d.mark_t, d.mark_pos = time.monotonic(), d.pos
    delay = random.uniform(lo, hi)
    d.cut_after(delay)
    sent = 0
    try:
        while sent < len(data) and not d.cut.is_set():
            chunk = data[sent:sent + p4.CHUNK]
            d.s.write(struct.pack("<II", sent, len(chunk)) + chunk + struct.pack("<I", zlib.crc32(chunk)))
            end = time.monotonic() + 2
            while not d.raw and not d.cut.is_set() and time.monotonic() < end:
                d._fill()
            if not d.raw:
                break
            b, d.raw = d.raw[:1], d.raw[1:]
            if b == b"K":
                sent += len(chunk)
            elif b != b"R":
                raise Fail(f"upload refused chunk at 0x{sent:x}: {b!r}")
    except (serial.SerialException, OSError):
        pass
    d.wait_cut()
    if sent < len(data):
        return delay, f"write ({sent * 100 // len(data)}% sent)"
    return delay, trial_landed(d)             # past the transfer: read-back/verify, record, trial


def trial_landed(d):
    if d.seen(r"TESTAPP confirmed"):
        return "after confirm"
    if d.seen(r"TESTAPP mark record seq=3"):
        return "confirm record"
    if d.seen(r"TESTAPP app=B"):
        return "B started"
    if d.seen(r"pldr: slot B: SHA-256 ok"):
        return "loader, after SHA"
    if d.seen(r"pldr: record seq=2"):
        return "loader SHA-256"
    if d.seen(r"trial of slot=B started"):
        return "restart/loader"
    if d.seen(r"testapp: write record seq=2 .*ESP_OK"):
        return "after record"
    if d.seen(r"TESTAPP mark record seq=2"):
        return "record write"
    return "verify"


def cut_verify(d):
    d.send("t")
    d.at_mark("verify slot=B")
    delay = random.uniform(0.0, 0.6)          # esp_image_verify of 5.25 MB: ~0.5 s
    d.cut_after(delay)
    d.wait_cut()
    return delay, trial_landed(d)


def cut_record(d, hi=0.06):
    d.send("t")
    d.at_mark(r"record seq=2 state=TRIAL", timeout=10)
    delay = random.uniform(0.0, hi)           # sector erase + 96 bytes: ~17 ms seen from the host
    d.cut_after(delay)
    d.wait_cut()
    return delay, trial_landed(d)


def cut_record_paused(at):
    def run(d):
        d.send("P")
        time.sleep(0.05)
        d.send("1" if at == "record_erased" else "2")
        d.expect(r"TESTAPP pause=[12]")
        d.send("t")
        d.at_mark(rf"TESTAPP paused at={at}", timeout=10)
        d.cut_after(0.0)
        d.wait_cut()
        return 0.0, at
    return run


def cut_trial_boot(d):
    d.send("t")
    d.at_mark(r"TESTAPP trial of slot=B started", timeout=10)
    delay = random.uniform(0.0, 1.2)          # restart, loader SHA-256 ~0.4 s, app_main ~0.7 s, confirm ~1.05 s
    d.cut_after(delay)
    d.wait_cut()
    return delay, trial_landed(d)


def cut_confirm(d, hi=0.06):
    d.send("t")
    d.at_mark(r"record seq=3 state=VALID", timeout=15)
    delay = random.uniform(0.0, hi)
    d.cut_after(delay)
    d.wait_cut()
    return delay, trial_landed(d)


def cut_confirm_paused(at):
    def run(d):
        d.send("t")
        d.expect(r"TESTAPP confirm pending", timeout=15)
        d.s.write(b"P1" if at == "record_erased" else b"P2")
        d.expect(r"TESTAPP pause=[12]")
        d.at_mark(rf"TESTAPP paused at={at}", timeout=5)
        d.cut_after(0.0)
        d.wait_cut()
        return 0.0, "confirm " + at
    return run


ACTIONS = {
    "erase": cut_erase,
    "write": cut_write,
    "write_late": lambda d: cut_write(d, 2.3, 4.7),
    "verify": cut_verify,
    "record": cut_record,
    "record_erased": cut_record_paused("record_erased"),
    "record_half": cut_record_paused("record_half"),
    "trial_boot": cut_trial_boot,
    "confirm": cut_confirm,
    "confirm_erased": cut_confirm_paused("record_erased"),
    "confirm_half": cut_confirm_paused("record_half"),
    # The record write takes ~17 ms, so most 0-60 ms cuts land after it: these aim inside.
    "record_tight": lambda d: cut_record(d, 0.02),
    "confirm_tight": lambda d: cut_confirm(d, 0.02),
}


def allowed(point, landed):
    old, new = ("A", 1), ("B", 3)
    if point in ("erase", "record_erased", "record_half"):
        return {old}
    if point in ("trial_boot", "confirm", "confirm_erased", "confirm_half", "confirm_tight"):
        return {new}
    # write, write_late, verify, record: depends on whether the TRIAL record got written whole
    if landed.startswith("write") or landed == "verify":
        return {old}
    if landed == "record write":
        return {old, new}
    return {new}


# ---- after the cut --------------------------------------------------------------
def check(d, point, landed, setup):
    st = d.status()
    out = f"{st['active']} seq={st['seq']}"
    if st["reset"] != "POWERON":
        raise Fail(f"first status after the cut says reset={st['reset']}: the power was not cut, or it rebooted")
    if st["state"] != "VALID" or st["active"] != st["slot"] or st["app"] != st["slot"]:
        raise Fail(f"not a clean state: {st}")
    if (st["active"], st["seq"]) not in allowed(point, landed):
        raise Fail(f"outcome {out} not allowed for {point}/{landed} (allowed {sorted(allowed(point, landed))})")
    want_ver = 1 if st["slot"] == "A" else (2 if setup == "small" else 4)   # small: B only boots once v2 is in
    if st["ver"] != want_ver:
        raise Fail(f"copy {st['slot']} is ver={st['ver']}, expected {want_ver}")
    # Restart: the loader must read the same record and boot the same copy.
    d.send("r")
    d.expect(rf"pldr: record seq={st['seq']} .*active={st['active']} state=VALID", timeout=20)
    d.expect(rf"TESTAPP app={st['active']} .*reset=SW .*state=VALID seq={st['seq']} active={st['active']}")
    d.expect(r"TESTAPP ready")
    d.send("v")
    d.expect(rf"TESTAPP verify slot={st['active']} ESP_OK", timeout=10)
    if st["active"] == "A":
        d.expect(r"TESTAPP verify slot=B", timeout=10)     # B may be half written: not checked
    return st, out


def recover(d, setup, st):
    """An update must still work after the cut."""
    if setup == "small" and st["active"] == "A":
        line, target = d.upload("app_b_v2")
        if " ok " not in line or target != "B":
            raise Fail(f"recovery upload failed: {line}")
        d.expect(r"TESTAPP app=B ver=2 .*state=TRIAL", timeout=40)
        d.expect(r"TESTAPP confirmed slot=B")
        d.expect(r"TESTAPP ready")
        return "upload B v2 ok"
    other = "B" if st["active"] == "A" else "A"
    d.send("t")
    d.expect(rf"TESTAPP app={other} .*state=TRIAL", timeout=40)
    d.expect(rf"TESTAPP confirmed slot={other}")
    d.expect(r"TESTAPP ready")
    return f"trial of {other} ok"


def run_point(point, n, summary):
    setup, _ = POINTS[point]
    b_img = B_IMAGE[setup]
    d = Dev(point)
    passed = 0
    need_setup = setup not in SETUP_DONE
    try:
        for i in range(1, n + 1):
            t = time.monotonic()
            delay, landed, out, why = None, "?", "?", ""
            try:
                if need_setup:
                    SETUP_DONE.clear()            # only one setup is on the board at a time
                    d.flash_setup(b_img)
                    SETUP_DONE.add(setup)
                    need_setup = False
                else:
                    d.flash_state(b_img)
                d.open(reset=True)
                p4.ready(d, "A", 1, extra=" seq=1")
                d.note(f"=== cut {i}/{n} at {point}")
                delay, landed = ACTIONS[point](d)
                d.note(f"cut {(d.cut_t - d.mark_t) * 1000:.1f} ms after the marker (planned {delay * 1000:.0f}); "
                       f"landed: {landed}")
                d.restore()
                st, out = check(d, point, landed, setup)
                rec = recover(d, setup, st)
                ok = True
                out += f"; {rec}"
            except Fail as e:
                ok, why = False, str(e)
                need_setup = True
                SETUP_DONE.discard(setup)
                POWER.on()
            except Exception as e:           # serial errors etc.: count as a failure, go on
                ok, why = False, f"{type(e).__name__}: {e}"
                need_setup = True
                SETUP_DONE.discard(setup)
                POWER.on()
            passed += ok
            dt = f"{(d.cut_t - d.mark_t) * 1000:6.0f} ms" if d.cut_t and d.mark_t else "     ? ms"
            line = (f"{'PASS' if ok else 'FAIL'}  {point:15s} {i:2d}/{n}  cut {dt} after marker  "
                    f"landed: {landed:22s} after: {out}{'  ' + why if why else ''}  ({time.monotonic() - t:.0f} s)")
            print(line, flush=True)
            summary.write(line + "\n"); summary.flush()
            d.note(line)
            d.cut_t = d.mark_t = None
            d.drop_serial()
    finally:
        d.drop_serial()
        d.log.close()
    return passed


def main():
    global POWER
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, help="cuts per point")
    ap.add_argument("points", nargs="*")
    a = ap.parse_args()
    names = a.points or list(POINTS)
    bad = [p for p in names if p not in POINTS]
    if bad:
        sys.exit(f"unknown point(s) {bad}; have {list(POINTS)}")
    dev, _ = board_usb()
    if not dev or not board_tty(dev):
        sys.exit("dev board (CH343 serial %s) not found on USB" % BOARD_SERIAL)
    p4.PORT = board_tty(dev)
    POWER = Power()
    os.makedirs(LOGS, exist_ok=True)
    total = good = 0
    with open(os.path.join(LOGS, "summary.txt"), "a") as summary:
        summary.write(f"# run {time.strftime('%Y-%m-%d %H:%M:%S')}: {' '.join(sys.argv[1:])}\n")
        try:
            for p in names:
                n = a.n or POINTS[p][1]
                good += run_point(p, n, summary)
                total += n
        finally:
            POWER.on()
        summary.write(f"# {good}/{total} passed\n")
    print(f"{good}/{total} cuts passed")
    sys.exit(0 if good == total else 1)


if __name__ == "__main__":
    main()
