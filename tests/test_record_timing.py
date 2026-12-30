import io
import unittest

from camcorder.decoder import PCM_FRAME, PCM_MS, audio_timeline, write_video


class RecordingTiming(unittest.TestCase):
    def test_audio_loss_and_delayed_completions(self):
        packet = b"a" * PCM_MS
        packets = []
        for i in range(160):
            # First a late batch that catches up, then a real 24 ms gap.
            ms = (i // 8) * 8
            if 16 <= i < 48:
                ms = 48
            if i >= 80:
                ms += 24
            packets.append((ms * 1_000_000, {1: b"", 3: packet[:-4]}.get(i, packet)))
        pcm, offset, lost = audio_timeline(packets)
        self.assertEqual(lost, 25)
        self.assertEqual(pcm[PCM_MS:2*PCM_MS], bytes(PCM_MS))
        self.assertEqual(len(pcm), 184 * PCM_MS - 4)
        self.assertEqual(offset(104_000_000), 104 * PCM_MS - 4)

    def test_missing_and_corrupt_pictures_keep_their_slots(self):
        def decode(i, end):
            if i == 3:
                raise RuntimeError("bad picture")
            return bytes([i])

        output = io.BytesIO()
        frames = [(i, i+1, i*PCM_FRAME) for i in (0, 1, 3, 4)]
        self.assertEqual(write_video(output, frames, decode, True), 5)
        self.assertEqual(output.getvalue(), bytes([0, 1, 1, 1, 4]))

    def test_clock_drift_in_both_directions(self):
        for delta in (-4, 4):
            output = io.BytesIO()
            frames = [(i, i+1, i*(PCM_FRAME+delta)) for i in range(6401)]
            write_video(output, frames, lambda a, b: b"x", True)
            self.assertEqual(output.tell(), 6401 + (10 if delta > 0 else -10))
