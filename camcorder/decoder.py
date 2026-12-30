import os, struct, subprocess, tempfile
from .emu import DriverEmu
from .config import (WIDTH, HEIGHT, FPS, FRAME_BYTES, AUDIO_RATE, AUDIO_CH,
                     AUDIO_BYTES_PER_SEC)

CTX_VALUES = {
    0x3c4:0x08,0x3e8:0x200,0x3ec:0,0x3f0:0x3f,0x3f4:0x24,0x3f8:0,0x3fc:0,
    0x400:0x422,0x404:1,0x408:8,0x40c:1,0x410:0x64,0x414:0,
    0x418:0x24,0x41c:0x24,0x420:4,0x424:0x80,0x428:1,0x42c:1,0x430:1,
    0x434:1,0x438:1,0x43c:0,0x440:0,0x444:8,0x448:0x2f,0x450:0,0x454:0,0x458:0x8080,
    0x45c:4,0x460:2,0x464:1,0x468:0,0x46c:0,
    0x10:0x140,0x14:0x120,0x18:0x140,0x1c:0x120,0x20:0x140,0x24:0x120,
    0x4c:0x8098,0x50:0x11,0x54:0xa0a,0x58:0x10605,0x568:4,0x56c:2,
    0x570:0x140,0x574:0xf0,0x578:0,0x588:300,0x58c:33,0x590:66,
    0x57c:8,0x584:36,0x560:0,0x564:0,0x55c:0,0x38:1,0xa4:8,
    0x5c:0x25800,0x60:640,0x16c8:0,0x16c0:0,0x16c4:0,0x16cc:0,
    0x2da4:0,0x2dcc:0,0x2dd0:0,0x2dd4:0,0x2de4:8,
}

def parse_capture(path):
    d = open(path, "rb").read(); pos = 0; recs = []
    while pos + 11 <= len(d):
        t, = struct.unpack_from("<Q", d, pos); pos += 8
        ep = d[pos]; ln = struct.unpack_from("<H", d, pos + 1)[0]; pos += 3
        if pos + ln > len(d): break
        data = d[pos:pos+ln]; pos += ln
        recs.append((t, ep, data))
    return recs

def init_decoder():
    emu = DriverEmu(); c = emu.ctx
    for o, v in CTX_VALUES.items(): emu.w32(c + o, v)
    r = emu.call(0x450bf, [c])
    if emu.last_error or (r & 0xffffffff) != 1:
        raise RuntimeError("DecoderInit failed" + ((": " + emu.last_error) if emu.last_error else ""))
    r = emu.call(0x454c9, [c])
    if emu.last_error or (r & 0xffffffff) != 1:
        raise RuntimeError("DecoderStartCapture failed" + ((": " + emu.last_error) if emu.last_error else ""))
    TEST = 0x5000000
    emu.mu.mem_map(TEST, 0x400000)
    FBUF = TEST; FCTX = TEST + 0x200000; DESC = TEST + 0x201000; SRC = TEST + 0x202000
    obj = emu.u32(c + 0x560)
    return emu, c, obj, FBUF, FCTX, DESC, SRC

def decode_frame(pkg, payload):
    emu, c, obj, FBUF, FCTX, DESC, SRC = pkg
    emu.mu.mem_write(SRC, payload)
    emu.w32(FCTX + 8, 0); emu.w32(FCTX + 0xc, 6)
    emu.w32(DESC + 0, FBUF); emu.w32(DESC + 4, FRAME_BYTES)
    emu.w32(DESC + 8, SRC); emu.w32(DESC + 0xc, len(payload))
    emu.w32(DESC + 0x14, c); emu.w32(DESC + 0x18, FCTX)
    emu.w32(DESC + 0x10, 0); emu.w32(DESC + 0x20, 0)
    emu.mu.mem_write(FBUF, b"\0" * FRAME_BYTES)
    emu.call(0x45791, [DESC])
    if emu.last_error:
        raise RuntimeError("frame decode emulator error: " + emu.last_error)
    bits = emu.u32(obj + 0x3e28)
    expected = len(payload) * 8
    if bits > expected + 64 or bits < max(0, expected - 4096):
        raise RuntimeError("malformed video frame (decoded %d bits, expected about %d)" % (bits, expected))
    return bytes(emu.mu.mem_read(FBUF, FRAME_BYTES))

def extract_frames(recs):
    vstream = bytearray(); vchunks = []
    astream = bytearray(); audio_start_t = None
    for t, ep, data in recs:
        if ep == 0x82:
            s = len(vstream); vstream += data; vchunks.append((s, len(vstream), t))
        elif ep == 0x83:
            if audio_start_t is None: audio_start_t = t
            astream += data
    marker = b"\xff" * 6
    positions = []; p = 0
    while True:
        j = vstream.find(marker, p)
        if j < 0: break
        positions.append(j); p = j + 1
    def time_at(pos):
        for s, e, t in vchunks:
            if s <= pos < e: return t
        return vchunks[-1][2] if vchunks else 0
    frames = [(positions[i], positions[i+1]) for i in range(len(positions)-1)
              if 64 <= positions[i+1]-positions[i] < 100000]
    return vstream, frames, time_at, astream, audio_start_t

def convert_capture(cap, out, quiet=False):
    recs = parse_capture(cap)
    vstream, frames, time_at, astream, audio_start_t = extract_frames(recs)
    if not frames:
        raise RuntimeError("No complete frames found in capture")
    pkg = init_decoder()
    tmpdir = tempfile.mkdtemp(prefix="camdec_")
    vpath = os.path.join(tmpdir, "video.yuv")
    apath = os.path.join(tmpdir, "audio.pcm")
    try:
        written = 0
        skipped = 0
        with open(vpath, "wb") as vf:
            for idx, (a, b) in enumerate(frames):
                try:
                    fb = decode_frame(pkg, bytes(vstream[a+8:b]))
                    vf.write(fb); written += 1
                except RuntimeError as e:
                    skipped += 1
                    if not quiet: print("skipping frame %d: %s" % (idx, e), flush=True)
            if written == 0:
                raise RuntimeError("all %d video frames failed to decode" % len(frames))
            if skipped and not quiet:
                print("decoded %d frames, skipped %d corrupt frames" % (written, skipped), flush=True)
        dur = written / FPS
        if audio_start_t is None:
            astream = bytearray(int(round(dur * AUDIO_BYTES_PER_SEC)))
        else:
            shift = int(round((time_at(frames[0][0]) - audio_start_t) / 1e9 * AUDIO_BYTES_PER_SEC))
            shift = (shift // 4) * 4
            if shift >= 0:
                astream = astream[shift:] if shift < len(astream) else bytearray()
            else:
                astream = bytearray(-shift) + astream
        need = (int(round(dur * AUDIO_BYTES_PER_SEC)) // 4) * 4
        astream = astream[:need] if len(astream) >= need else astream + bytearray(need - len(astream))
        open(apath, "wb").write(astream)
        if not quiet:
            print("decoded %d frames (%.2fs), audio %.2fs" % (written, dur, len(astream)/AUDIO_BYTES_PER_SEC), flush=True)
            print("running ffmpeg...", flush=True)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "uyvy422", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", vpath,
               "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CH), "-i", apath,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-shortest", out]
        subprocess.check_call(cmd)
        if not quiet: print("wrote", out, flush=True)
        return out
    finally:
        import shutil; shutil.rmtree(tmpdir, ignore_errors=True)
