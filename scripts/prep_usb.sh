#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "error: run this script as root (e.g. sudo $0)" >&2
    exit 1
fi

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

chmod 666 "$NODE" || { echo "error: failed to chmod $NODE" >&2; exit 1; }

# Detach snd-usb-audio from every interface of this device so raw capture can claim them.
for intf in "$DEV/$NAME":1.*; do
    [ -e "$intf" ] || continue
    if [ -L "$intf/driver" ]; then
        drv=$(basename "$(readlink "$intf/driver")")
        if [ "$drv" = "snd-usb-audio" ]; then
            echo "${NAME}:1.${intf##*.}" > "/sys/bus/usb/drivers/snd-usb-audio/unbind" || {
                echo "error: failed to unbind ${intf##*/} from snd-usb-audio (is it in use?)" >&2
                exit 1
            }
        fi
    fi
done

echo "prepared $DEV -> $NODE"
