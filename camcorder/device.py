import glob, json, os, subprocess
from .config import CAMCAP, CTRL, INIT_OPS

VENDOR, PRODUCT = "054c", "0045"

def capture_command(dev, seconds, output, usb_alt, stats):
    return [str(CAMCAP), dev, str(seconds), output, str(usb_alt or "auto")] + (["--stats"] if stats else [])

def find_device():
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if open(os.path.join(d, "idVendor")).read().strip().lower() == VENDOR and \
               open(os.path.join(d, "idProduct")).read().strip().lower() == PRODUCT:
                bus = int(open(os.path.join(d, "busnum")).read().strip())
                dev = int(open(os.path.join(d, "devnum")).read().strip())
                return "/dev/bus/usb/%03d/%03d" % (bus, dev)
        except Exception:
            pass
    return None

def check_device_access(dev):
    if not os.path.exists(dev):
        raise RuntimeError("USB device node does not exist: %s" % dev)
    if not os.access(dev, os.R_OK | os.W_OK):
        raise RuntimeError("no read/write access to %s; run scripts/prep_usb.sh as root" % dev)

def apply_init(dev):
    check_device_access(dev)
    try:
        ops = json.load(open(INIT_OPS))
    except Exception as e:
        raise RuntimeError("cannot read register init data %s: %s" % (INIT_OPS, e))
    try:
        for op in ops:
            if op[0] == "W":
                subprocess.check_call([str(CTRL), dev, "0x40", "0x88", "0",
                                       str(int(op[1])), "1", "%02x" % int(op[2])],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                data = op[2]
                subprocess.check_call([str(CTRL), dev, "0x40", "0x88", "0",
                                       str(int(op[1])), str(len(data) // 2), data],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError as e:
        raise RuntimeError("camcorder register initialization failed (ctrl exit %d)" % e.returncode)
    except FileNotFoundError:
        raise RuntimeError("missing native/ctrl helper; run: make -C native")
