#!/bin/sh
# One-time setup so tools can switch this Pi's USB port power (phase 5 power cuts).
# Installs uhubctl and a udev rule giving the dialout group access to the hubs.
# Run in a real terminal (sudo asks for a password):  sudo tools/setup-usb-power.sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo $0" >&2
    exit 1
fi

RULE=/etc/udev/rules.d/52-usb-power.rules

if ! command -v uhubctl >/dev/null 2>&1; then
    apt-get install -y uhubctl
fi

cat > "$RULE" <<'EOF'
# Picco loader phase 5: let the dialout group switch USB port power with uhubctl.
SUBSYSTEM=="usb", DRIVER=="usb", MODE="0664", GROUP="dialout"
# Linux 6.0+: uhubctl also needs write access to each port's "disable" file.
# Those sit under the hub's interface (driver "hub"), e.g. 1-1:1.0/1-1-port2/disable.
SUBSYSTEM=="usb", DRIVER=="hub", RUN+="/bin/sh -c \"chmod -f 666 $sys$devpath/*-port*/disable || true\""
EOF
echo "Wrote $RULE"

udevadm control --reload
udevadm trigger --attr-match=subsystem=usb
udevadm settle

echo
echo "Hubs uhubctl can switch:"
uhubctl || true
echo
echo "Done. Nothing was switched off."
