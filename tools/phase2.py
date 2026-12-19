#!/usr/bin/env python3
"""Phase 2 (plan §9): deep-sleep cycles on the dev board.

Resets the board, waits for the test app, sends 'L' (sleep 5 s, wake, repeat;
200 cycles), and timestamps every serial line on the host. Checks:
  - every wake is a deep-sleep wake (rst:0x5) that reaches the app,
  - the app's RTC counter goes up by exactly one per wake (RTC data survives),
  - no other resets (panic, watchdog, brownout) happen.
Reports wake-to-app_main timing: the app's own t_app_main_ms, and host time from
the ROM's "rst:" line to the app's TESTAPP line.

Flash the configuration first (it only runs what is on the board).
usage: phase2.py LABEL [--stop-after N] [--port /dev/ttyACM0]
       (run with the IDF python, which has pyserial)
Log: docs/logs/phase2/LABEL.log (each line prefixed with host time in ms).
"""
import argparse
import os
import re
import statistics
import subprocess
import sys
import time

import serial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "docs", "logs", "phase2")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--stop-after", type=int, default=0, help="send a key after N wakes to end early")
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--timeout", type=float, default=200 * 7 + 120)
    a = ap.parse_args()

    props = subprocess.run(["udevadm", "info", "-q", "property", "-n", a.port],
                           capture_output=True, text=True).stdout
    if "ID_VENDOR_ID=1a86" not in props:
        sys.exit(f"{a.port} is not the dev board's CH343")

    os.makedirs(LOGS, exist_ok=True)
    log = open(os.path.join(LOGS, a.label + ".log"), "w")
    s = serial.Serial(a.port, 115200, timeout=0.05)
    s.dtr = False; s.rts = True; time.sleep(0.1); s.rts = False
    t0 = time.monotonic()

    buf = b""
    lines = []                     # (host_ms, text)
    sent_l = sent_stop = False
    wakes = 0
    end = None
    while time.monotonic() - t0 < a.timeout:
        buf += s.read(4096)
        while b"\n" in buf:
            raw, buf = buf.split(b"\n", 1)
            ms = (time.monotonic() - t0) * 1000
            text = raw.decode(errors="replace").rstrip("\r")
            lines.append((ms, text))
            log.write(f"{ms:10.1f} {text}\n"); log.flush()
            if "TESTAPP ready" in text and not sent_l:
                time.sleep(0.2); s.write(b"L"); sent_l = True
            if "TESTAPP app=" in text and "reset=DEEPSLEEP" in text:
                wakes += 1
                if wakes % 20 == 0:
                    print(f"  {wakes} wakes", flush=True)
                if a.stop_after and wakes >= a.stop_after and not sent_stop:
                    s.write(b"q"); sent_stop = True   # any key ends the loop
            if "sleep loop done" in text or "sleep loop stopped" in text:
                end = text
        if end:
            break
    s.close()

    # Pair each "rst:" line with the next TESTAPP line.
    resets, timing_host, timing_dev, rtcs, bad = [], [], [], [], []
    pending = None
    for ms, text in lines:
        m = re.match(r"rst:0x([0-9a-f]+) \((\w+)\)", text)
        if m:
            resets.append(m.group(2))
            pending = (ms, m.group(2))
        m = re.search(r"TESTAPP app=(\S+) .*slot=(\S+) .*rtc=(\d+) reset=(\S+).*t_app_main_ms=(\d+)", text)
        if m and pending:
            if m.group(4) == "DEEPSLEEP":
                timing_host.append(ms - pending[0])
                timing_dev.append(int(m.group(5)))
                rtcs.append(int(m.group(3)))
            pending = None
        if re.search(r"Guru Meditation|abort\(\)|Brownout|WDT", text):
            bad.append(text)

    others = [r for r in resets if r not in ("POWERON", "DSLEEP")]
    rtc_ok = rtcs == list(range(2, 2 + len(rtcs)))
    slots = {m.group(1) for _, t in lines for m in [re.search(r"TESTAPP app=\S+ .*slot=(\S+)", t)] if m}

    def stats(v):
        return (f"min {min(v):.0f}  median {statistics.median(v):.0f}  max {max(v):.0f} ms"
                if v else "n/a")
    print(f"label            : {a.label}")
    print(f"wakes            : {len(rtcs)} (deep-sleep resets seen: {resets.count('DSLEEP')})")
    print(f"end              : {end or 'TIMEOUT'}")
    print(f"RTC counter      : {'ok, 2..%d' % (rtcs[-1]) if rtc_ok and rtcs else 'BROKEN: ' + str(rtcs[:10])}")
    print(f"other resets     : {others or 'none'}")
    print(f"crash lines      : {len(bad)}")
    print(f"running slot     : {', '.join(sorted(slots))}")
    print(f"app_main (device): {stats(timing_dev)}")
    print(f"rst->TESTAPP host: {stats(timing_host)}")
    ok = end is not None and rtc_ok and not others and not bad and len(rtcs) == resets.count("DSLEEP")
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
