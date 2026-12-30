def run(out, seconds=10.0, do_init=True, dev=None, quiet=False, usb_alt=None, stats=False):
    import math, os, shutil, subprocess, tempfile
    from .device import find_device, apply_init, check_device_access
    from .device import capture_command
    from . import decoder
    if not math.isfinite(seconds) or seconds <= 0:
        raise RuntimeError("recording duration must be a positive number")
    if dev is None:
        dev = find_device()
    if not dev:
        raise RuntimeError("Sony camcorder 054c:0045 not found on USB bus; reconnect it and run scripts/prep_usb.sh")
    check_device_access(dev)
    if not quiet: print("using", dev, flush=True)
    if do_init:
        if not quiet: print("initializing camcorder streaming registers...", flush=True)
        apply_init(dev)
    tmpdir = tempfile.mkdtemp(prefix="camcap_")
    cap = os.path.join(tmpdir, "raw.bin")
    try:
        if not quiet: print("capturing %.1fs of USB sync/video/audio..." % seconds, flush=True)
        try:
            subprocess.check_call(capture_command(dev, seconds, cap, usb_alt, stats))
        except subprocess.CalledProcessError as e:
            raise RuntimeError("USB capture failed (camcap exit %d); check lsusb and rerun scripts/prep_usb.sh" % e.returncode)
        except FileNotFoundError:
            raise RuntimeError("missing native/camcap helper; run: make -C native")
        with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(out))) as staging:
            target = os.path.join(staging, os.path.basename(out))
            decoder.convert_capture(cap, target, quiet=quiet, show_stats=stats)
            os.replace(target, out)
        if not quiet: print("saved", out, flush=True)
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
