import errno, fcntl, os, signal, subprocess, tempfile, threading, queue, struct, shutil, time
from .config import CAMCAP, WIDTH, HEIGHT, FPS, AUDIO_RATE, AUDIO_CH
from .device import find_device, apply_init, check_device_access
from . import decoder

def _writer(path, q, stop_event, errors):
    fd = None
    try:
        while not stop_event.is_set():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as e:
                if e.errno == errno.ENXIO:
                    time.sleep(0.02); continue
                errors.append("cannot open stream FIFO %s: %s" % (path, e))
                stop_event.set(); return
        if fd is None: return
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
        while not stop_event.is_set():
            try: data = q.get(timeout=0.1)
            except queue.Empty: continue
            if data is None: break
            mv = memoryview(data)
            while len(mv) and not stop_event.is_set():
                try: n = os.write(fd, mv)
                except BrokenPipeError:
                    errors.append("stream reader closed pipe"); stop_event.set(); return
                except InterruptedError: continue
                except OSError as e:
                    errors.append("stream write failed: %s" % e); stop_event.set(); return
                mv = mv[n:]
    finally:
        if fd is not None:
            try: os.close(fd)
            except Exception: pass

def _put(q, item):
    try:
        q.put_nowait(item)
    except queue.Full:
        try: q.get_nowait()
        except queue.Empty: pass
        try: q.put_nowait(item)
        except queue.Full: pass

def run(do_init=True, nodisp=False, dev=None, quiet=False):
    def _term(signum, frame): raise KeyboardInterrupt()
    try: signal.signal(signal.SIGTERM, _term)
    except Exception: pass
    if dev is None: dev = find_device()
    if not dev: raise RuntimeError("Sony camcorder 054c:0045 not found on USB bus; reconnect it and run scripts/prep_usb.sh")
    check_device_access(dev)
    if not quiet: print("using", dev, flush=True)
    if do_init:
        if not quiet: print("initializing camcorder streaming registers...", flush=True)
        apply_init(dev)
    pkg = decoder.init_decoder()
    tmpdir = tempfile.mkdtemp(prefix="camlive_")
    vfifo = os.path.join(tmpdir, "video.fifo"); afifo = os.path.join(tmpdir, "audio.fifo")
    ffmpeg = None; ffplay = None; camcap = None
    stop_event = threading.Event(); errors = []
    failure = None; user_stop = False; nframes = 0
    try:
        os.mkfifo(vfifo); os.mkfifo(afifo)
        ffmpeg_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "quiet",
            "-f", "rawvideo", "-pix_fmt", "uyvy422", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", vfifo,
            "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CH), "-i", afifo,
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
            "-g", str(FPS), "-bf", "0", "-c:a", "aac", "-b:a", "96k",
            "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", "pipe:1"]
        ffmpeg = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE)
        ffplay_cmd = ["ffplay", "-hide_banner", "-loglevel", "quiet", "-fflags", "nobuffer",
            "-flags", "low_delay", "-probesize", "32", "-analyzeduration", "0"]
        if nodisp: ffplay_cmd.append("-nodisp")
        ffplay_cmd += ["-f", "mpegts", "-"]
        ffplay = subprocess.Popen(ffplay_cmd, stdin=ffmpeg.stdout)
        ffmpeg.stdout.close()
        vq = queue.Queue(maxsize=256); aq = queue.Queue(maxsize=1024)
        threading.Thread(target=_writer, args=(vfifo, vq, stop_event, errors), daemon=True).start()
        threading.Thread(target=_writer, args=(afifo, aq, stop_event, errors), daemon=True).start()
        camcap = subprocess.Popen([str(CAMCAP), dev, "0", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        marker = b"\xff" * 6; pending = bytearray()
        if not quiet: print("streaming to ffplay (Ctrl-C to stop)...", flush=True)
        while not stop_event.is_set():
            if errors:
                failure = errors[0]; break
            if camcap.poll() is not None:
                err = camcap.stderr.read().decode("utf-8", "replace").strip()
                failure = "USB capture exited (code %s)%s" % (camcap.returncode, (": " + err) if err else "")
                break
            if ffplay.poll() is not None:
                failure = "ffplay exited (code %s); if headless try --nodisp, otherwise check display/audio" % ffplay.returncode
                break
            if ffmpeg.poll() is not None:
                failure = "ffmpeg exited (code %s)" % ffmpeg.returncode
                break
            hdr = camcap.stdout.read(11)
            if len(hdr) < 11:
                if camcap.poll() is None: failure = "USB capture stream ended unexpectedly"
                break
            ep = hdr[8]; ln = struct.unpack_from("<H", hdr, 9)[0]
            data = camcap.stdout.read(ln)
            if len(data) < ln:
                if camcap.poll() is None: failure = "truncated capture record"
                break
            if ep == 0x83:
                _put(aq, data)
            elif ep == 0x82:
                pending += data
                while not stop_event.is_set():
                    if not pending.startswith(marker):
                        j = pending.find(marker)
                        if j < 0:
                            if len(pending) > 5: del pending[:-5]
                            break
                        if j > 0: del pending[:j]
                    j = pending.find(marker, 1)
                    if j < 0: break
                    raw = bytes(pending[:j]); del pending[:j]
                    if len(raw) >= 64:
                        try:
                            fb = decoder.decode_frame(pkg, raw[8:])
                        except RuntimeError as e:
                            if not quiet: print("skipping bad frame: %s" % e, flush=True)
                            continue
                        _put(vq, fb); nframes += 1
                        if not quiet and (nframes == 1 or nframes % 100 == 0):
                            print("streaming: decoded %d frames" % nframes, flush=True)
    except KeyboardInterrupt:
        user_stop = True
        if not quiet: print("\nstopping...", flush=True)
    except FileNotFoundError as e:
        failure = "missing executable: %s" % e.filename
    except Exception as e:
        failure = str(e)
    finally:
        stop_event.set()
        if camcap is not None:
            try:
                camcap.send_signal(signal.SIGINT)
                try: camcap.wait(timeout=2)
                except subprocess.TimeoutExpired: camcap.kill(); camcap.wait(timeout=1)
            except Exception:
                try: camcap.kill()
                except Exception: pass
        for p in (ffmpeg, ffplay):
            if p is not None:
                try: p.terminate()
                except Exception: pass
                try: p.wait(timeout=1)
                except Exception:
                    try: p.kill()
                    except Exception: pass
        shutil.rmtree(tmpdir, ignore_errors=True)
    if failure and not user_stop:
        raise RuntimeError(failure)
    if not quiet: print("stopped after %d frames" % nframes, flush=True)
