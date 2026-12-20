"""Phase 6a: flash dev loader + state + CrossPoint release as copy A, reset, log both ports.

UART0 (CH343, /dev/ttyACM0): Boox ROM/bootloader + loader log.
Native USB (USB-Serial-JTAG, by serial number): CrossPoint's log.
Usage: $PY tools/phase6a.py SECONDS [--no-flash]
"""
import glob, os, subprocess, sys, threading, time
import serial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ESPTOOL = os.path.expanduser("~/.venvs/esptool/bin/esptool")
UART = "/dev/ttyACM0"
NATIVE_SERIAL = os.environ.get("NATIVE_SERIAL", "EC:D6:1B:D1:93:CC")  # dev board native USB
LOGDIR = f"{ROOT}/docs/logs/phase6a"
# Image and state: python3 tools/mkstate.py --active A --img-a IMG -o out/phase6a/state.bin
IMG = os.environ.get("IMG", "out/phase6a/crosspoint-2.1.0-ab.1-picco.bin")
STATE = os.environ.get("STATE", "out/phase6a/state.bin")
secs = float(sys.argv[1]) if len(sys.argv) > 1 else 90
tag = time.strftime("%H%M%S")


def native_port():
    for p in glob.glob("/dev/ttyACM*"):
        props = subprocess.run(["udevadm", "info", "-q", "property", "-n", p],
                               capture_output=True, text=True).stdout
        if f"ID_SERIAL_SHORT={NATIVE_SERIAL}" in props:
            return p
    return None


t0 = time.time()
stop = False


def stamp():
    return f"[{time.time() - t0:8.3f}] "


def capture(name, opener):
    path = f"{LOGDIR}/{name}-{tag}.log"
    with open(path, "w") as f:
        s, line = None, b""
        while not stop:
            if s is None:
                s = opener()
                if s is None:
                    time.sleep(0.05); continue
                f.write(stamp() + f"--- opened {s.port}\n"); f.flush()
            try:
                b = s.read(4096)
            except Exception as e:
                f.write(stamp() + f"--- port lost: {e}\n"); f.flush()
                try: s.close()
                except Exception: pass
                s = None; continue
            line += b
            while b"\n" in line:
                l, line = line.split(b"\n", 1)
                f.write(stamp() + l.decode("utf-8", "replace").rstrip("\r") + "\n"); f.flush()
        if line:
            f.write(stamp() + line.decode("utf-8", "replace") + "\n")
    print("log:", path)


def open_native():
    p = native_port()
    if not p:
        return None
    try:
        s = serial.Serial(p, 115200, timeout=0.1)
        return s
    except Exception:
        return None


props = subprocess.run(["udevadm", "info", "-q", "property", "-n", UART],
                       capture_output=True, text=True).stdout
if "ID_VENDOR_ID=1a86" not in props:
    sys.exit(f"{UART} is not the dev board's CH343; refusing to flash")

if "--no-flash" not in sys.argv:
    subprocess.run(
        f"{ESPTOOL} -p {UART} -b 921600 --after no-reset write-flash --flash-mode keep "
        f"--flash-freq keep --flash-size keep 0xE0000 out/loader.bin 0xF0000 {STATE} "
        f"0x100000 {IMG}",
        shell=True, check=True, cwd=ROOT)

uart = serial.Serial(UART, 115200, timeout=0.1)
uart.dtr = False
threads = [threading.Thread(target=capture, args=("uart", lambda: uart)),
           threading.Thread(target=capture, args=("native", open_native))]
t0 = time.time()
for t in threads: t.start()
time.sleep(0.3)
uart.rts = True; time.sleep(0.1); uart.rts = False   # EN reset
time.sleep(secs)
stop = True
for t in threads: t.join()
