#!/usr/bin/env python3
import argparse, math, os, shutil, subprocess, sys

def _validate_deps(need_ffplay):
    missing = []
    for mod in ("unicorn", "pefile"):
        try:
            __import__(mod)
        except ImportError:
            missing.append("python module %s" % mod)
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if need_ffplay and not shutil.which("ffplay"):
        missing.append("ffplay")
    from camcorder.config import CAMCAP, CTRL, SONYHCS, INIT_OPS
    for name, path, need_exec in [("native/camcap", CAMCAP, True), ("native/ctrl", CTRL, True),
                                  ("data/sonyhcs.sys", SONYHCS, False),
                                  ("data/init_ops.json", INIT_OPS, False)]:
        if not os.path.exists(path):
            missing.append(name)
        elif need_exec and not os.access(path, os.X_OK):
            missing.append(name + " (not executable; run make -C native)")
    if missing:
        raise RuntimeError("missing dependency/dependencies: " + ", ".join(missing))

def main():
    p = argparse.ArgumentParser(description="Capture/stream Sony DCR-TRV140E USB video+audio")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--live", action="store_true", help="livestream decoded audio+video through ffplay")
    g.add_argument("--record", metavar="FILE", help="record decoded video+audio to FILE (mp4)")
    g.add_argument("--check", action="store_true", help="check whether the camcorder is connected")
    p.add_argument("--seconds", type=float, default=10.0, help="recording duration for --record (default: 10)")
    p.add_argument("--no-init", action="store_true", help="skip replaying the camcorder vendor register init")
    p.add_argument("--nodisp", action="store_true", help="pass -nodisp to ffplay (audio-only/headless)")
    p.add_argument("--device", help="USB device path (default: auto-detect 054c:0045)")
    p.add_argument("--quiet", action="store_true", help="suppress progress output")
    p.add_argument("--usb-alt", type=int, choices=range(3, 7), help="force a USB setting (default: try 6 down to 3)")
    p.add_argument("--stats", action="store_true", help="show USB, decoder, audio and timing statistics")
    a = p.parse_args()
    try:
        from camcorder.device import find_device, check_device_access
        if a.check:
            dev = a.device or find_device()
            if dev:
                print("camcorder found:", dev)
                try:
                    check_device_access(dev)
                    print("device node is readable/writable")
                except RuntimeError as e:
                    print("warning:", e)
                return 0
            print("Sony camcorder 054c:0045 not found on USB bus", file=sys.stderr)
            return 1
        if a.record:
            if not math.isfinite(a.seconds) or a.seconds <= 0:
                raise RuntimeError("--seconds must be a positive number")
            out = os.path.abspath(a.record)
            parent = os.path.dirname(out) or "."
            if os.path.isdir(out):
                raise RuntimeError("output path is a directory: %s" % out)
            if not os.path.isdir(parent) or not os.access(parent, os.W_OK):
                raise RuntimeError("output directory is not writable: %s" % parent)
            _validate_deps(need_ffplay=False)
            dev = a.device or find_device()
            if not dev:
                raise RuntimeError("Sony camcorder 054c:0045 not found on USB bus; reconnect it and run scripts/prep_usb.sh")
            check_device_access(dev)
            from camcorder import record
            record.run(out, a.seconds, not a.no_init, dev, a.quiet, a.usb_alt, a.stats)
            return 0
        if a.live:
            _validate_deps(need_ffplay=True)
            dev = a.device or find_device()
            if not dev:
                raise RuntimeError("Sony camcorder 054c:0045 not found on USB bus; reconnect it and run scripts/prep_usb.sh")
            check_device_access(dev)
            from camcorder import live
            live.run(not a.no_init, a.nodisp, dev, a.quiet, a.usb_alt, a.stats)
            return 0
    except KeyboardInterrupt:
        return 130
    except RuntimeError as e:
        print("error:", e, file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print("error: external command failed with exit code %d" % e.returncode, file=sys.stderr)
        return 1
    except Exception as e:
        print("error:", e, file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(main())
