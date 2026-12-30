#!/bin/sh
# Volatile per-plug setup for the Sony DCR-TRV140E (054c:0045).
# Installs nothing under /etc and makes no persistent configuration changes.
set -eu

TARGET_USER=""

usage() {
    echo "usage: $0 [--user USER]"
    echo "Grants USER (default: invoking sudo user) rw access to the currently connected"
    echo "Sony 054c:0045 camcorder USB node and detaches snd-usb-audio from its interfaces."
}

while [ $# -gt 0 ]; do
    case "$1" in
        --user)
            [ $# -ge 2 ] || { echo "error: --user requires a username" >&2; exit 2; }
            TARGET_USER=$2
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "error: run this script as root (e.g. sudo $0)" >&2
    exit 1
fi

if [ -z "$TARGET_USER" ]; then
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
        TARGET_USER=$SUDO_USER
    else
        TARGET_USER=${USER:-root}
    fi
fi

if ! id "$TARGET_USER" >/dev/null 2>&1; then
    echo "error: unknown user: $TARGET_USER" >&2
    exit 1
fi
GROUP=$(id -gn "$TARGET_USER")

DEV=""
for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    if [ "$(cat "$d/idVendor")" = "054c" ] && [ "$(cat "$d/idProduct")" = "0045" ]; then
        DEV="$d"; break
    fi
done

if [ -z "$DEV" ]; then
    echo "error: Sony camcorder 054c:0045 not found on USB bus" >&2
    exit 1
fi

BUS=$(cat "$DEV/busnum")
NUM=$(cat "$DEV/devnum")
NODE="/dev/bus/usb/$(printf '%03d' "$BUS")/$(printf '%03d' "$NUM")"
NAME=$(basename "$DEV")

if [ ! -e "$NODE" ]; then
    echo "error: USB device node not found: $NODE" >&2
    exit 1
fi

if ! chown "$TARGET_USER:$GROUP" "$NODE"; then
    echo "error: failed to chown $NODE to $TARGET_USER:$GROUP" >&2
    exit 1
fi
if ! chmod 660 "$NODE"; then
    echo "error: failed to chmod 660 $NODE" >&2
    exit 1
fi
echo "set $NODE ownership to $TARGET_USER:$GROUP mode 0660"

# Detach snd-usb-audio only from interfaces belonging to this camcorder.
for intf in "$DEV/$NAME":1.*; do
    [ -e "$intf" ] || continue
    [ -L "$intf/driver" ] || continue
    DRIVER=$(basename "$(readlink "$intf/driver")")
    [ "$DRIVER" = "snd-usb-audio" ] || continue
    IFACE=${intf##*/}
    if echo "$IFACE" > "/sys/bus/usb/drivers/snd-usb-audio/unbind"; then
        echo "unbound $IFACE from snd-usb-audio"
    else
        echo "error: failed to unbind $IFACE from snd-usb-audio (is the audio device in use?)" >&2
        exit 1
    fi
done

echo "prepared $DEV -> $NODE"
echo "note: volatile only; replug or reboot restores kernel defaults and permissions."
