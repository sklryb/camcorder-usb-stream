import unittest

from camcorder.decoder import extract_frames
from camcorder.stream import FrameParser, Stats


def header(counter):
    return b"\xff" * 6 + (0x8000 | counter).to_bytes(2, "big")


class StreamTests(unittest.TestCase):
    def test_overlap_split_timestamp_and_wrap(self):
        stats = Stats()
        parser = FrameParser(stats)
        first = b"a" * 59 + b"\xff"
        second = b"b" * 60
        packets = [
            (0, 0x82, header(2030) + first),
            (40, 0x82, header(22)[:4]),
            (41, 0x81, b"\x02\x00\x00\x00\x00"),
            (42, 0x82, header(22)[4:] + second),
            (80, 0x82, header(62)),
        ]
        pictures = [frame for packet in packets for frame in parser.feed(*packet)]
        self.assertEqual(pictures, [(0, first), (40, second)])
        self.assertEqual(stats.counter_gaps, 0)
        self.assertEqual(stats.overflow_events, 1)
        stream, spans, _, _ = extract_frames(packets)
        self.assertEqual([stream[a:b] for a, b, _ in spans], [first, second])

    def test_truncated_picture_resynchronizes(self):
        stats = Stats()
        parser = FrameParser(stats)
        picture = b"v" * 80
        data = header(0) + b"oops" + header(80) + picture + header(120)
        self.assertEqual(list(parser.feed(123, 0x82, data)), [(123, picture)])
        self.assertEqual(stats.framing_errors, 1)
        self.assertEqual(stats.counter_gaps, 1)

    def test_noise_is_bounded_and_partial_header_survives(self):
        parser = FrameParser(Stats())
        list(parser.feed(10, 0x82, b"x" * 110000 + header(0)[:4]))
        self.assertLessEqual(len(parser.pending), 7)
        data = header(0)[4:] + b"x" * 80 + header(40)
        self.assertEqual(list(parser.feed(20, 0x82, data)), [(10, b"x" * 80)])
