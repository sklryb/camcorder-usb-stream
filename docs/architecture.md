# Architecture

## Pipeline

```
USB camcorder (054c:0045)
  Interface 0 (vendor-specific, ISO IN 0x81 sync + 0x82 video)
  Interface 2 (USB Audio, ISO IN 0x83 PCM)
        |
        v
native/camcap  (usbfs isochronous capture, raw records)
        |
        v
camcorder/stream.py + camcorder/decoder.py
  - assemble aligned markers across packets and count camera overflow events
  - strip 8-byte frame header
  - decode each frame with Sony's codec via emulated sonyhcs.sys (Unicorn)
  - for recording, map frame timestamps to PCM sample positions
        |
        +--> camcorder/record.py --> ffmpeg rawvideo/uyvy422 + s16le --> mp4
        |
        +--> camcorder/live.py --> FIFOs --> ffmpeg raw UYVY + PCM in NUT --> ffplay stdin
```

## Why an emulator?

The video stream is not MJPEG/MPEG/H.264; it is a Sony-proprietary Huffman + DCT (IDCT, 4:2:2) compressed format. The original Windows driver (`sonyhcs.sys`) contains the matching decompressor. `camcorder/emu.py` loads the PE driver image, stubs its kernel imports and Video Capture (`VC_*`) helpers, initializes the decoder context, and calls `DecoderDecodeAndFeedback` (driver address `0x45791`) per frame. With targeted Unicorn hooks, decoding is fast enough for real-time 25 fps playback.

## Timing in --record

The capture helper preserves empty or failed audio slots as zero-length records. The converter replaces each with 1 ms of silence and keeps valid short packets intact. It estimates larger gaps between USB batches only if later timestamps confirm the delay. USB completion timestamps are approximate, since eight packets are reaped together.

The first complete picture anchors the audio trim. Later pictures are placed on a 25 fps timeline using the PCM sample count near each capture timestamp. Missing or undecodable pictures repeat the previous image (black before the first successful decode). If the two clocks drift apart, pictures are repeated or dropped rather than cutting samples out of the audio.

The converter sends decoded video directly to ffmpeg through stdin, avoiding a multi-gigabyte intermediate YUV file. It stages the MP4 beside the destination and replaces it only after successful encoding.

## Threading in --live

- `camcap` writes raw USB packet records to stdout.
- The main thread parses records and sends complete compressed frames to a decoder thread. Only the latest pending and latest decoded picture are kept.
- Every 2,560 PCM bytes (40 ms), the main thread sends one audio block and the latest picture, repeating it if necessary. Two blocks of audio are held back to allow for video assembly and decoding.
- Two writer threads feed raw video and PCM FIFOs to an ffmpeg process.
- ffmpeg copies both streams into NUT with minimal probing and immediate packet flushing. `ffplay` uses audio as its master clock. The local pipe carries about 3.9 MB/s.

## Cleanup

`camcap` installs SIGINT/SIGTERM handlers and drains queued isochronous URBs before releasing interfaces, avoiding xHCI endpoint-state errors on stop.
