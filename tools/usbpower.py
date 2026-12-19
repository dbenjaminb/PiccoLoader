#!/usr/bin/env python3
"""Switch this Pi 4's USB port power quickly (phase 5 power cuts).

Sends the hub class request SET/CLEAR_FEATURE(PORT_POWER) straight to the hubs
through usbdevfs, as uhubctl does, but in about a millisecond instead of uhubctl's
200-450 ms (it scans every hub first). The Pi 4's four ports are ganged: the
VIA USB 2 hub (1-1, 2109:3431) and the USB 3 root hub (bus 2) are switched together.
Needs write access to /dev/bus/usb (tools/setup-usb-power.sh).

usage: tools/usbpower.py off|on|cycle [SECONDS]
"""
import fcntl
import glob
import os
import struct
import sys
import time

USBDEVFS_CONTROL = 0xC0185500          # _IOWR('U', 0, struct usbdevfs_ctrltransfer), 64-bit
SET_FEATURE, CLEAR_FEATURE, PORT_POWER = 3, 1, 8
RT_PORT = 0x23                          # host-to-device, class, other (port)
PORTS = (1, 2, 3, 4)


def _sysfs_attr(dev, name):
    with open(os.path.join(dev, name)) as f:
        return f.read().strip()


def hubs():
    """usbdevfs paths of the two Pi 4 hubs that carry the board's port power."""
    found = []
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        base = os.path.basename(dev)
        try:
            vid, pid = _sysfs_attr(dev, "idVendor"), _sysfs_attr(dev, "idProduct")
            bus, num = int(_sysfs_attr(dev, "busnum")), int(_sysfs_attr(dev, "devnum"))
        except OSError:
            continue
        if (base == "1-1" and (vid, pid) == ("2109", "3431")) or (base == "usb2" and vid == "1d6b"):
            found.append(f"/dev/bus/usb/{bus:03d}/{num:03d}")
    if len(found) != 2:
        sys.exit(f"expected the Pi 4's VIA hub 1-1 and root hub usb2, found {found}")
    return found


class Power:
    def __init__(self):
        self.fds = [os.open(p, os.O_RDWR) for p in hubs()]

    def _req(self, req):
        for fd in self.fds:
            for port in PORTS:
                ctl = struct.pack("<BBHHHIQ", RT_PORT, req, PORT_POWER, port, 0, 1000, 0)
                fcntl.ioctl(fd, USBDEVFS_CONTROL, bytearray(ctl))

    def off(self):
        self._req(CLEAR_FEATURE)

    def on(self):
        self._req(SET_FEATURE)

    def close(self):
        for fd in self.fds:
            os.close(fd)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    p = Power()
    t0 = time.monotonic()
    if cmd == "off":
        p.off()
    elif cmd == "on":
        p.on()
    elif cmd == "cycle":
        p.off()
        time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 1.5)
        p.on()
    else:
        sys.exit(__doc__)
    print(f"{cmd} done in {(time.monotonic() - t0) * 1000:.1f} ms")
