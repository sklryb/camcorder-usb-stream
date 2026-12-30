# USB Protocol Notes

## Enumeration

- VID:PID `054c:0045` (`Sony Corp. Digital Imaging Video`), full-speed USB.
- Interface 0: vendor-specific class, alternate settings 0..7.
  - Endpoint `0x81`: isochronous IN, 8-byte sync/header packets.
  - Endpoint `0x82`: isochronous IN, video payload. The supported settings 3, 4, 5 and 6 have maximum packet sizes 512, 640, 768 and 896 bytes respectively.
  - Alt 0 has zero-size endpoints; streaming starts after selecting an alternate setting.
- Interface 1: USB Audio control (standard driver).
- Interface 2: USB Audio streaming, alt 1, endpoint `0x83`, 16 kHz stereo S16_LE (`wMaxPacketSize=64`).

## Vendor registers

The camcorder exposes registers over vendor control requests:

- Write: `bmRequestType=0x40`, `bRequest=0x88`, `wValue=0`, `wIndex=reg`, `wLength=1`, data byte.
- Read: `bmRequestType=0xC0`, `bRequest=0x88`, `wValue=0`, `wIndex=reg`, `wLength=1`.
- Block writes: same request with `wLength=64` (quantization/Huffman tables loaded via `wIndex=0x80`/`0xc0`).

The full initialization sequence replayed by this project was extracted from Sony's Windows driver and stored in `data/init_ops.json`. It configures audio power, sensor/video mode, resolution (320x240 PAL -> internal 320x288, UYVY), frame rate (25 fps), quantization tables, and finally enables video streaming via registers `0x70`/`0x00`.

`camcap` programs register `0x27` with the selected packet size divided by four (`0x80`, `0xa0`, `0xc0`, `0xe0`) before selecting the USB interface. This follows `CamBEChangeAlternateSetting` at `0x27800` in the bundled driver. This transport setup also runs with `--no-init`, which skips only the full register sequence.

The low two bits of the first sync byte indicate overflow events. A picture may have multiple events, and some flagged pictures still decode correctly. The driver also has a quality controller at `0x4fc5b`; this project keeps the compression scale fixed.

## Video framing

After initialization, the camera streams 25 frames/s:

- Video bytes are split by an in-band 6-byte marker `ff ff ff ff ff ff`.
- Each frame starts on a four-byte boundary with that marker followed by a two-byte big-endian value in `0x8000..0x87ff`, then the compressed bitstream. The header may span USB packets.
- The low 11 bits count milliseconds, normally increasing by 40 per frame and wrapping at 2048. Counter discontinuities are reported separately from codec failures.
- Audio packets from endpoint `0x83` are raw PCM samples, concatenated in capture order.

## Decoding

The decoder was reverse-engineered from `sonyhcs.sys`:

- `DecoderInit` initializes the `CDecoder` object (`0x450bf`).
- `DecoderStartCapture` configures dimensions, color mode (UYVY / HUFF422), and scale-factor tables (`0x454c9`).
- Frame descriptor fields: source bitstream pointer/length, destination frame buffer (UYVY, 153600 bytes = 320x240x2), context, frame context.
- `DecoderDecodeAndFeedback` decodes one frame into the destination buffer.

Require descriptor output length `+0x10` to be 153600 bytes and status `+0x34` to be zero. Failed frames can leave a zeroed output even when the compressed bit count looks plausible.
