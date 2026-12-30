import os, struct, subprocess, tempfile
from bisect import bisect_right
from .emu import DriverEmu
from .stream import FrameParser, Stats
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
    with open(path, "rb") as f:
        while True:
            header = f.read(11)
            if not header:
                return
            if len(header) != 11:
                raise RuntimeError("truncated capture header")
            t, ep, length = struct.unpack("<QBH", header)
            data = f.read(length)
            if len(data) != length:
                raise RuntimeError("truncated capture packet")
            yield t, ep, data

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
    if not payload or len(payload) >= FrameParser.max_size:
        raise RuntimeError("invalid compressed frame size")
    emu.mu.mem_write(SRC, payload.ljust(FrameParser.max_size, b"\0"))
    emu.mu.mem_write(DESC, bytes(0x38))
    emu.w32(FCTX + 8, 0); emu.w32(FCTX + 0xc, 6)
    emu.w32(DESC + 0, FBUF); emu.w32(DESC + 4, FRAME_BYTES)
    emu.w32(DESC + 8, SRC); emu.w32(DESC + 0xc, len(payload))
    emu.w32(DESC + 0x14, c); emu.w32(DESC + 0x18, FCTX)
    emu.w32(DESC + 0x10, 0); emu.w32(DESC + 0x20, 0)
    emu.mu.mem_write(FBUF, b"\0" * FRAME_BYTES)
    emu.call(0x45791, [DESC])
    if emu.last_error:
        raise RuntimeError("frame decode emulator error: " + emu.last_error)
    length, status = emu.u32(DESC + 0x10), emu.u32(DESC + 0x34)
    if length != FRAME_BYTES or status != 0:
        raise RuntimeError("incomplete video frame (output %d bytes, status %d)" % (length, status))
    return bytes(emu.mu.mem_read(FBUF, FRAME_BYTES))

PCM_MS = AUDIO_BYTES_PER_SEC // 1000
PCM_FRAME = AUDIO_BYTES_PER_SEC // FPS

def audio_timeline(packets):
    """Map monotonic capture times to PCM offsets, retaining short USB packets."""
    pcm = bytearray()
    times, offsets = [], []
    lost_ms = 0
    for i, (t, data) in enumerate(packets):
        # camcap reaps eight 1 ms packets together. A delayed reap can be
        # followed by a burst, so confirm a long gap against later packets.
        if i >= 8 and t - packets[i-1][0] > 16_000_000 and i+32 < len(packets):
            # Compare the same position in successive batches, not adjacent
            # packets: even a normal batch boundary is about 8 ms apart.
            gap = min((packets[i+k][0] - packets[i-8][0]) / 1e6 - k - 8
                      for k in range(0, min(129, len(packets)-i), 8))
            if gap > 12:
                missing = round(gap / 8) * 8
                pcm.extend(bytes(missing * PCM_MS))
                lost_ms += missing
        if i % 8 == 0:
            times.append(t)
            offsets.append(len(pcm))
        if not data:
            lost_ms += 1
            data = bytes(PCM_MS)
        pcm.extend(data)

    def offset(t):
        if not times:
            return round(t * AUDIO_RATE / 1e9) * AUDIO_CH * 2
        i = max(0, bisect_right(times, t) - 1)
        return offsets[i] + round((t - times[i]) * AUDIO_RATE / 1e9) * AUDIO_CH * 2

    return pcm, offset, lost_ms

def extract_frames(recs, stats=None):
    vstream = bytearray()
    parser = FrameParser(stats or Stats())
    spans, packets = [], []
    for t, ep, data in recs:
        if ep == 0x83:
            packets.append((t, data))
        else:
            for start, payload in parser.feed(t, ep, data):
                a = len(vstream)
                vstream.extend(payload)
                spans.append((a, len(vstream), start))
    pcm, offset, lost_ms = audio_timeline(packets)
    frames = [(a, b, offset(t)) for a, b, t in spans]
    return vstream, frames, pcm, lost_ms

def video_slots(frames):
    # Assign pictures to the PCM clock, not the number of successful decodes.
    # Allow sub-frame USB jitter before inserting or dropping a picture.
    base = frames[0][2]
    written = 0
    for idx, (a, b, offset) in enumerate(frames):
        target = (offset - base) / PCM_FRAME
        slot = written if abs(target - written) < 0.75 else round(target)
        if slot < written:
            continue
        yield slot, idx, a, b
        written = slot + 1

def write_video(vf, frames, decode, quiet, stats=None):
    stats = stats or Stats()
    written = 0
    previous = b"\x80\x10" * (WIDTH * HEIGHT)
    for slot, idx, a, b in video_slots(frames):
        try:
            picture = decode(a, b)
            stats.decoded += 1
        except RuntimeError as e:
            stats.rejected += 1
            if not quiet and stats.rejected == 1: print("bad frame %d: %s" % (idx, e), flush=True)
            picture = None
        while written < slot:
            vf.write(previous)
            written += 1
            stats.repeated += 1
        if picture is None:
            stats.repeated += 1
        previous = picture or previous
        vf.write(previous)
        written += 1
    stats.dropped = len(frames) - stats.decoded - stats.rejected
    if not stats.decoded:
        raise RuntimeError("all video frames failed to decode")
    if not quiet:
        print("video: %d decoded, %d repeated, %d dropped" % (stats.decoded, stats.repeated, stats.dropped), flush=True)
    return written

def convert_capture(cap, out, quiet=False, show_stats=False):
    stats = Stats()
    vstream, frames, astream, lost_ms = extract_frames(parse_capture(cap), stats)
    stats.audio_gaps_ms = lost_ms
    if not frames:
        raise RuntimeError("No complete frames found in capture")
    pkg = init_decoder()
    tmpdir = tempfile.mkdtemp(prefix="camdec_")
    apath = os.path.join(tmpdir, "audio.pcm")
    try:
        def decode(a, b):
            return decode_frame(pkg, bytes(vstream[a:b]))
        shift = frames[0][2] if astream else 0
        need = (max(slot for slot, *_ in video_slots(frames)) + 1) * PCM_FRAME
        with open(apath, "wb") as af:
            af.write(bytes(min(need, max(0, -shift))))
            af.write(memoryview(astream)[max(0, shift):max(0, shift + need)])
            af.write(bytes(need - af.tell()))
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "uyvy422", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", "pipe:0",
               "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CH), "-i", apath,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", out]
        # Stream pictures directly: a ten-minute raw YUV file exceeds 2 GiB.
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
            written = write_video(encoder.stdin, frames, decode, quiet, stats)
            encoder.stdin.close()
            if encoder.wait():
                raise RuntimeError("ffmpeg failed to encode recording")
        if show_stats:
            stats.report(written)
        return out
    finally:
        import shutil; shutil.rmtree(tmpdir, ignore_errors=True)
