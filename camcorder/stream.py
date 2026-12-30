"""Sony USB frame boundaries and shared capture diagnostics."""
from dataclasses import dataclass

from .config import FPS


@dataclass
class Stats:
    overflow_events: int = 0
    framing_errors: int = 0
    counter_gaps: int = 0
    decoded: int = 0
    rejected: int = 0
    repeated: int = 0
    dropped: int = 0
    audio_gaps_ms: int = 0

    def report(self, slots):
        fps = (slots - self.repeated) * FPS / slots if slots else 0
        print(f"stats: decoded={self.decoded} rejected={self.rejected} "
              f"repeats={self.repeated} dropped={self.dropped} new_fps={fps:.2f} "
              f"overflow_events={self.overflow_events} framing_errors={self.framing_errors} "
              f"counter_gaps={self.counter_gaps} audio_gaps_ms={self.audio_gaps_ms}", flush=True)


class FrameParser:
    """Assemble four-byte-aligned frames, keeping the first marker byte's time."""
    marker = b"\xff" * 6
    max_size = 100000

    def __init__(self, stats):
        self.stats = stats
        self.pending = bytearray()
        self.start = None
        self.counter = None
        self.last_time = None

    def feed(self, t, ep, data):
        if ep == 0x81:
            if data and data[0] & 3:
                self.stats.overflow_events += 1
            return
        if ep != 0x82:
            return
        buf = self.pending
        old = len(buf)
        buf.extend(data)
        # A marker can straddle two packets. Never rescan an entire picture.
        cursor = max(8 if self.start is not None else 0, old - 7)
        while True:
            j = buf.find(self.marker, cursor)
            if j < 0 or j + 8 > len(buf):
                break
            cursor = j + 1
            # A trailing FF from the previous payload must not shift the header.
            if j % 4 or buf[j+6] & 0xf8 != 0x80:
                continue
            counter = ((buf[j+6] & 7) << 8) | buf[j+7]
            if self.start is not None:
                delta = (counter - self.counter) & 0x7ff
                if not 39 <= delta <= 41:
                    self.stats.counter_gaps += 1
                if 64 <= j < self.max_size:
                    yield self.start, bytes(buf[8:j])
                else:
                    self.stats.framing_errors += 1
            self.start = self.last_time if j < old else t
            self.counter = counter
            del buf[:j]
            old -= j
            cursor = 8
        self.last_time = t
        if len(buf) > self.max_size:
            self.stats.framing_errors += 1
            self.start = None
        if self.start is None and len(buf) >= 8:
            del buf[:(len(buf) - 4) // 4 * 4]
