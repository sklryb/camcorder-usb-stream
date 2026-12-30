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
camcorder/decoder.py
  - split video stream on 6-byte frame markers (ff ff ff ff ff ff)
  - strip 8-byte frame header
  - decode each frame with Sony's codec via emulated sonyhcs.sys (Unicorn)
  - align PCM audio to first video frame
        |
        +--> camcorder/record.py --> ffmpeg rawvideo/uyvy422 + s16le --> mp4
        |
        +--> camcorder/live.py --> FIFOs --> ffmpeg low-latency H.264/AAC MPEG-TS --> ffplay stdin
```

## Why an emulator?

The video stream is not MJPEG/MPEG/H.264; it is a Sony-proprietary Huffman + DCT (IDCT, 4:2:2) compressed format. The original Windows driver (`sonyhcs.sys`) contains the matching decompressor. `camcorder/emu.py` loads the PE driver image, stubs its kernel imports and Video Capture (`VC_*`) helpers, initializes the decoder context, and calls `DecoderDecodeAndFeedback` (driver address `0x45791`) per frame. With targeted Unicorn hooks, decoding is fast enough for real-time 25 fps playback.

## Threading in --live

- `camcap` writes raw USB packet records to stdout.
- Main thread parses records, detects frame markers, decodes frames, and enqueues video frames and audio chunks.
- Two writer threads feed raw video and PCM FIFOs to an ffmpeg process.
- ffmpeg encodes low-latency H.264/AAC MPEG-TS to stdout, which is piped directly into `ffplay`.

## Cleanup

`camcap` installs SIGINT/SIGTERM handlers and drains queued isochronous URBs before releasing interfaces, avoiding xHCI endpoint-state errors on stop.
