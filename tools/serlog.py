#!/usr/bin/env python3
"""Reset the dev board via RTS (CH343 auto-reset), optionally send keys, print serial output.
usage: serlog.py [-p PORT] [-t SECONDS] [--no-reset] [--send KEYS] [--send-after SECONDS]"""
import argparse, serial, sys, time
a = argparse.ArgumentParser()
a.add_argument('-p', default='/dev/ttyACM0'); a.add_argument('-t', type=float, default=5)
a.add_argument('--no-reset', action='store_true'); a.add_argument('--send', default='')
a.add_argument('--send-after', type=float, default=2)
o = a.parse_args()
s = serial.Serial(o.p, 115200, timeout=0.1)
if not o.no_reset:
    s.dtr = False; s.rts = True; time.sleep(0.1); s.rts = False
t0 = time.time(); sent = not o.send
while time.time() - t0 < o.t:
    b = s.read(4096)
    if b: sys.stdout.write(b.decode(errors='replace')); sys.stdout.flush()
    if not sent and time.time() - t0 > o.send_after:
        s.write(o.send.encode()); sent = True
