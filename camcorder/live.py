import errno, fcntl, os, signal, subprocess, tempfile, threading, queue, struct, shutil, time
from .config import WIDTH, HEIGHT, FPS, AUDIO_RATE, AUDIO_CH, AUDIO_BYTES_PER_SEC
from .device import find_device, apply_init, check_device_access, capture_command
from .stream import FrameParser, Stats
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

def _latest(q, item, stats):
    try:
        q.put_nowait(item)
    except queue.Full:
        try:
            q.get_nowait()
            stats.dropped += 1
        except queue.Empty: pass
        try: q.put_nowait(item)
        except queue.Full: pass

def _decode(pkg, compressed, ready, stop, errors, quiet, stats):
    try:
        while not stop.is_set():
            try:
                payload = compressed.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                frame = decoder.decode_frame(pkg, payload)
            except RuntimeError as e:
                stats.rejected += 1
                if not quiet and stats.rejected == 1: print("skipping bad frame:", e, flush=True)
                continue
            stats.decoded += 1
            _latest(ready, frame, stats)
    except Exception as e:
        errors.append("video decoder failed: %s" % e)
        stop.set()

def run(do_init=True, nodisp=False, dev=None, quiet=False, usb_alt=None, show_stats=False):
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
    stats = Stats()
    parser = FrameParser(stats)
    try:
        os.mkfifo(vfifo); os.mkfifo(afifo)
        # Both inputs have known formats. Default PCM probing buffers seconds of audio.
        # Leave thread_queue_size at its default: some builds only accept it on outputs.
        inputs = ["-probesize", "32", "-analyzeduration", "1"]
        ffmpeg_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", *inputs,
            "-f", "rawvideo", "-pix_fmt", "uyvy422", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", vfifo,
            *inputs, "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CH), "-i", afifo,
            "-c", "copy", "-flush_packets", "1", "-f", "nut", "pipe:1"]
        ffmpeg = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE)
        ffplay_cmd = ["ffplay", "-hide_banner", "-loglevel", "error", "-sync", "audio",
            "-framedrop", "-probesize", "32", "-analyzeduration", "1"]
        if nodisp: ffplay_cmd.append("-nodisp")
        ffplay_cmd += ["-f", "nut", "-"]
        ffplay = subprocess.Popen(ffplay_cmd, stdin=ffmpeg.stdout)
        ffmpeg.stdout.close()
        vq = queue.Queue(maxsize=10); aq = queue.Queue(maxsize=10)
        compressed = queue.Queue(maxsize=1); ready = queue.Queue(maxsize=1)
        threading.Thread(target=_decode, args=(pkg, compressed, ready, stop_event, errors, quiet, stats), daemon=True).start()
        threading.Thread(target=_writer, args=(vfifo, vq, stop_event, errors), daemon=True).start()
        threading.Thread(target=_writer, args=(afifo, aq, stop_event, errors), daemon=True).start()
        camcap = subprocess.Popen(capture_command(dev, 0, "-", usb_alt, show_stats), stdout=subprocess.PIPE)
        audio = bytearray()
        block = AUDIO_BYTES_PER_SEC // FPS
        picture = b"\x80\x10" * (WIDTH * HEIGHT)  # black UYVY until the first decode
        last_audio = time.monotonic()
        if not quiet: print("streaming to ffplay (Ctrl-C to stop)...", flush=True)
        while not stop_event.is_set():
            if errors:
                failure = errors[0]; break
            if camcap.poll() is not None:
                failure = "USB capture exited (code %s)" % camcap.returncode
                break
            if ffplay.poll() is not None:
                failure = "ffplay exited (code %s); if headless try --nodisp, otherwise check display/audio" % ffplay.returncode
                break
            if ffmpeg.poll() is not None:
                failure = "ffmpeg exited (code %s)" % ffmpeg.returncode
                break
            hdr = camcap.stdout.read(11)
            if len(hdr) < 11:
                failure = "USB capture stream ended unexpectedly"
                break
            ep = hdr[8]; ln = struct.unpack_from("<H", hdr, 9)[0]
            data = camcap.stdout.read(ln)
            if len(data) < ln:
                failure = "truncated capture record"
                break
            if ep == 0x83:
                if data:
                    last_audio = time.monotonic()
                else:
                    stats.audio_gaps_ms += 1
                    data = bytes(decoder.PCM_MS)
                # PCM is the clock. Allow two frames for USB assembly and decode,
                # then send one picture per 40 ms even if the decoder falls behind.
                audio.extend(data)
                if len(audio) >= 3 * block:
                    try:
                        picture = ready.get_nowait()
                        nframes += 1
                        if not quiet and not show_stats and (nframes == 1 or nframes % 100 == 0):
                            print("streaming: %d new frames, %d repeats" % (nframes, stats.repeated), flush=True)
                    except queue.Empty:
                        stats.repeated += 1
                    if show_stats and (nframes + stats.repeated) % 100 == 0:
                        stats.report(nframes + stats.repeated)
                    try:
                        aq.put_nowait(bytes(audio[:block]))
                        vq.put_nowait(picture)
                    except queue.Full:
                        raise RuntimeError("live playback stalled; audio/video FIFO queue full")
                    del audio[:block]
            else:
                for _, payload in parser.feed(struct.unpack_from("<Q", hdr)[0], ep, data):
                    _latest(compressed, payload, stats)
            if time.monotonic() - last_audio > 2:
                raise RuntimeError("no USB audio for 2 seconds; check the camcorder and rerun scripts/prep_usb.sh")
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
                try: camcap.communicate(timeout=3)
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
    if show_stats:
        stats.report(nframes + stats.repeated)
    if not user_stop and (failure or errors):
        raise RuntimeError(failure or errors[0])
    if not quiet: print("stopped after %d frames" % nframes, flush=True)
