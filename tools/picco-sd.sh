#!/bin/sh
# Mount or unmount the Picco's SD card while CrossPoint is in USB file-transfer mode.
#   tools/picco-sd.sh mount     # mounts at /mnt/picco-sd, owned by you (asks for your sudo password)
#   tools/picco-sd.sh umount    # flushes and unmounts; then leave USB mode on the Picco
#   tools/picco-sd.sh status
# Finds the card by its label (eReader) and exFAT type on a USB disk, so it
# never touches the Pi's own SD card.
set -eu
MNT=/mnt/picco-sd
LABEL=${PICCO_SD_LABEL:-eReader}

find_dev() {
    lsblk -rpno NAME,FSTYPE,LABEL | while read -r name fstype label; do
        [ "$fstype" = exfat ] && [ "$label" = "$LABEL" ] || continue
        # a partition's transport is on its parent disk
        pk=$(lsblk -dpno PKNAME "$name" 2>/dev/null || true)
        t=$(lsblk -dno TRAN "${pk:-$name}" 2>/dev/null || true)
        [ "$t" = usb ] && echo "$name" && break
    done
}

case "${1:-}" in
mount)
    if findmnt -n "$MNT" >/dev/null; then echo "already mounted: $(findmnt -no SOURCE "$MNT") on $MNT"; exit 0; fi
    dev=$(find_dev)
    [ -n "$dev" ] || { echo "no USB exFAT disk labelled '$LABEL': is the Picco in USB file-transfer mode?" >&2; exit 1; }
    sudo mkdir -p "$MNT"
    sudo mount -o "uid=$(id -u),gid=$(id -g)" "$dev" "$MNT"
    echo "mounted $dev on $MNT"
    df -h "$MNT" | tail -1
    ;;
umount|unmount)
    if ! findmnt -n "$MNT" >/dev/null; then echo "not mounted"; exit 0; fi
    sync
    sudo umount "$MNT"
    echo "unmounted $MNT: safe to leave USB mode on the Picco"
    ;;
status)
    dev=$(find_dev); echo "card: ${dev:-not found}"
    findmnt -n "$MNT" || echo "not mounted on $MNT"
    ;;
*)
    echo "usage: $0 mount|umount|status" >&2; exit 2
    ;;
esac
